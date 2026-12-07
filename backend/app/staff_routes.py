from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.actors import Actor
from backend.app.config import Settings, get_settings
from backend.app.database import get_session
from backend.app.storage import PrivateLocalMediaStore
from backend.app.models import (
    Complaint,
    ComplaintAnalysis,
    ComplaintEvent,
    ComplaintMedia,
    ComplaintStaffReview,
    JurisdictionReference,
    MonitoringAuthority,
    MonitoringCase,
    RoutingDepartmentReference,
    RoutingOfficerEligibility,
    RoutingSLAPolicy,
    StaffAuthorizationAudit,
    StaffCapabilityGrant,
    StaffPrincipal,
    StaffResourceScope,
    WardReference,
)
from backend.app.schemas import (
    RoutingReviewDecisionInput,
    StaffCapabilityGrantInput,
    StaffPrincipalCreate,
    StaffPrincipalUpdate,
    StaffResourceScopeInput,
    StaffReviewDecisionInput,
    VerificationReviewContextRead,
)
from backend.app.security import get_current_analyst_reviewer, get_current_independent_verification_reviewer, get_current_routing_assigner
from backend.app.staff_identity import (
    KNOWN_CAPABILITIES,
    ROLE_CAPABILITIES,
    get_current_staff,
    get_current_staff_manager,
    require_resource_scope,
    require_staff_role,
)


router = APIRouter(prefix="/api/v1/staff", tags=["staff"])
_ADMIN_ROLES = {"system_administrator"}


def _audit(session: Session, actor: Actor, target: StaffPrincipal, action: str, reason: str, changes: dict) -> None:
    session.add(StaffAuthorizationAudit(
        actor_subject=actor.subject,
        target_staff_id=target.id,
        action=action,
        reason=reason,
        changes=changes,
    ))


def _validate_scopes(session: Session, scopes: list[StaffResourceScopeInput]) -> None:
    seen: set[tuple[str, str, str | None, str | None]] = set()
    for item in scopes:
        key = (item.scope_type, item.jurisdiction_id, item.ward_id, item.department_id)
        if key in seen:
            raise HTTPException(422, detail="Duplicate resource scope.")
        seen.add(key)
        jurisdiction = session.get(JurisdictionReference, item.jurisdiction_id)
        if jurisdiction is None or not jurisdiction.active:
            raise HTTPException(422, detail="Scope must reference an active jurisdiction.")
        if item.scope_type == "ward":
            ward = session.scalar(select(WardReference).where(
                WardReference.jurisdiction_id == item.jurisdiction_id,
                WardReference.ward_id == item.ward_id,
                WardReference.active.is_(True),
            ))
            if ward is None:
                raise HTTPException(422, detail="Scope must reference an active ward in that jurisdiction.")
        if item.scope_type == "department":
            department = session.scalar(select(RoutingDepartmentReference).where(
                RoutingDepartmentReference.jurisdiction_id == item.jurisdiction_id,
                RoutingDepartmentReference.department_id == item.department_id,
                RoutingDepartmentReference.approved.is_(True),
                RoutingDepartmentReference.active.is_(True),
            ))
            if department is None:
                raise HTTPException(422, detail="Scope must reference an approved active department.")


def _validate_directory_mapping(session: Session, role: str, directory_subject: str) -> None:
    if role == "officer":
        mapped = session.scalar(select(RoutingOfficerEligibility.id).where(
            RoutingOfficerEligibility.officer_subject == directory_subject,
            RoutingOfficerEligibility.approved.is_(True),
            RoutingOfficerEligibility.active.is_(True),
        ))
    elif role in {"independent_reviewer", "senior_authority"}:
        authority_type = "independent_reviewer" if role == "independent_reviewer" else "senior_authority"
        mapped = session.scalar(select(MonitoringAuthority.id).where(
            MonitoringAuthority.subject == directory_subject,
            MonitoringAuthority.authority_type == authority_type,
            MonitoringAuthority.active.is_(True),
        ))
    else:
        return
    if mapped is None:
        raise HTTPException(422, detail="The selected staff role must map to an active matching municipal reference identity.")


