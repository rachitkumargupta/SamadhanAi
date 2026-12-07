from datetime import datetime, timedelta, timezone
import hashlib
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Path, Query, Request, Response, UploadFile, status
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from backend.app.database import get_session
from backend.app.anonymous_access import (
    access_secret_verifier,
    authorized_complaint_by_secret,
    enforce_rate_limit,
    new_access_secret,
)
from backend.app.schemas import (
    ComplaintAnalysisStatusRead,
    ComplaintAnalysisReviewItem,
    ComplaintAnalysisReviewPage,
    ComplaintEventPage,
    ComplaintEventRead,
    ComplaintListPage,
    ComplaintRead,
    ComplaintSubmissionRead,
    ResolutionProofSubmissionRead,
    CitizenVerificationDecision,
    VerificationAuthorityDecision,
    VerificationDecisionRead,
    VerificationReviewContextRead,
    NotificationRead,
    NotificationPage,
    MonitoringCaseRegistration,
    RoutingAssignmentRequest,
    StaffReviewDecisionInput,
)
from backend.app.agents.complaint_analyst import (
    MAX_IMAGE_BYTES,
    AnalystInputError,
    normalize_image,
)
from backend.app.security import (
    Actor,
    get_current_analyst_reviewer,
    get_current_citizen,
    get_optional_citizen,
    get_current_resolution_officer,
    get_current_independent_verification_reviewer,
    get_current_notification_recipient,
    get_current_monitoring_registrar,
    get_current_routing_assigner,
)
from backend.app.staff_identity import get_current_escalation_reader, require_resource_scope, require_staff_role
from backend.app.models import (
    Complaint,
    ComplaintEvent,
    ComplaintMedia,
    MonitoringAuthority,
    MonitoringCase,
    MonitoringEvent,
    MonitoringJob,
    MonitoringNotification,
    JurisdictionReference,
    RoutingProposal,
    RoutingDepartmentReference,
    RoutingOfficerEligibility,
    RoutingSLAPolicy,
    StaffPrincipal,
    StaffCapabilityGrant,
    StaffResourceScope,
    ComplaintStaffReview,
)
from backend.app.storage import PrivateLocalMediaStore
from backend.app.services import (
    get_complaint_analysis,
    get_complaint_media,
    get_owned_complaint,
    list_citizen_visible_events,
    list_analysis_review_items,
    list_owned_complaints,
    media_object_is_referenced,
    submit_complaint_with_image,
    sync_parent_complaint_status,
)
from backend.app.config import Settings, get_settings
from backend.app.monitoring import (
    MonitoringRegistrationError,
    calculate_verification_deadline,
    record_resolution_submission,
    register_monitoring_case,
)
from backend.app.jurisdiction import resolve_location


router = APIRouter(prefix="/api/v1/complaints", tags=["complaints"])
staff_router = APIRouter(prefix="/api/v1/staff/complaint-analysis", tags=["complaint-analysis-review"])
monitoring_router = APIRouter(prefix="/api/v1/staff/monitoring", tags=["monitoring"])
resolution_router = APIRouter(prefix="/api/v1/staff/complaints", tags=["resolution-proof"])
verification_review_router = APIRouter(prefix="/api/v1/staff/verification-reviews", tags=["verification-review"])
notifications_router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])
routing_router = APIRouter(prefix="/api/v1/staff/routing-proposals", tags=["resolution-routing"])


def _visible_routing_issues(session: Session, actor: Actor, complaint: Complaint | None, result: dict) -> list[dict]:
    if complaint is None:
        return []
    if actor.can_access(complaint.jurisdiction_id, complaint.ward_id):
        return list(result.get("issues", []))
    visible = []
    for item in result.get("issues", []):
        recommendation = item.get("department_recommendation") or {}
        label = recommendation.get("department_label")
        if not label:
            continue
        department = session.scalar(select(RoutingDepartmentReference).where(
            RoutingDepartmentReference.jurisdiction_id == complaint.jurisdiction_id,
            RoutingDepartmentReference.display_name == label,
            RoutingDepartmentReference.active.is_(True),
            RoutingDepartmentReference.approved.is_(True),
        ))
        if department and actor.can_access(complaint.jurisdiction_id, complaint.ward_id, department.department_id):
            visible.append(item)
    return visible