def _staff_view(session: Session, principal: StaffPrincipal) -> dict:
    grants = list(session.scalars(select(StaffCapabilityGrant).where(
        StaffCapabilityGrant.staff_principal_id == principal.id,
        StaffCapabilityGrant.revoked_at.is_(None),
    )))
    scopes = list(session.scalars(select(StaffResourceScope).where(StaffResourceScope.staff_principal_id == principal.id)))
    return {
        "staff_id": str(principal.id),
        "display_name": principal.display_name,
        "role": principal.role,
        "active": principal.active,
        "capabilities": sorted(grant.capability for grant in grants),
        "grants": [{"grant_id": str(grant.id), "capability": grant.capability} for grant in grants],
        "scopes": [{"scope_id": str(s.id), "scope_type": s.scope_type, "jurisdiction_id": s.jurisdiction_id, "ward_id": s.ward_id, "department_id": s.department_id} for s in scopes],
    }


@router.get("/me")
def read_staff_profile(actor: Actor = Depends(get_current_staff)) -> dict:
    return {
        "staff_id": str(actor.staff_id),
        "role": actor.role,
        "capabilities": sorted(actor.capabilities),
        "scopes": [{"scope_type": t, "jurisdiction_id": j, "ward_id": w, "department_id": d} for t, j, w, d in actor.scopes],
    }


@router.get("/admin/principals")
def list_staff_principals(
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_staff_manager),
) -> dict:
    principals = list(session.scalars(select(StaffPrincipal).order_by(StaffPrincipal.display_name, StaffPrincipal.id)))
    return {"items": [_staff_view(session, principal) for principal in principals]}


@router.post("/admin/principals", status_code=status.HTTP_201_CREATED)
def create_staff_principal(
    payload: StaffPrincipalCreate,
    settings: Settings = Depends(get_settings),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_staff_manager),
) -> dict:
    if actor.role not in _ADMIN_ROLES:
        raise HTTPException(403, detail="Staff provisioning requires an authorized administrator.")
    allowed = ROLE_CAPABILITIES[payload.role]
    if len(payload.capabilities) != len(set(payload.capabilities)) or not set(payload.capabilities) <= allowed or not set(payload.capabilities) <= KNOWN_CAPABILITIES:
        raise HTTPException(422, detail="Requested capabilities are not allowed for this role.")
    if payload.role in {"officer", "department_administrator", "independent_reviewer", "senior_authority"} and not payload.scopes:
        raise HTTPException(422, detail="This staff role requires at least one explicit resource scope.")
    if payload.role == "department_administrator" and "complaint_analysis:review" in payload.capabilities and not any(
        scope.scope_type in {"jurisdiction", "ward"} for scope in payload.scopes
    ):
        raise HTTPException(422, detail="Agent 1 review requires an explicit jurisdiction or ward scope because no department is assigned yet.")
    _validate_scopes(session, payload.scopes)
    directory_subject = payload.directory_subject or payload.identity_subject
    _validate_directory_mapping(session, payload.role, directory_subject)
    issuer = f"{settings.supabase_url}/auth/v1" if settings.supabase_url else ""
    if not issuer:
        raise HTTPException(503, detail="Supabase staff identity is not configured.")
    if session.scalar(select(StaffPrincipal.id).where(
        StaffPrincipal.identity_issuer == issuer,
        StaffPrincipal.identity_subject == payload.identity_subject,
    )) or session.scalar(select(StaffPrincipal.id).where(StaffPrincipal.directory_subject == directory_subject)):
        raise HTTPException(409, detail="Identity or municipal reference subject is already mapped.")
    principal = StaffPrincipal(
        identity_issuer=issuer,
        identity_subject=payload.identity_subject,
        directory_subject=directory_subject,
        display_name=payload.display_name,
        role=payload.role,
        active=True,
    )
    session.add(principal)
    session.flush()
    for capability in payload.capabilities:
        session.add(StaffCapabilityGrant(
            staff_principal_id=principal.id,
            capability=capability,
            granted_by_subject=actor.subject,
            reason=payload.reason,
        ))
    for scope in payload.scopes:
        session.add(StaffResourceScope(
            staff_principal_id=principal.id,
            scope_type=scope.scope_type,
            jurisdiction_id=scope.jurisdiction_id,
            ward_id=scope.ward_id,
            department_id=scope.department_id,
        ))
    _audit(session, actor, principal, "principal_created", payload.reason, {
        "identity_subject": payload.identity_subject,
        "directory_subject": directory_subject,
        "role": payload.role,
        "capabilities": payload.capabilities,
        "scopes": [s.model_dump() for s in payload.scopes],
    })
    session.commit()
    session.refresh(principal)
    return _staff_view(session, principal)


@router.patch("/admin/principals/{staff_id}")
def update_staff_principal(
    staff_id: UUID,
    payload: StaffPrincipalUpdate,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_staff_manager),
) -> dict:
    principal = session.get(StaffPrincipal, staff_id)
    if principal is None:
        raise HTTPException(404, detail="Staff principal was not found.")
    changes: dict = {}
    if payload.display_name is not None and payload.display_name != principal.display_name:
        changes["display_name"] = {"old": principal.display_name, "new": payload.display_name}
        principal.display_name = payload.display_name
    if payload.role is not None and payload.role != principal.role:
        grants = set(session.scalars(select(StaffCapabilityGrant.capability).where(
            StaffCapabilityGrant.staff_principal_id == principal.id,
            StaffCapabilityGrant.revoked_at.is_(None),
        )))
        if not grants <= ROLE_CAPABILITIES[payload.role]:
            raise HTTPException(409, detail="Revoke capabilities incompatible with the new role first.")
        _validate_directory_mapping(session, payload.role, principal.directory_subject)
        changes["role"] = {"old": principal.role, "new": payload.role}
        principal.role = payload.role
    if payload.active is not None and payload.active != principal.active:
        changes["active"] = {"old": principal.active, "new": payload.active}
        principal.active = payload.active
    if changes:
        principal.updated_at = datetime.now(timezone.utc)
        _audit(session, actor, principal, "principal_updated", payload.reason, changes)
        session.commit()
    return _staff_view(session, principal)


@router.get("/routing-references")
def read_routing_references(
    jurisdiction_id: str = Query(min_length=1, max_length=100),
    department_id: str | None = Query(default=None, min_length=1, max_length=100),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_routing_assigner),
) -> dict:
    require_staff_role(actor, "department_administrator")
    departments_query = select(RoutingDepartmentReference).where(
        RoutingDepartmentReference.jurisdiction_id == jurisdiction_id,
        RoutingDepartmentReference.approved.is_(True), RoutingDepartmentReference.active.is_(True),
    )
    if department_id:
        require_resource_scope(actor, jurisdiction_id=jurisdiction_id, department_id=department_id)
        departments_query = departments_query.where(RoutingDepartmentReference.department_id == department_id)
    departments = [row for row in session.scalars(departments_query) if actor.can_access(jurisdiction_id, department_id=row.department_id)]
    if department_id and not departments:
        raise HTTPException(404, detail="Approved routing references were not found.")
    if not department_id:
        return {"departments": [{"department_id": row.department_id, "display_name": row.display_name} for row in departments], "officers": [], "sla_policies": []}
    officers = list(session.execute(select(RoutingOfficerEligibility, StaffPrincipal).join(
        StaffPrincipal, StaffPrincipal.directory_subject == RoutingOfficerEligibility.officer_subject
    ).join(StaffCapabilityGrant, StaffCapabilityGrant.staff_principal_id == StaffPrincipal.id).where(
        RoutingOfficerEligibility.jurisdiction_id == jurisdiction_id,
        RoutingOfficerEligibility.department_id == department_id,
        RoutingOfficerEligibility.approved.is_(True), RoutingOfficerEligibility.active.is_(True),
        StaffPrincipal.active.is_(True), StaffPrincipal.role == "officer",
        StaffCapabilityGrant.capability == "complaint:resolve", StaffCapabilityGrant.revoked_at.is_(None),
    )))
    slas = list(session.scalars(select(RoutingSLAPolicy).where(
        RoutingSLAPolicy.jurisdiction_id == jurisdiction_id,
        RoutingSLAPolicy.department_id == department_id,
        RoutingSLAPolicy.approved.is_(True), RoutingSLAPolicy.active.is_(True),
    )))
    return {
        "departments": [{"department_id": row.department_id, "display_name": row.display_name} for row in departments],
        "officers": [{"officer_subject": eligibility.officer_subject, "display_name": principal.display_name, "workload": eligibility.workload, "capacity": eligibility.capacity} for eligibility, principal in officers],
        "sla_policies": [{"policy_id": row.policy_id, "version": row.version, "duration_seconds": row.duration_seconds} for row in slas],
    }