@routing_router.post("/{proposal_id}/assign")
def authorize_routing_assignment(
    proposal_id: UUID,
    payload: RoutingAssignmentRequest,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_routing_assigner),
):
    """Authorize a human-selected assignment only against approved reference rows."""
    require_staff_role(actor, "department_administrator")
    proposal = session.scalar(select(RoutingProposal).where(RoutingProposal.id == proposal_id).with_for_update())
    if proposal is None:
        raise HTTPException(status_code=404, detail="Routing proposal was not found.")
    result = proposal.result
    item = next((x for x in result.get("issues", []) if x.get("issue_id") == payload.issue_id), None)
    if item is None:
        raise HTTPException(status_code=422, detail="Issue is not part of this proposal.")
    is_composite = len(result.get("issues", [])) > 1
    complaint = session.get(Complaint, proposal.complaint_id)
    if is_composite:
        complaint = session.scalar(select(Complaint).where(
            Complaint.parent_complaint_id == proposal.complaint_id,
            Complaint.child_issue_key == payload.issue_id,
        ).with_for_update())
    else:
        complaint = session.scalar(select(Complaint).where(Complaint.id == proposal.complaint_id).with_for_update())
    if complaint is None:
        raise HTTPException(status_code=409, detail="The issue's child complaint is not available.")
    require_staff_role(actor, "department_administrator")
    if not complaint.jurisdiction_id:
        raise HTTPException(status_code=409, detail={
            "code": "routing_reference_unavailable",
            "message": "No verified jurisdiction is available for this complaint.",
        })
    jurisdiction = session.get(JurisdictionReference, complaint.jurisdiction_id)
    if jurisdiction is None or not jurisdiction.active:
        raise HTTPException(status_code=409, detail={
            "code": "routing_reference_unavailable",
            "message": "The complaint jurisdiction is not active in the reference directory.",
        })
    recommendation = item.get("department_recommendation")
    recommendation_label = recommendation.get("department_label") if isinstance(recommendation, dict) else None
    department_row = session.scalar(select(RoutingDepartmentReference).where(
        RoutingDepartmentReference.jurisdiction_id == complaint.jurisdiction_id,
        RoutingDepartmentReference.department_id == payload.department_id,
        RoutingDepartmentReference.approved.is_(True), RoutingDepartmentReference.active.is_(True),
    ).with_for_update())
    if department_row is None or not department_row.source_reference.strip():
        raise HTTPException(status_code=409, detail={
            "code": "routing_reference_unavailable",
            "message": "An approved department reference is required.",
        })
    require_resource_scope(actor, jurisdiction_id=complaint.jurisdiction_id, ward_id=complaint.ward_id, department_id=department_row.department_id)
    selected_label = " ".join((department_row.display_name if department_row else "").casefold().split())
    recommended_label = " ".join((recommendation_label or "").casefold().split())
    if selected_label != recommended_label and not payload.override_reason:
        raise HTTPException(status_code=409, detail={
            "code": "routing_recommendation_override_reason_required",
            "message": "Provide a reason when assigning outside the model's department suggestion or when no suggestion is available.",
        })
    department = department_row
    officer = session.scalar(select(RoutingOfficerEligibility).where(
        RoutingOfficerEligibility.jurisdiction_id == complaint.jurisdiction_id,
        RoutingOfficerEligibility.department_id == payload.department_id,
        RoutingOfficerEligibility.officer_subject == payload.officer_subject,
        RoutingOfficerEligibility.approved.is_(True), RoutingOfficerEligibility.active.is_(True),
    ).with_for_update())
    sla = session.scalar(select(RoutingSLAPolicy).where(
        RoutingSLAPolicy.jurisdiction_id == complaint.jurisdiction_id,
        RoutingSLAPolicy.department_id == payload.department_id,
        RoutingSLAPolicy.policy_id == payload.sla_policy_id,
        RoutingSLAPolicy.approved.is_(True), RoutingSLAPolicy.active.is_(True),
    ).with_for_update())
    if not department or not officer or not sla or not department.source_reference.strip() or not officer.source_reference.strip() or not sla.source_reference.strip():
        raise HTTPException(status_code=409, detail={
            "code": "routing_reference_unavailable",
            "message": "Approved department, officer eligibility, and SLA references are required.",
        })
    latest_review = session.scalar(select(ComplaintStaffReview).where(
        ComplaintStaffReview.routing_proposal_id == proposal.id,
        ComplaintStaffReview.issue_id == payload.issue_id,
        ComplaintStaffReview.review_type == "routing",
    ).order_by(ComplaintStaffReview.created_at.desc(), ComplaintStaffReview.id.desc()).limit(1))
    if latest_review is None or latest_review.decision != "approve":
        raise HTTPException(status_code=409, detail={"code": "routing_proposal_not_approved", "message": "A scoped department administrator must approve this issue before assignment."})
    assigned_principal = session.scalar(select(StaffPrincipal).where(
        StaffPrincipal.directory_subject == officer.officer_subject,
        StaffPrincipal.role == "officer",
        StaffPrincipal.active.is_(True),
    ))
    if assigned_principal is None:
        raise HTTPException(status_code=409, detail={"code": "officer_identity_not_provisioned", "message": "The selected officer reference is not mapped to an active staff identity."})
    assigned_capability = session.scalar(select(StaffCapabilityGrant.id).where(
        StaffCapabilityGrant.staff_principal_id == assigned_principal.id,
        StaffCapabilityGrant.capability == "complaint:resolve",
        StaffCapabilityGrant.revoked_at.is_(None),
    ))
    assigned_scopes = tuple(tuple(row) for row in session.execute(select(
        StaffResourceScope.scope_type, StaffResourceScope.jurisdiction_id,
        StaffResourceScope.ward_id, StaffResourceScope.department_id,
    ).where(StaffResourceScope.staff_principal_id == assigned_principal.id)).all())
    assigned_actor = Actor(
        subject=assigned_principal.identity_subject, role=assigned_principal.role,
        staff_id=assigned_principal.id, directory_subject=assigned_principal.directory_subject,
        scopes=assigned_scopes,
    )
    if not assigned_capability or not assigned_actor.can_access(complaint.jurisdiction_id, complaint.ward_id, department_row.department_id):
        raise HTTPException(status_code=409, detail={"code": "officer_scope_invalid", "message": "The selected officer has no active resolution grant and matching resource scope."})
    existing = session.scalar(select(MonitoringCase).where(MonitoringCase.complaint_id == complaint.id).with_for_update())
    if existing:
        if (existing.department_id, existing.assigned_officer_subject, existing.sla_policy_id) != (payload.department_id, payload.officer_subject, payload.sla_policy_id):
            raise HTTPException(status_code=409, detail="A different assignment is already active.")
        return {"complaint_reference": complaint.public_reference, "monitoring_case_id": str(existing.id), "status": "already_assigned"}
    if officer.workload >= officer.capacity:
        raise HTTPException(status_code=409, detail="Selected officer has no recorded capacity available.")
    deadline = datetime.now(timezone.utc) + timedelta(seconds=sla.duration_seconds)
    try:
        case = register_monitoring_case(
            session, complaint_id=complaint.id, complaint_reference=complaint.public_reference,
            jurisdiction_id=complaint.jurisdiction_id, department_id=department.department_id,
            jurisdiction_timezone=department.timezone_name,
            assigned_officer_subject=officer.officer_subject, sla_policy_id=sla.policy_id,
            sla_policy_version=sla.version, sla_deadline_at=deadline,
        )
        officer.workload += 1
        previous_status = complaint.status
        complaint.status = "assigned"
        sync_parent_complaint_status(session, complaint, actor_subject=actor.subject)
        session.add(ComplaintEvent(
            complaint_id=complaint.id, event_type="routing_assignment_authorized",
            actor_subject=actor.subject, previous_state=previous_status,
            resulting_state=complaint.status,
            reason=(
                f"Staff-authorized assignment using approved reference rows; routing proposal {proposal_id}."
                + (f" Override reason: {payload.override_reason}" if payload.override_reason else "")
            ),
            visibility="internal",
        ))
        session.commit()
    except MonitoringRegistrationError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"complaint_reference": case.complaint_reference, "monitoring_case_id": str(case.id), "status": "assigned", "sla_deadline_at": case.sla_deadline_at.isoformat()}


@routing_router.get("/{proposal_id}")
def read_routing_proposal(
    proposal_id: UUID,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_routing_assigner),
):
    require_staff_role(actor, "department_administrator")
    proposal = session.get(RoutingProposal, proposal_id)
    if proposal is None:
        raise HTTPException(status_code=404, detail="Routing proposal was not found.")
    complaint = session.get(Complaint, proposal.complaint_id)
    visible = _visible_routing_issues(session, actor, complaint, proposal.result)
    if not visible:
        raise HTTPException(404, detail="Routing proposal was not found.")
    return {**proposal.result, "issues": visible}


@routing_router.get("")
def list_complaint_routing_proposals(
    public_reference: str | None = Query(default=None, min_length=1, max_length=32),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10_000),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_routing_assigner),
):
    require_staff_role(actor, "department_administrator")
    statement = select(RoutingProposal, Complaint).join(Complaint, Complaint.id == RoutingProposal.complaint_id)
    if public_reference:
        statement = statement.where(Complaint.public_reference == public_reference)
    rows = list(session.execute(statement.order_by(RoutingProposal.created_at.desc(), RoutingProposal.id.desc()).limit(1000)))
    items = []
    for item, complaint in rows:
        visible = _visible_routing_issues(session, actor, complaint, item.result)
        if visible:
            items.append({"proposal_id": str(item.id), "public_reference": complaint.public_reference, "jurisdiction_id": complaint.jurisdiction_id, "ward_id": complaint.ward_id, "created_at": item.created_at.isoformat(), "result": {**item.result, "issues": visible}})
    page = items[offset:offset + limit + 1]
    more = len(page) > limit
    page = page[:limit]
    return {"public_reference": public_reference, "items": page, "limit": limit, "offset": offset, "next_offset": offset + limit if more else None}


@monitoring_router.put("/cases/{public_reference}")
def register_agent3_monitoring_case(
    public_reference: str = Path(min_length=1, max_length=32),
    payload: MonitoringCaseRegistration = ...,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_monitoring_registrar),
):
    """Accept Agent 2's validated assignment and SLA for deterministic monitoring.

    Safe to retry with identical values. A conflicting second assignment is
    rejected so an upstream reassignment cannot silently reset monitoring state.
    """
    complaint = session.scalar(
        select(Complaint).where(Complaint.public_reference == public_reference).with_for_update()
    )
    if complaint is None:
        raise HTTPException(status_code=404, detail="Complaint was not found.")
    require_staff_role(actor, "department_administrator")
    if complaint.jurisdiction_id != payload.jurisdiction_id:
        raise HTTPException(status_code=409, detail="The monitoring jurisdiction does not match the complaint.")
    require_resource_scope(actor, jurisdiction_id=complaint.jurisdiction_id, ward_id=complaint.ward_id, department_id=payload.department_id)
    department = session.scalar(select(RoutingDepartmentReference).where(
        RoutingDepartmentReference.jurisdiction_id == complaint.jurisdiction_id,
        RoutingDepartmentReference.department_id == payload.department_id,
        RoutingDepartmentReference.approved.is_(True), RoutingDepartmentReference.active.is_(True),
    ))
    officer_ref = session.scalar(select(RoutingOfficerEligibility).where(
        RoutingOfficerEligibility.jurisdiction_id == complaint.jurisdiction_id,
        RoutingOfficerEligibility.department_id == payload.department_id,
        RoutingOfficerEligibility.officer_subject == payload.assigned_officer_subject,
        RoutingOfficerEligibility.approved.is_(True), RoutingOfficerEligibility.active.is_(True),
    ))
    sla = session.scalar(select(RoutingSLAPolicy).where(
        RoutingSLAPolicy.jurisdiction_id == complaint.jurisdiction_id,
        RoutingSLAPolicy.department_id == payload.department_id,
        RoutingSLAPolicy.policy_id == payload.sla_policy_id,
        RoutingSLAPolicy.version == payload.sla_policy_version,
        RoutingSLAPolicy.approved.is_(True), RoutingSLAPolicy.active.is_(True),
    ))
    officer_principal = session.scalar(select(StaffPrincipal).where(
        StaffPrincipal.directory_subject == payload.assigned_officer_subject,
        StaffPrincipal.role == "officer", StaffPrincipal.active.is_(True),
    ))
    officer_grant = session.scalar(select(StaffCapabilityGrant.id).join(
        StaffPrincipal, StaffPrincipal.id == StaffCapabilityGrant.staff_principal_id
    ).where(
        StaffPrincipal.directory_subject == payload.assigned_officer_subject,
        StaffPrincipal.active.is_(True),
        StaffCapabilityGrant.capability == "complaint:resolve",
        StaffCapabilityGrant.revoked_at.is_(None),
    ))
    if not department or not officer_ref or not sla or not officer_principal or not officer_grant:
        raise HTTPException(409, detail="Approved department, officer identity, eligibility and SLA references are required.")
    officer_scope_rows = tuple(session.execute(select(
        StaffResourceScope.scope_type, StaffResourceScope.jurisdiction_id,
        StaffResourceScope.ward_id, StaffResourceScope.department_id,
    ).where(StaffResourceScope.staff_principal_id == officer_principal.id)).tuples())
    officer_actor = Actor(subject=officer_principal.identity_subject, role=officer_principal.role, scopes=officer_scope_rows)
    if not officer_actor.can_access(complaint.jurisdiction_id, complaint.ward_id, payload.department_id):
        raise HTTPException(409, detail="The assigned officer lacks the matching resource scope.")
    try:
        case = register_monitoring_case(
            session,
            complaint_id=complaint.id,
            complaint_reference=complaint.public_reference,
            jurisdiction_id=payload.jurisdiction_id,
            jurisdiction_timezone=payload.jurisdiction_timezone,
            department_id=payload.department_id,
            assigned_officer_subject=payload.assigned_officer_subject,
            sla_policy_id=payload.sla_policy_id,
            sla_policy_version=payload.sla_policy_version,
            sla_deadline_at=payload.sla_deadline_at,
        )
        session.commit()
    except MonitoringRegistrationError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception:
        session.rollback()
        raise
    return {
        "monitoring_case_id": str(case.id),
        "complaint_reference": case.complaint_reference,
        "sla_status": case.sla_status,
        "sla_deadline_at": case.sla_deadline_at.isoformat(),
    }


@monitoring_router.get("/escalation-jobs/{job_id}")
def read_monitoring_escalation_job(
    job_id: UUID,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_escalation_reader),
):
    """Return the status and saved proposal for one Agent 3 escalation job."""
    job = session.get(MonitoringJob, job_id)
    if job is None or job.job_type != "agent3_sla_escalation":
        raise HTTPException(status_code=404, detail="Escalation job was not found.")
    require_staff_role(actor, "senior_authority")
    case = session.get(MonitoringCase, job.monitoring_case_id)
    complaint = session.get(Complaint, case.complaint_id) if case else None
    if case is None or complaint is None or case.senior_authority_subject != actor.directory_subject:
        raise HTTPException(404, detail="Assigned escalation item was not found.")
    authority = session.scalar(select(MonitoringAuthority.id).where(
        MonitoringAuthority.subject == actor.directory_subject,
        MonitoringAuthority.authority_type == "senior_authority",
        MonitoringAuthority.jurisdiction_id == case.jurisdiction_id,
        MonitoringAuthority.active.is_(True),
    ))
    if authority is None:
        raise HTTPException(404, detail="Assigned escalation item was not found.")
    require_resource_scope(actor, jurisdiction_id=case.jurisdiction_id, ward_id=complaint.ward_id, department_id=case.department_id)

    proposal_events = list(session.scalars(
        select(MonitoringEvent)
        .where(
            MonitoringEvent.monitoring_case_id == job.monitoring_case_id,
            MonitoringEvent.event_type == "AGENT3_ESCALATION_PROPOSAL_RECORDED",
            MonitoringEvent.idempotency_key == f"agent3-proposal:{job.id}",
        )
        .order_by(MonitoringEvent.occurred_at, MonitoringEvent.id)
    ))
    return {
        "job_id": str(job.id),
        "status": job.status,
        "proposal": job.result,
        "proposal_events": [
            {
                "event_id": str(event.id),
                "event_type": event.event_type,
                "occurred_at": event.occurred_at.isoformat(),
                "proposal": event.data,
            }
            for event in proposal_events
        ],
    }


@monitoring_router.get("/escalation-jobs")
def list_monitoring_escalation_jobs(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10_000),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_escalation_reader),
):
    """List only escalation work assigned to the active, scoped senior authority."""
    require_staff_role(actor, "senior_authority")
    authority_ids = select(MonitoringAuthority.id).where(
        MonitoringAuthority.subject == actor.directory_subject,
        MonitoringAuthority.authority_type == "senior_authority",
        MonitoringAuthority.active.is_(True),
    )
    if session.scalar(authority_ids.limit(1)) is None:
        raise HTTPException(403, detail={"code": "authority_not_active", "message": "An active senior authority reference is required."})
    rows = list(session.execute(
        select(MonitoringJob, MonitoringCase, Complaint)
        .join(MonitoringCase, MonitoringCase.id == MonitoringJob.monitoring_case_id)
        .join(Complaint, Complaint.id == MonitoringCase.complaint_id)
        .where(
            MonitoringJob.job_type == "agent3_sla_escalation",
            MonitoringCase.senior_authority_subject == actor.directory_subject,
        )
        .order_by(MonitoringJob.created_at.desc(), MonitoringJob.id.desc())
        .limit(1000)
    ))
    visible = []
    for job, case, complaint in rows:
        require_resource_scope(actor, jurisdiction_id=case.jurisdiction_id, ward_id=complaint.ward_id, department_id=case.department_id)
        visible.append({"job_id": str(job.id), "complaint_reference": case.complaint_reference, "status": job.status,
            "escalation_level": case.current_escalation_level, "sla_status": case.sla_status,
            "result": job.result, "created_at": job.created_at})
    page = visible[offset:offset + limit + 1]
    more = len(page) > limit
    page = page[:limit]
    return {"items": page, "limit": limit, "offset": offset, "next_offset": offset + limit if more else None}