@router.post("/admin/principals/{staff_id}/grants", status_code=status.HTTP_201_CREATED)
def grant_staff_capability(
    staff_id: UUID,
    payload: StaffCapabilityGrantInput,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_staff_manager),
) -> dict:
    principal = session.get(StaffPrincipal, staff_id)
    if principal is None:
        raise HTTPException(404, detail="Staff principal was not found.")
    if payload.capability not in ROLE_CAPABILITIES[principal.role]:
        raise HTTPException(422, detail="Capability is not allowed for this role.")
    if session.scalar(select(StaffCapabilityGrant.id).where(
        StaffCapabilityGrant.staff_principal_id == principal.id,
        StaffCapabilityGrant.capability == payload.capability,
        StaffCapabilityGrant.revoked_at.is_(None),
    )):
        raise HTTPException(409, detail="Capability is already granted.")
    grant = StaffCapabilityGrant(
        staff_principal_id=principal.id,
        capability=payload.capability,
        granted_by_subject=actor.subject,
        reason=payload.reason,
    )
    session.add(grant)
    _audit(session, actor, principal, "capability_granted", payload.reason, {"capability": payload.capability})
    session.commit()
    return {"grant_id": str(grant.id), "capability": grant.capability}


@router.delete("/admin/principals/{staff_id}/grants/{grant_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_staff_capability(
    staff_id: UUID,
    grant_id: UUID,
    reason: str = Query(min_length=1, max_length=500),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_staff_manager),
) -> None:
    principal = session.get(StaffPrincipal, staff_id)
    grant = session.get(StaffCapabilityGrant, grant_id)
    if principal is None or grant is None or grant.staff_principal_id != staff_id or grant.revoked_at is not None:
        raise HTTPException(404, detail="Active capability grant was not found.")
    grant.revoked_at = datetime.now(timezone.utc)
    grant.revoked_by_subject = actor.subject
    _audit(session, actor, principal, "capability_revoked", reason, {"capability": grant.capability})
    session.commit()


@router.post("/admin/principals/{staff_id}/scopes", status_code=status.HTTP_201_CREATED)
def add_staff_scope(
    staff_id: UUID,
    payload: StaffResourceScopeInput,
    reason: str = Query(min_length=1, max_length=500),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_staff_manager),
) -> dict:
    principal = session.get(StaffPrincipal, staff_id)
    if principal is None:
        raise HTTPException(404, detail="Staff principal was not found.")
    _validate_scopes(session, [payload])
    duplicate = session.scalar(select(StaffResourceScope.id).where(
        StaffResourceScope.staff_principal_id == principal.id,
        StaffResourceScope.scope_type == payload.scope_type,
        StaffResourceScope.jurisdiction_id == payload.jurisdiction_id,
        StaffResourceScope.ward_id == payload.ward_id,
        StaffResourceScope.department_id == payload.department_id,
    ))
    if duplicate:
        raise HTTPException(409, detail="Resource scope already exists.")
    scope = StaffResourceScope(staff_principal_id=principal.id, **payload.model_dump())
    session.add(scope)
    _audit(session, actor, principal, "resource_scope_granted", reason, payload.model_dump())
    session.commit()
    return {"scope_id": str(scope.id), **payload.model_dump()}