@staff_router.get("/reviews", response_model=ComplaintAnalysisReviewPage)
def read_analysis_review_queue(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10_000),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_analyst_reviewer),
) -> ComplaintAnalysisReviewPage:
    require_staff_role(actor, "department_administrator")
    rows, has_more = list_analysis_review_items(session, offset=offset, limit=limit, scopes=list(actor.scopes))
    return ComplaintAnalysisReviewPage(
        items=[
            ComplaintAnalysisReviewItem(
                public_reference=complaint.public_reference,
                description=complaint.description,
                location_text=complaint.location_text,
                submitted_at=complaint.created_at,
                analysis_status=job.status,
                image_url=f"/api/v1/staff/complaint-analysis/reviews/{complaint.public_reference}/image",
                result=analysis.result if analysis is not None else None,
            )
            for complaint, job, analysis in rows
        ],
        limit=limit,
        offset=offset,
        next_offset=offset + limit if has_more else None,
    )


@staff_router.get("/reviews/{public_reference}/image")
def read_analysis_review_image(
    public_reference: str = Path(max_length=32),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_analyst_reviewer),
) -> Response:
    require_staff_role(actor, "department_administrator")
    complaint = session.scalar(select(Complaint).where(Complaint.public_reference == public_reference))
    if complaint is None:
        raise HTTPException(404, detail={"code": "not_found", "message": "Review evidence was not found."})
    require_resource_scope(actor, jurisdiction_id=complaint.jurisdiction_id, ward_id=complaint.ward_id)
    media = get_complaint_media(session, public_reference=public_reference)
    if media is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": "Review evidence was not found."},
        )
    try:
        image_bytes = PrivateLocalMediaStore(get_settings().complaint_media_storage_dir).read_image(
            media.object_key
        )
    except (OSError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "not_found", "message": "Review evidence was not found."},
        ) from None
    return Response(
        content=image_bytes,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@resolution_router.post(
    "/{public_reference}/resolution-proof",
    response_model=ResolutionProofSubmissionRead,
    status_code=status.HTTP_202_ACCEPTED,
)
def submit_resolution_proof(
    request: Request,
    image: UploadFile = File(...),
    public_reference: str = Path(max_length=32),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_resolution_officer),
) -> ResolutionProofSubmissionRead:
    """Assigned officer submits a private image; this never closes the complaint."""
    case = session.scalar(
        select(MonitoringCase)
        .join(Complaint, Complaint.id == MonitoringCase.complaint_id)
        .where(Complaint.public_reference == public_reference)
        .with_for_update()
    )
    if case is None:
        image.file.close()
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Assigned work item was not found."})
    complaint = session.get(Complaint, case.complaint_id)
    if case.assigned_officer_subject != actor.directory_subject:
        image.file.close()
        raise HTTPException(status_code=403, detail={"code": "assignment_required", "message": "Only the assigned officer can submit proof."})
    require_staff_role(actor, "officer")
    require_resource_scope(actor, jurisdiction_id=case.jurisdiction_id, ward_id=complaint.ward_id if complaint else None, department_id=case.department_id)

    content_length = request.headers.get("content-length")
    if content_length and content_length.isdecimal() and int(content_length) > MAX_IMAGE_BYTES + 256_000:
        image.file.close()
        raise HTTPException(status_code=413, detail={"code": "request_too_large", "message": "Resolution proof upload exceeds the request limit."})
    raw_image = _read_upload_bounded(image)
    try:
        normalized_image, _ = normalize_image(raw_image)
    except AnalystInputError as exc:
        raise HTTPException(status_code=422, detail={"code": "invalid_image", "message": str(exc)}) from exc

    settings = get_settings()
    try:
        media_store = PrivateLocalMediaStore(settings.complaint_media_storage_dir)
        object_key = media_store.save_image(normalized_image)
    except OSError as exc:
        raise HTTPException(status_code=503, detail={"code": "media_storage_unavailable", "message": "Resolution proof could not be stored."}) from exc

    complaint = session.get(Complaint, case.complaint_id)
    if complaint is None:
        try:
            media_store.delete(object_key)
        except OSError:
            pass
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Complaint was not found."})

    now = datetime.now(timezone.utc)
    try:
        deadline, verification_timezone, timezone_fallback_used = calculate_verification_deadline(
            now,
            case.jurisdiction_timezone,
            calendar_days=settings.citizen_verification_overdue_calendar_days,
        )
    except MonitoringRegistrationError as exc:
        try:
            media_store.delete(object_key)
        except OSError:
            pass
        raise HTTPException(
            status_code=409,
            detail={"code": "verification_deadline_unavailable", "message": str(exc)},
        ) from exc
    previous_status = complaint.status
    try:
        session.add(ComplaintMedia(
            complaint_id=complaint.id,
            object_key=object_key,
            media_type="image/jpeg",
            purpose="resolution_proof_normalized",
            size_bytes=len(normalized_image),
            sha256=hashlib.sha256(normalized_image).hexdigest(),
            uploaded_by=actor.subject,
        ))
        session.flush()
        record_resolution_submission(
            session,
            complaint_id=complaint.id,
            actor_subject=actor.subject,
            evidence_ref=object_key,
            verification_deadline_at=deadline,
            submitted_at=now,
        )
        complaint.status = "resolved_pending_verification"
        sync_parent_complaint_status(session, complaint)
        session.add(ComplaintEvent(
            complaint_id=complaint.id,
            event_type="resolution_proof_submitted",
            actor_subject=actor.subject,
            previous_state=previous_status,
            resulting_state=complaint.status,
            correlation_id=getattr(request.state, "correlation_id", None),
            visibility="citizen",
            occurred_at=now,
        ))
        session.commit()
    except MonitoringRegistrationError as exc:
        session.rollback()
        try:
            media_store.delete(object_key)
        except OSError:
            pass
        raise HTTPException(status_code=409, detail={"code": "resolution_not_allowed", "message": str(exc)}) from exc
    except Exception:
        session.rollback()
        try:
            referenced = media_object_is_referenced(session, object_key=object_key)
        except Exception:
            referenced = True
        if not referenced:
            try:
                media_store.delete(object_key)
            except OSError:
                pass
        raise

    return ResolutionProofSubmissionRead(
        public_reference=complaint.public_reference,
        complaint_status=complaint.status,
        work_status="resolution_submitted",
        verification_status="not_started",
        verification_deadline_at=deadline,
        verification_timezone=verification_timezone,
        timezone_fallback_used=timezone_fallback_used,
        citizen_proof_url=f"/api/v1/complaints/{complaint.public_reference}/verification-proof",
    )


def _read_resolution_proof(session: Session, case: MonitoringCase) -> Response:
    if not case.resolution_evidence_ref:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Resolution proof was not found."})
    media = session.scalar(select(ComplaintMedia).where(
        ComplaintMedia.complaint_id == case.complaint_id,
        ComplaintMedia.object_key == case.resolution_evidence_ref,
        ComplaintMedia.purpose == "resolution_proof_normalized",
    ))
    if media is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Resolution proof was not found."})
    try:
        content = PrivateLocalMediaStore(get_settings().complaint_media_storage_dir).read_image(media.object_key)
        if len(content) != media.size_bytes or hashlib.sha256(content).hexdigest() != media.sha256:
            raise ValueError("Stored resolution proof integrity check failed.")
    except (OSError, ValueError):
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Resolution proof was not found."}) from None
    return Response(content=content, media_type="image/jpeg", headers={
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
    })


def _require_complaint_access(
    *,
    request: Request,
    session: Session,
    public_reference: str,
    access_secret: str | None,
    actor: Actor | None,
    settings: Settings,
) -> tuple[Complaint, Actor]:
    """Authorize either a legacy registered-citizen JWT or the complaint secret."""
    if actor is not None:
        complaint = get_owned_complaint(
            session,
            public_reference=public_reference,
            actor_subject=actor.subject,
        )
        if complaint is not None:
            return complaint, actor

    client_host = request.client.host if request.client is not None else "unknown"
    credential = authorized_complaint_by_secret(
        session,
        public_reference=public_reference,
        secret=access_secret,
        client_host=client_host,
        settings=settings,
    )
    if credential is not None:
        complaint, _ = credential
        return complaint, Actor(subject=complaint.owner_subject, role="citizen")
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={"code": "not_found", "message": "Complaint was not found."},
    )


@router.get("/{public_reference}/verification-proof")
def read_citizen_resolution_proof(
    request: Request,
    response: Response,
    public_reference: str = Path(max_length=32),
    access_secret: str | None = Header(default=None, alias="X-Complaint-Access-Token"),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
    actor: Actor | None = Depends(get_optional_citizen),
) -> Response:
    response.headers["Cache-Control"] = "private, no-store"
    complaint, _ = _require_complaint_access(
        request=request,
        session=session,
        public_reference=public_reference,
        access_secret=access_secret,
        actor=actor,
        settings=settings,
    )
    case = session.scalar(select(MonitoringCase).where(MonitoringCase.complaint_id == complaint.id))
    if case is None or case.verification_status not in {"not_started", "pending_citizen", "review_required", "disputed", "approved"}:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Resolution proof was not found."})
    return _read_resolution_proof(session, case)


def _locked_complaint_case(session: Session, public_reference: str):
    row = session.execute(
        select(MonitoringCase, Complaint)
        .join(Complaint, Complaint.id == MonitoringCase.complaint_id)
        .where(Complaint.public_reference == public_reference)
        .with_for_update()
    ).first()
    return row if row is not None else (None, None)


def _add_verification_event(session: Session, case: MonitoringCase, event_type: str, data: dict, now: datetime) -> MonitoringEvent:
    event = MonitoringEvent(
        monitoring_case_id=case.id,
        event_type=event_type,
        idempotency_key=f"verification-action:{case.id}:{uuid4()}",
        data=data,
        occurred_at=now,
    )
    session.add(event)
    session.flush()
    return event


def _add_verification_notification(
    session: Session,
    case: MonitoringCase,
    *,
    recipient: str,
    notification_type: str,
    payload: dict,
    event: MonitoringEvent,
    now: datetime,
) -> None:
    session.add(MonitoringNotification(
        monitoring_case_id=case.id,
        recipient_subject=recipient,
        notification_type=notification_type,
        idempotency_key=f"verification-action:{event.id}:{hashlib.sha256(recipient.encode()).hexdigest()[:16]}:{notification_type}",
        payload=payload,
        created_at=now,
    ))


def _available_independent_reviewer(session: Session, case: MonitoringCase) -> MonitoringAuthority | None:
    complaint = session.get(Complaint, case.complaint_id)
    authority_query = select(MonitoringAuthority).join(
        StaffPrincipal, StaffPrincipal.directory_subject == MonitoringAuthority.subject,
    ).join(StaffCapabilityGrant, StaffCapabilityGrant.staff_principal_id == StaffPrincipal.id).join(
        StaffResourceScope, StaffResourceScope.staff_principal_id == StaffPrincipal.id,
    ).where(
        MonitoringAuthority.active.is_(True),
        MonitoringAuthority.authority_type == "independent_reviewer",
        MonitoringAuthority.jurisdiction_id == case.jurisdiction_id,
        MonitoringAuthority.department_id.is_(None),
        MonitoringAuthority.subject != case.assigned_officer_subject,
        StaffPrincipal.active.is_(True), StaffPrincipal.role == "independent_reviewer",
        StaffCapabilityGrant.capability == "complaint_verification:review",
        StaffCapabilityGrant.revoked_at.is_(None),
        or_(
            and_(StaffResourceScope.scope_type == "jurisdiction", StaffResourceScope.jurisdiction_id == case.jurisdiction_id),
            and_(StaffResourceScope.scope_type == "ward", StaffResourceScope.jurisdiction_id == case.jurisdiction_id,
                 StaffResourceScope.ward_id == (complaint.ward_id if complaint else None)),
            and_(StaffResourceScope.scope_type == "department", StaffResourceScope.jurisdiction_id == case.jurisdiction_id,
                 StaffResourceScope.department_id == case.department_id),
        ),
    )
    if case.independent_reviewer_subject:
        assigned = session.scalar(authority_query.where(
            MonitoringAuthority.subject == case.independent_reviewer_subject,
        ).with_for_update())
        if assigned is not None:
            return assigned
    return session.scalar(authority_query
        .order_by(MonitoringAuthority.escalation_level, MonitoringAuthority.id)
        .limit(1)
        .with_for_update()
    )