@router.delete("/admin/principals/{staff_id}/scopes/{scope_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_staff_scope(
    staff_id: UUID,
    scope_id: UUID,
    reason: str = Query(min_length=1, max_length=500),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_staff_manager),
) -> None:
    principal = session.get(StaffPrincipal, staff_id)
    scope = session.get(StaffResourceScope, scope_id)
    if principal is None or scope is None or scope.staff_principal_id != staff_id:
        raise HTTPException(404, detail="Resource scope was not found.")
    old = {"scope_type": scope.scope_type, "jurisdiction_id": scope.jurisdiction_id, "ward_id": scope.ward_id, "department_id": scope.department_id}
    _audit(session, actor, principal, "resource_scope_revoked", reason, old)
    session.delete(scope)
    session.commit()


@router.get("/admin/audit")
def read_staff_authorization_audit(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10_000),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_staff_manager),
) -> dict:
    rows = list(session.scalars(select(StaffAuthorizationAudit).order_by(
        StaffAuthorizationAudit.occurred_at.desc(), StaffAuthorizationAudit.id.desc()
    ).offset(offset).limit(limit + 1)))
    more = len(rows) > limit
    rows = rows[:limit]
    return {"items": [{"audit_id": str(r.id), "actor_subject": r.actor_subject, "target_staff_id": str(r.target_staff_id), "action": r.action, "reason": r.reason, "changes": r.changes, "occurred_at": r.occurred_at} for r in rows], "limit": limit, "offset": offset, "next_offset": offset + limit if more else None}


@router.get("/officer/complaints")
def list_assigned_officer_complaints(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10_000),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_staff),
) -> dict:
    require_staff_role(actor, "officer")
    if "complaint:resolve" not in actor.capabilities:
        raise HTTPException(403, detail="The complaint:resolve capability is required.")
    rows = list(session.execute(select(Complaint, MonitoringCase).join(
        MonitoringCase, MonitoringCase.complaint_id == Complaint.id
    ).where(MonitoringCase.assigned_officer_subject == actor.directory_subject).order_by(
        Complaint.created_at.desc(), Complaint.id.desc()
    )))
    rows = [(complaint, case) for complaint, case in rows if actor.can_access(complaint.jurisdiction_id, complaint.ward_id, case.department_id)]
    page = rows[offset:offset + limit + 1]
    more = len(page) > limit
    page = page[:limit]
    return {"items": [{"public_reference": c.public_reference, "description": c.description, "location_text": c.location_text, "jurisdiction_id": c.jurisdiction_id, "ward_id": c.ward_id, "department_id": m.department_id, "status": c.status, "work_status": m.work_status, "sla_deadline_at": m.sla_deadline_at} for c, m in page], "limit": limit, "offset": offset, "next_offset": offset + limit if more else None}


@router.get("/officer/complaints/{public_reference}")
def read_assigned_officer_complaint(
    public_reference: str,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_staff),
) -> dict:
    require_staff_role(actor, "officer")
    result = session.execute(select(Complaint, MonitoringCase).join(
        MonitoringCase, MonitoringCase.complaint_id == Complaint.id
    ).where(Complaint.public_reference == public_reference, MonitoringCase.assigned_officer_subject == actor.directory_subject)).first()
    if result is None:
        raise HTTPException(404, detail="Assigned work item was not found.")
    complaint, case = result
    require_resource_scope(actor, jurisdiction_id=complaint.jurisdiction_id, ward_id=complaint.ward_id, department_id=case.department_id)
    events = list(session.scalars(select(ComplaintEvent).where(ComplaintEvent.complaint_id == complaint.id).order_by(ComplaintEvent.occurred_at, ComplaintEvent.id)))
    analysis = session.scalar(select(ComplaintAnalysis).where(ComplaintAnalysis.complaint_id == complaint.id).order_by(ComplaintAnalysis.created_at.desc()))
    return {"complaint": {"public_reference": complaint.public_reference, "description": complaint.description, "location_text": complaint.location_text, "jurisdiction_id": complaint.jurisdiction_id, "ward_id": complaint.ward_id, "status": complaint.status, "created_at": complaint.created_at}, "work": {"department_id": case.department_id, "work_status": case.work_status, "sla_status": case.sla_status, "sla_deadline_at": case.sla_deadline_at, "proof_url": f"/api/v1/staff/complaints/{public_reference}/resolution-proof" if case.resolution_evidence_ref else None}, "analysis": analysis.result if analysis else None, "events": [{"event_type": e.event_type, "occurred_at": e.occurred_at, "reason": e.reason} for e in events]}