@router.post("/{public_reference}/verification-decision", response_model=VerificationDecisionRead)
def submit_citizen_verification_decision(
    request: Request,
    response: Response,
    decision: CitizenVerificationDecision,
    public_reference: str = Path(max_length=32),
    access_secret: str | None = Header(default=None, alias="X-Complaint-Access-Token"),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
    actor: Actor | None = Depends(get_optional_citizen),
) -> VerificationDecisionRead:
    response.headers["Cache-Control"] = "private, no-store"
    _, actor = _require_complaint_access(
        request=request,
        session=session,
        public_reference=public_reference,
        access_secret=access_secret,
        actor=actor,
        settings=settings,
    )
    case, complaint = _locked_complaint_case(session, public_reference)
    if case is None or complaint is None or complaint.owner_subject != actor.subject:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Complaint was not found."})
    if case.verification_deadline_at is None or case.resolution_evidence_ref is None:
        raise HTTPException(status_code=409, detail={"code": "verification_not_ready", "message": "Resolution proof is not awaiting a citizen decision."})
    if case.verification_status not in {"not_started", "pending_citizen", "review_required", "disputed"}:
        raise HTTPException(status_code=409, detail={"code": "verification_not_pending", "message": "This case is no longer awaiting a citizen decision."})

    if decision.decision == "dispute" and not (decision.reason and decision.reason.strip()):
        raise HTTPException(status_code=422, detail={"code": "dispute_reason_required", "message": "Add a short reason for disputing the resolution."})

    now = datetime.now(timezone.utc)
    is_review_active = case.verification_status in {"review_required", "disputed"}
    # The overdue worker and this row-locked endpoint serialize on the same
    # MonitoringCase. If the citizen wins before reviewer assignment, apply
    # ordinary verification rules even when the nominal deadline has passed.
    # Once review is active, preserve the response as reviewer input instead.
    if is_review_active:
        event = _add_verification_event(session, case, "CITIZEN_LATE_VERIFICATION_RESPONSE", {
            "decision": decision.decision,
            "reason": decision.reason,
            "received_at": now.isoformat(),
            "reviewer_subject": case.independent_reviewer_subject,
        }, now)
        if case.independent_reviewer_subject:
            _add_verification_notification(session, case, recipient=case.independent_reviewer_subject,
                notification_type="late_citizen_response_for_review",
                payload={"complaint_reference": public_reference, "decision": decision.decision, "reason": decision.reason},
                event=event, now=now)
        session.add(ComplaintEvent(
            complaint_id=complaint.id,
            event_type="citizen_late_verification_response_recorded",
            actor_subject=actor.subject,
            previous_state=complaint.status,
            resulting_state=complaint.status,
            correlation_id=getattr(request.state, "correlation_id", None),
            visibility="citizen",
            occurred_at=now,
        ))
        session.commit()
        return VerificationDecisionRead(
            public_reference=public_reference,
            work_status=case.work_status,
            verification_status=case.verification_status,
            action="recorded_for_independent_reviewer" if case.independent_reviewer_subject else "recorded_after_deadline",
            message=(
                "Your response was recorded for the assigned independent reviewer. It does not automatically close or cancel the review."
                if case.independent_reviewer_subject
                else "Your response was recorded after the deadline. The monitoring worker will route the case for independent review; this response does not close it."
            ),
        )

    if case.verification_status not in {"not_started", "pending_citizen"} or case.work_status not in {"resolution_submitted", "pending_citizen_verification"}:
        raise HTTPException(status_code=409, detail={"code": "verification_not_pending", "message": "This case is not awaiting a citizen decision."})
    previous_status = complaint.status
    if decision.decision == "confirm":
        case.verification_status = "approved"
        case.work_status = "closed"
        complaint.status = "closed"
        sync_parent_complaint_status(session, complaint)
        event = _add_verification_event(session, case, "CITIZEN_VERIFICATION_CONFIRMED", {
            "decision": "confirm",
            "decided_by": actor.subject,
            "decided_at": now.isoformat(),
        }, now)
        action = "closed"
        message = "Your confirmation was recorded and the complaint is closed."
        citizen_event = "citizen_confirmed_resolution"
    else:
        authority = _available_independent_reviewer(session, case)
        if authority is None:
            raise HTTPException(status_code=503, detail={"code": "independent_reviewer_unavailable", "message": "No eligible independent reviewer is configured for this jurisdiction."})
        case.verification_status = "disputed"
        case.work_status = "disputed"
        case.independent_reviewer_subject = authority.subject
        complaint.status = "verification_disputed"
        sync_parent_complaint_status(session, complaint)
        event = _add_verification_event(session, case, "CITIZEN_VERIFICATION_DISPUTED", {
            "decision": "dispute",
            "reason": decision.reason.strip(),
            "decided_by": actor.subject,
            "independent_reviewer_subject": authority.subject,
            "decided_at": now.isoformat(),
        }, now)
        _add_verification_notification(session, case, recipient=authority.subject,
            notification_type="citizen_disputed_resolution",
            payload={"complaint_reference": public_reference, "reason": decision.reason.strip()},
            event=event, now=now)
        action = "sent_to_independent_reviewer"
        message = "Your dispute was sent to an independent reviewer. The complaint remains open."
        citizen_event = "citizen_disputed_resolution"

    session.add(ComplaintEvent(
        complaint_id=complaint.id,
        event_type=citizen_event,
        actor_subject=actor.subject,
        previous_state=previous_status,
        resulting_state=complaint.status,
        correlation_id=getattr(request.state, "correlation_id", None),
        visibility="citizen",
        occurred_at=now,
    ))
    if decision.decision == "confirm":
        _add_verification_notification(session, case, recipient=complaint.owner_subject,
            notification_type="complaint_closed_after_citizen_confirmation",
            payload={"complaint_reference": public_reference, "status": "closed"}, event=event, now=now)
    session.commit()
    return VerificationDecisionRead(
        public_reference=public_reference,
        work_status=case.work_status,
        verification_status=case.verification_status,
        action=action,
        message=message,
    )


def _apply_authority_verification_decision(
    request: Request,
    public_reference: str,
    decision: VerificationAuthorityDecision,
    session: Session,
    actor: Actor,
) -> VerificationDecisionRead:
    case, complaint = _locked_complaint_case(session, public_reference)
    if case is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Verification case was not found."})
    if case.independent_reviewer_subject != actor.directory_subject or case.verification_status not in {"review_required", "disputed"}:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Assigned verification review was not found."})
    require_staff_role(actor, "independent_reviewer")
    _require_active_reviewer(session, actor, case)
    require_resource_scope(actor, jurisdiction_id=case.jurisdiction_id, ward_id=complaint.ward_id, department_id=case.department_id)
    event_type = "INDEPENDENT_REVIEWER_VERIFICATION_DECIDED"
    actor_label = "independent_reviewer"

    now = datetime.now(timezone.utc)
    previous_status = complaint.status
    event = _add_verification_event(session, case, event_type, {
        "outcome": decision.outcome,
        "reason": decision.reason.strip(),
        "decided_by": actor.subject,
        "decision_role": actor_label,
        "resolution_evidence_ref": case.resolution_evidence_ref,
        "decided_at": now.isoformat(),
    }, now)

    if decision.outcome == "confirm_completed":
        case.verification_status = "approved"
        case.work_status = "closed"
        complaint.status = "closed"
        sync_parent_complaint_status(session, complaint)
        action = "closed"
        citizen_event = "verification_review_confirmed_completion"
        message = "The work was confirmed as complete and the complaint is closed."
        notification_type = "verification_review_closed_complaint"
    else:
        case.work_status = "in_progress"
        case.verification_status = "not_started"
        case.verification_started_at = None
        case.verification_deadline_at = None
        case.verification_reminder_sent_at = None
        case.resolution_evidence_ref = None
        case.verification_routed_at = None
        case.independent_reviewer_subject = None
        case.work_completed_at = None
        complaint.status = "in_progress"
        sync_parent_complaint_status(session, complaint)
        action = "returned_to_officer"
        citizen_event = "verification_review_returned_work_for_rework"
        message = "The work was returned to the assigned officer for further action. The complaint remains open."
        notification_type = "verification_work_returned_to_officer"

    session.add(ComplaintEvent(
        complaint_id=complaint.id,
        event_type=citizen_event,
        actor_subject=actor.subject,
        previous_state=previous_status,
        resulting_state=complaint.status,
        correlation_id=getattr(request.state, "correlation_id", None),
        visibility="citizen",
        occurred_at=now,
    ))
    _add_verification_notification(session, case, recipient=complaint.owner_subject,
        notification_type="verification_decision_recorded",
        payload={"complaint_reference": public_reference, "outcome": decision.outcome, "status": complaint.status},
        event=event, now=now)
    if decision.outcome == "return_for_work":
        _add_verification_notification(session, case, recipient=case.assigned_officer_subject,
            notification_type=notification_type,
            payload={"complaint_reference": public_reference, "reason": decision.reason.strip()},
            event=event, now=now)
        if case.independent_reviewer_subject:
            _add_verification_notification(session, case, recipient=case.independent_reviewer_subject,
                notification_type="independent_review_found_work_incomplete",
                payload={"complaint_reference": public_reference, "reason": decision.reason.strip()},
                event=event, now=now)
    session.commit()
    return VerificationDecisionRead(
        public_reference=public_reference,
        work_status=case.work_status,
        verification_status=case.verification_status,
        action=action,
        message=message,
    )


def _late_citizen_responses(session: Session, case: MonitoringCase) -> list[dict]:
    events = session.scalars(
        select(MonitoringEvent)
        .where(
            MonitoringEvent.monitoring_case_id == case.id,
            MonitoringEvent.event_type == "CITIZEN_LATE_VERIFICATION_RESPONSE",
        )
        .order_by(MonitoringEvent.occurred_at, MonitoringEvent.id)
    )
    return [event.data for event in events]


def _citizen_dispute_reason(session: Session, case: MonitoringCase) -> str | None:
    event = session.scalar(
        select(MonitoringEvent)
        .where(
            MonitoringEvent.monitoring_case_id == case.id,
            MonitoringEvent.event_type == "CITIZEN_VERIFICATION_DISPUTED",
        )
        .order_by(MonitoringEvent.occurred_at.desc(), MonitoringEvent.id.desc())
        .limit(1)
    )
    return event.data.get("reason") if event is not None else None


def _verification_context(session: Session, complaint: Complaint, case: MonitoringCase) -> VerificationReviewContextRead:
    proof_path = f"/api/v1/staff/verification-reviews/{case.complaint_reference}/proof"
    return VerificationReviewContextRead(
        public_reference=case.complaint_reference,
        complaint_status=complaint.status,
        description=complaint.description,
        location_text=complaint.location_text,
        work_status=case.work_status,
        verification_status=case.verification_status,
        verification_deadline_at=case.verification_deadline_at,
        assigned_officer_subject=case.assigned_officer_subject,
        resolution_proof_url=proof_path,
        citizen_dispute_reason=_citizen_dispute_reason(session, case),
        late_citizen_responses=_late_citizen_responses(session, case),
        complaint_events=[{
            "event_type": event.event_type,
            "occurred_at": event.occurred_at,
            "previous_state": event.previous_state,
            "resulting_state": event.resulting_state,
            "reason": event.reason,
        } for event in session.scalars(select(ComplaintEvent).where(
            ComplaintEvent.complaint_id == complaint.id,
            ComplaintEvent.visibility.in_(("citizen", "internal")),
        ).order_by(ComplaintEvent.occurred_at, ComplaintEvent.id))],
    )


def _require_active_reviewer(session: Session, actor: Actor, case: MonitoringCase) -> None:
    authority = session.scalar(select(MonitoringAuthority).where(
        MonitoringAuthority.subject == actor.directory_subject,
        MonitoringAuthority.authority_type == "independent_reviewer",
        MonitoringAuthority.jurisdiction_id == case.jurisdiction_id,
        MonitoringAuthority.department_id.is_(None),
        MonitoringAuthority.active.is_(True),
        MonitoringAuthority.subject != case.assigned_officer_subject,
    ))
    if authority is None:
        raise HTTPException(404, detail="Assigned independent reviewer was not found.")


@verification_review_router.get("/{public_reference}", response_model=VerificationReviewContextRead)
def read_independent_reviewer_case(
    public_reference: str = Path(max_length=32),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_independent_verification_reviewer),
) -> VerificationReviewContextRead:
    case, complaint = _locked_complaint_case(session, public_reference)
    if case is None or case.independent_reviewer_subject != actor.directory_subject or case.verification_status not in {"review_required", "disputed"}:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Assigned verification review was not found."})
    require_staff_role(actor, "independent_reviewer")
    _require_active_reviewer(session, actor, case)
    require_resource_scope(actor, jurisdiction_id=case.jurisdiction_id, ward_id=complaint.ward_id, department_id=case.department_id)
    return _verification_context(session, complaint, case)


@verification_review_router.post("/{public_reference}/decision", response_model=VerificationDecisionRead)
def decide_overdue_verification(
    request: Request,
    decision: VerificationAuthorityDecision,
    public_reference: str = Path(max_length=32),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_independent_verification_reviewer),
) -> VerificationDecisionRead:
    """Assigned independent reviewer decides whether proof demonstrates completion."""
    return _apply_authority_verification_decision(request, public_reference, decision, session, actor)


@verification_review_router.get("/{public_reference}/proof")
def read_independent_reviewer_proof(
    public_reference: str = Path(max_length=32),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_independent_verification_reviewer),
) -> Response:
    case = session.scalar(
        select(MonitoringCase)
        .join(Complaint, Complaint.id == MonitoringCase.complaint_id)
        .where(Complaint.public_reference == public_reference)
    )
    if case is None or case.independent_reviewer_subject != actor.directory_subject or case.verification_status not in {"review_required", "disputed"}:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Assigned verification proof was not found."})
    require_staff_role(actor, "independent_reviewer")
    _require_active_reviewer(session, actor, case)
    complaint = session.get(Complaint, case.complaint_id)
    require_resource_scope(actor, jurisdiction_id=case.jurisdiction_id, ward_id=complaint.ward_id if complaint else None, department_id=case.department_id)
    return _read_resolution_proof(session, case)


def _read_upload_bounded(upload: UploadFile) -> bytes:
    content = bytearray()
    try:
        while chunk := upload.file.read(64 * 1024):
            content.extend(chunk)
            if len(content) > MAX_IMAGE_BYTES:
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail={"code": "image_too_large", "message": "Image exceeds the 10 MiB limit."},
                )
        if not content:
            raise HTTPException(
                status_code=422,
                detail={"code": "invalid_image", "message": "A non-empty image is required."},
            )
        return bytes(content)
    finally:
        upload.file.close()


@notifications_router.get("", response_model=NotificationPage)
def read_notification_inbox(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10_000),
    unread_only: bool = Query(default=False),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_notification_recipient),
) -> NotificationPage:
    """Return only notification rows addressed to the authenticated subject."""
    recipient_subjects = {actor.subject}
    if actor.directory_subject:
        recipient_subjects.add(actor.directory_subject)
    statement = select(MonitoringNotification).where(MonitoringNotification.recipient_subject.in_(recipient_subjects))
    if unread_only:
        statement = statement.where(MonitoringNotification.read_at.is_(None))
    rows = list(session.scalars(
        statement.order_by(
            MonitoringNotification.created_at.desc(),
            MonitoringNotification.id.desc(),
        ).offset(offset).limit(limit + 1)
    ))
    has_more = len(rows) > limit
    rows = rows[:limit]
    return NotificationPage(
        items=[NotificationRead(
            notification_id=str(row.id),
            notification_type=row.notification_type,
            payload=row.payload,
            created_at=row.created_at,
            read_at=row.read_at,
        ) for row in rows],
        limit=limit,
        offset=offset,
        next_offset=offset + limit if has_more else None,
    )


@notifications_router.patch("/{notification_id}/read", response_model=NotificationRead)
def mark_notification_read(
    notification_id: UUID,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_notification_recipient),
) -> NotificationRead:
    """Mark only the authenticated recipient's notification as read; repeat calls are safe."""
    row = session.scalar(
        select(MonitoringNotification)
        .where(
            MonitoringNotification.id == notification_id,
            MonitoringNotification.recipient_subject.in_({actor.subject, actor.directory_subject} if actor.directory_subject else {actor.subject}),
        )
        .with_for_update()
    )
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Notification was not found."})
    if row.read_at is None:
        row.read_at = datetime.now(timezone.utc)
        session.commit()
        session.refresh(row)
    return NotificationRead(
        notification_id=str(row.id),
        notification_type=row.notification_type,
        payload=row.payload,
        created_at=row.created_at,
        read_at=row.read_at,
    )