def _read_staff_evidence(session: Session, complaint: Complaint, purpose: str) -> Response:
    media = session.scalar(select(ComplaintMedia).where(
        ComplaintMedia.complaint_id == complaint.id,
        ComplaintMedia.purpose == purpose,
    ).order_by(ComplaintMedia.created_at.desc()))
    if media is None:
        raise HTTPException(404, detail="Evidence was not found.")
    try:
        content = PrivateLocalMediaStore(get_settings().complaint_media_storage_dir).read_image(media.object_key)
    except (OSError, ValueError):
        raise HTTPException(404, detail="Evidence was not found.") from None
    return Response(content=content, media_type="image/jpeg", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/officer/complaints/{public_reference}/image")
def read_assigned_officer_complaint_image(public_reference: str, session: Session = Depends(get_session), actor: Actor = Depends(get_current_staff)) -> Response:
    require_staff_role(actor, "officer")
    result = session.execute(select(Complaint, MonitoringCase).join(MonitoringCase, MonitoringCase.complaint_id == Complaint.id).where(
        Complaint.public_reference == public_reference,
        MonitoringCase.assigned_officer_subject == actor.directory_subject,
    )).first()
    if result is None:
        raise HTTPException(404, detail="Assigned work item was not found.")
    complaint, case = result
    require_resource_scope(actor, jurisdiction_id=complaint.jurisdiction_id, ward_id=complaint.ward_id, department_id=case.department_id)
    return _read_staff_evidence(session, complaint, "complaint_image_normalized")


@router.get("/officer/complaints/{public_reference}/resolution-proof")
def read_assigned_officer_resolution_proof(public_reference: str, session: Session = Depends(get_session), actor: Actor = Depends(get_current_staff)) -> Response:
    require_staff_role(actor, "officer")
    result = session.execute(select(Complaint, MonitoringCase).join(MonitoringCase, MonitoringCase.complaint_id == Complaint.id).where(
        Complaint.public_reference == public_reference,
        MonitoringCase.assigned_officer_subject == actor.directory_subject,
    )).first()
    if result is None:
        raise HTTPException(404, detail="Assigned work item was not found.")
    complaint, case = result
    require_resource_scope(actor, jurisdiction_id=complaint.jurisdiction_id, ward_id=complaint.ward_id, department_id=case.department_id)
    return _read_staff_evidence(session, complaint, "resolution_proof_normalized")


@router.get("/verification-reviews")
def list_assigned_verification_reviews(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10_000),
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_independent_verification_reviewer),
) -> dict:
    require_staff_role(actor, "independent_reviewer")
    rows = list(session.execute(select(Complaint, MonitoringCase).join(
        MonitoringCase, MonitoringCase.complaint_id == Complaint.id
    ).where(
        MonitoringCase.independent_reviewer_subject == actor.directory_subject,
        MonitoringCase.verification_status.in_(("review_required", "disputed")),
    ).order_by(MonitoringCase.updated_at, MonitoringCase.id)))
    rows = [(c, m) for c, m in rows if actor.can_access(c.jurisdiction_id, c.ward_id, m.department_id)]
    page = rows[offset:offset + limit + 1]
    more = len(page) > limit
    page = page[:limit]
    return {"items": [{"public_reference": c.public_reference, "description": c.description, "location_text": c.location_text, "verification_status": m.verification_status, "verification_deadline_at": m.verification_deadline_at} for c, m in page], "limit": limit, "offset": offset, "next_offset": offset + limit if more else None}