@router.post("", response_model=ComplaintSubmissionRead, status_code=status.HTTP_201_CREATED)
def create_complaint(
    request: Request,
    response: Response,
    image: UploadFile = File(...),
    description: str | None = Form(default=None, max_length=5000),
    location_text: str | None = Form(default=None, max_length=500),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> ComplaintSubmissionRead:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    client_host = request.client.host if request.client is not None else "unknown"
    enforce_rate_limit(
        session,
        client_host=client_host,
        bucket="complaint-submit",
        limit=settings.anonymous_submission_rate_limit,
        settings=settings,
    )
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdecimal() and int(content_length) > MAX_IMAGE_BYTES + 256_000:
        image.file.close()
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail={"code": "request_too_large", "message": "Complaint upload exceeds the request limit."},
        )
    raw_image = _read_upload_bounded(image)
    try:
        normalized_image, _ = normalize_image(raw_image)
    except AnalystInputError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_image", "message": str(exc)},
        ) from exc
    access_secret = new_access_secret()
    verifier = access_secret_verifier(access_secret, settings)
    credential_created_at = datetime.now(timezone.utc)
    location_value = location_text.strip() if location_text and location_text.strip() else None
    location_resolution = resolve_location(session, location_value)
    try:
        media_store = PrivateLocalMediaStore(settings.complaint_media_storage_dir)
        object_key = media_store.save_image(normalized_image)
    except OSError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "media_storage_unavailable", "message": "The complaint could not be stored."},
        ) from exc
    try:
        complaint, _ = submit_complaint_with_image(
            session,
            actor_subject=None,
            description=description.strip() if description and description.strip() else None,
            location_text=location_value,
            correlation_id=request.state.correlation_id,
            object_key=object_key,
            normalized_image=normalized_image,
            access_secret_verifier=verifier,
            access_key_id=settings.anonymous_access_hmac_key_id,
            access_expires_at=credential_created_at + timedelta(days=settings.anonymous_access_secret_ttl_days),
            jurisdiction_id=location_resolution.jurisdiction_id if location_resolution else None,
            ward_id=location_resolution.ward_id if location_resolution else None,
        )
    except Exception:
        session.rollback()
        try:
            committed_reference = media_object_is_referenced(session, object_key=object_key)
        except Exception:
            # A database outage leaves the commit outcome unknown; keep media rather than
            # risk deleting an image referenced by a successfully committed complaint.
            committed_reference = True
        if not committed_reference:
            try:
                media_store.delete(object_key)
            except OSError:
                pass
        raise
    return ComplaintSubmissionRead(
        public_reference=complaint.public_reference,
        description=complaint.description,
        location_text=complaint.location_text,
        jurisdiction_id=complaint.jurisdiction_id,
        ward_id=complaint.ward_id,
        status=complaint.status,
        analysis_status="pending",
        created_at=complaint.created_at,
        access_secret=access_secret,
    )


@router.get("", response_model=ComplaintListPage)
def read_complaints(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10_000),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_citizen),
) -> ComplaintListPage:
    complaints, has_more = list_owned_complaints(
        session,
        actor_subject=actor.subject,
        offset=offset,
        limit=limit,
    )
    return ComplaintListPage(
        items=[ComplaintRead.model_validate(item) for item in complaints],
        limit=limit,
        offset=offset,
        next_offset=offset + limit if has_more else None,
    )


@router.get("/{public_reference}", response_model=ComplaintRead)
def read_complaint(
    request: Request,
    response: Response,
    public_reference: str = Path(max_length=32),
    access_secret: str | None = Header(default=None, alias="X-Complaint-Access-Token"),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
    actor: Actor | None = Depends(get_optional_citizen),
) -> ComplaintRead:
    response.headers["Cache-Control"] = "private, no-store"
    complaint, _ = _require_complaint_access(
        request=request,
        session=session,
        public_reference=public_reference,
        access_secret=access_secret,
        actor=actor,
        settings=settings,
    )
    return ComplaintRead.model_validate(complaint)


@router.get("/{public_reference}/analysis", response_model=ComplaintAnalysisStatusRead)
def read_complaint_analysis(
    request: Request,
    response: Response,
    public_reference: str = Path(max_length=32),
    access_secret: str | None = Header(default=None, alias="X-Complaint-Access-Token"),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
    actor: Actor | None = Depends(get_optional_citizen),
) -> ComplaintAnalysisStatusRead:
    response.headers["Cache-Control"] = "private, no-store"
    complaint, _ = _require_complaint_access(
        request=request,
        session=session,
        public_reference=public_reference,
        access_secret=access_secret,
        actor=actor,
        settings=settings,
    )
    job, analysis = get_complaint_analysis(session, complaint_id=complaint.id)
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "analysis_not_found", "message": "Analysis was not found."},
        )
    result = analysis.result if analysis is not None else None
    is_failed = job.status == "failed"
    return ComplaintAnalysisStatusRead(
        public_reference=complaint.public_reference,
        status=job.status,
        run_id=str(analysis.agent_run_id) if analysis is not None else None,
        result=result,
        human_review_required=is_failed or bool(result and result.get("human_review_recommended")),
        message=(
            "Analysis could not be completed. The complaint remains available for manual review."
            if is_failed
            else None
        ),
    )


@router.get("/{public_reference}/events", response_model=ComplaintEventPage)
def read_complaint_events(
    request: Request,
    response: Response,
    public_reference: str = Path(max_length=32),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10_000),
    access_secret: str | None = Header(default=None, alias="X-Complaint-Access-Token"),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
    actor: Actor | None = Depends(get_optional_citizen),
) -> ComplaintEventPage:
    response.headers["Cache-Control"] = "private, no-store"
    complaint, _ = _require_complaint_access(
        request=request,
        session=session,
        public_reference=public_reference,
        access_secret=access_secret,
        actor=actor,
        settings=settings,
    )
    events, has_more = list_citizen_visible_events(
        session,
        complaint_id=complaint.id,
        offset=offset,
        limit=limit,
    )
    return ComplaintEventPage(
        items=[ComplaintEventRead.model_validate(event) for event in events],
        limit=limit,
        offset=offset,
        next_offset=offset + limit if has_more else None,
    )


@router.post("/{public_reference}/access/revoke", status_code=status.HTTP_204_NO_CONTENT)
def revoke_complaint_access(
    request: Request,
    response: Response,
    public_reference: str = Path(max_length=32),
    access_secret: str | None = Header(default=None, alias="X-Complaint-Access-Token"),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    response.headers["Cache-Control"] = "no-store"
    client_host = request.client.host if request.client is not None else "unknown"
    credential = authorized_complaint_by_secret(
        session,
        public_reference=public_reference,
        secret=access_secret,
        client_host=client_host,
        settings=settings,
    )
    if credential is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Complaint was not found."})
    complaint, stored_credential = credential
    now = datetime.now(timezone.utc)
    stored_credential.revoked_at = now
    session.add(ComplaintEvent(
        complaint_id=complaint.id,
        event_type="anonymous_complaint_access_revoked",
        actor_subject=complaint.owner_subject,
        correlation_id=request.state.correlation_id,
        visibility="internal",
        occurred_at=now,
    ))
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