@router.post("/complaint-analysis/reviews/{public_reference}/decision", status_code=status.HTTP_201_CREATED)
def record_analysis_review_decision(
    public_reference: str,
    payload: StaffReviewDecisionInput,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_analyst_reviewer),
) -> dict:
    require_staff_role(actor, "department_administrator")
    complaint = session.scalar(select(Complaint).where(Complaint.public_reference == public_reference).with_for_update())
    if complaint is None:
        raise HTTPException(404, detail="Review item was not found.")
    require_resource_scope(actor, jurisdiction_id=complaint.jurisdiction_id, ward_id=complaint.ward_id)
    analysis = session.scalar(select(ComplaintAnalysis).where(ComplaintAnalysis.complaint_id == complaint.id).order_by(ComplaintAnalysis.created_at.desc()))
    if analysis is None:
        raise HTTPException(409, detail="There is no completed analysis to review.")
    review = ComplaintStaffReview(complaint_id=complaint.id, analysis_id=analysis.id, review_type="analysis", decision=payload.decision, reason=payload.reason, reviewer_subject=actor.subject)
    session.add(review)
    session.add(ComplaintEvent(complaint_id=complaint.id, event_type="agent1_analysis_review_recorded", actor_subject=actor.subject, resulting_state=complaint.status, reason=f"{payload.decision}: {payload.reason}", visibility="internal"))
    session.commit()
    return {"review_id": str(review.id), "public_reference": public_reference, "decision": review.decision, "recorded_at": review.created_at}


@router.post("/routing-proposals/{proposal_id}/decision", status_code=status.HTTP_201_CREATED)
def record_routing_review_decision(
    proposal_id: UUID,
    payload: RoutingReviewDecisionInput,
    session: Session = Depends(get_session),
    actor: Actor = Depends(get_current_routing_assigner),
) -> dict:
    require_staff_role(actor, "department_administrator")
    from backend.app.models import RoutingProposal
    proposal = session.get(RoutingProposal, proposal_id)
    if proposal is None:
        raise HTTPException(404, detail="Routing proposal was not found.")
    issue = next((i for i in proposal.result.get("issues", []) if i.get("issue_id") == payload.issue_id), None)
    complaint = session.get(Complaint, proposal.complaint_id)
    if issue is None or complaint is None:
        raise HTTPException(404, detail="Routing proposal issue was not found.")
    recommendation = issue.get("department_recommendation") or {}
    dept_label = recommendation.get("department_label")
    department = session.scalar(select(RoutingDepartmentReference).where(
        RoutingDepartmentReference.jurisdiction_id == complaint.jurisdiction_id,
        RoutingDepartmentReference.display_name == dept_label,
        RoutingDepartmentReference.active.is_(True),
    )) if dept_label else None
    require_resource_scope(actor, jurisdiction_id=complaint.jurisdiction_id, ward_id=complaint.ward_id, department_id=department.department_id if department else None)
    review = ComplaintStaffReview(complaint_id=complaint.id, routing_proposal_id=proposal.id, issue_id=payload.issue_id, review_type="routing", decision=payload.decision, reason=payload.reason, reviewer_subject=actor.subject)
    session.add(review)
    session.add(ComplaintEvent(complaint_id=complaint.id, event_type="agent2_routing_review_recorded", actor_subject=actor.subject, resulting_state=complaint.status, reason=f"issue={payload.issue_id}; decision={payload.decision}; {payload.reason}", visibility="internal"))
    session.commit()
    return {"review_id": str(review.id), "proposal_id": str(proposal.id), "issue_id": payload.issue_id, "decision": payload.decision, "recorded_at": review.created_at}

