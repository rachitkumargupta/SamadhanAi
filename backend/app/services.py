import hashlib
import secrets
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.app.domain.lifecycle import (
    ComplaintState,
    TransitionContext,
    validate_transition,
)
from backend.app.models import (
    BackgroundJob,
    AnonymousComplaintCredential,
    Complaint,
    ComplaintAnalysis,
    ComplaintEvent,
    ComplaintMedia,
    ComplaintStaffReview,
)
from backend.app.schemas import ComplaintCreate


def sync_parent_complaint_status(session: Session, child: Complaint, *, actor_subject: str = "system:composite_status") -> None:
    """Derive the composite parent projection from persisted child statuses."""
    if child.parent_complaint_id is None:
        return
    parent = session.scalar(select(Complaint).where(Complaint.id == child.parent_complaint_id).with_for_update())
    if parent is None:
        return
    states = list(session.scalars(select(Complaint.status).where(Complaint.parent_complaint_id == parent.id)))
    if not states:
        return
    if all(state == "closed" for state in states):
        aggregate = "closed"
    elif "verification_disputed" in states:
        aggregate = "verification_disputed"
    elif "in_progress" in states:
        aggregate = "in_progress"
    elif "resolved_pending_verification" in states:
        aggregate = "resolved_pending_verification"
    elif "assigned" in states:
        aggregate = "assigned"
    elif any(state in {"closed", "rejected", "withdrawn"} for state in states):
        aggregate = "in_progress"
    else:
        aggregate = parent.status
    if aggregate == parent.status:
        return
    previous = parent.status
    parent.status = aggregate
    session.add(ComplaintEvent(
        complaint_id=parent.id, event_type="composite_parent_status_synchronized",
        actor_subject=actor_subject, previous_state=previous, resulting_state=aggregate,
        reason="Parent status derived from persisted child complaint states.", visibility="internal",
    ))


def new_public_reference() -> str:
    return f"SAM-{secrets.token_urlsafe(12).replace('-', 'A').replace('_', 'B').upper()}"


def submit_complaint(
    session: Session,
    *,
    actor_subject: str,
    payload: ComplaintCreate,
    correlation_id: str,
) -> Complaint:
    complaint = Complaint(
        public_reference=new_public_reference(),
        owner_subject=actor_subject,
        description=payload.description,
        location_text=payload.location_text,
        status=ComplaintState.SUBMITTED.value,
    )
    session.add(complaint)
    session.flush()
    session.add(
        ComplaintEvent(
            complaint_id=complaint.id,
            event_type="complaint_registered",
            actor_subject=actor_subject,
            previous_state=None,
            resulting_state=ComplaintState.SUBMITTED.value,
            correlation_id=correlation_id,
            visibility="citizen",
        )
    )
    session.commit()
    session.refresh(complaint)
    return complaint


def submit_complaint_with_image(
    session: Session,
    *,
    actor_subject: str | None,
    description: str | None,
    location_text: str | None,
    correlation_id: str,
    object_key: str,
    normalized_image: bytes,
    access_secret_verifier: str | None = None,
    access_key_id: str | None = None,
    access_expires_at: datetime | None = None,
    jurisdiction_id: str | None = None,
    ward_id: str | None = None,
) -> tuple[Complaint, BackgroundJob]:
    """Atomically persist complaint, access credential, media, event, and job intent."""
    anonymous_credential_id = uuid4() if actor_subject is None else None
    if actor_subject is None and not (
        access_secret_verifier and access_key_id and access_expires_at
    ):
        raise ValueError("Anonymous intake requires a verifier, key ID, and expiry.")
    effective_subject = actor_subject or f"anonymous:{anonymous_credential_id}"
    complaint = Complaint(
        public_reference=new_public_reference(),
        owner_subject=effective_subject,
        description=description,
        location_text=location_text,
        jurisdiction_id=jurisdiction_id,
        ward_id=ward_id,
        status=ComplaintState.SUBMITTED.value,
    )
    session.add(complaint)
    try:
        session.flush()
        if anonymous_credential_id is not None:
            session.add(
                AnonymousComplaintCredential(
                    id=anonymous_credential_id,
                    complaint_id=complaint.id,
                    token_verifier=access_secret_verifier,
                    key_id=access_key_id,
                    expires_at=access_expires_at,
                )
            )
        media = ComplaintMedia(
            complaint_id=complaint.id,
            object_key=object_key,
            media_type="image/jpeg",
            purpose="complaint_image_normalized",
            size_bytes=len(normalized_image),
            sha256=hashlib.sha256(normalized_image).hexdigest(),
            uploaded_by=effective_subject,
        )
        session.add(media)
        session.flush()
        session.add(
            ComplaintEvent(
                complaint_id=complaint.id,
                event_type="complaint_registered",
                actor_subject=effective_subject,
                previous_state=None,
                resulting_state=ComplaintState.SUBMITTED.value,
                correlation_id=correlation_id,
                visibility="citizen",
            )
        )
        job = BackgroundJob(
            complaint_id=complaint.id,
            media_id=media.id,
            work_type="complaint_analysis",
            idempotency_key=f"complaint_analysis:{complaint.id}",
            status="pending",
            max_attempts=3,
        )
        session.add(job)
        session.commit()
        session.refresh(complaint)
        session.refresh(job)
    except Exception:
        session.rollback()
        raise
    return complaint, job


def get_owned_complaint(
    session: Session, *, public_reference: str, actor_subject: str
) -> Complaint | None:
    statement = select(Complaint).where(
        Complaint.public_reference == public_reference,
        Complaint.owner_subject == actor_subject,
    )
    return session.scalar(statement)


def get_complaint_analysis(
    session: Session, *, complaint_id: UUID
) -> tuple[BackgroundJob | None, ComplaintAnalysis | None]:
    job = session.scalar(
        select(BackgroundJob)
        .where(
            BackgroundJob.complaint_id == complaint_id,
            BackgroundJob.work_type == "complaint_analysis",
        )
        .order_by(BackgroundJob.created_at.desc())
    )
    analysis = session.scalar(
        select(ComplaintAnalysis)
        .where(ComplaintAnalysis.complaint_id == complaint_id)
        .order_by(ComplaintAnalysis.created_at.desc())
    )
    return job, analysis


def media_object_is_referenced(session: Session, *, object_key: str) -> bool:
    return session.scalar(
        select(ComplaintMedia.id).where(ComplaintMedia.object_key == object_key)
    ) is not None


def list_analysis_review_items(
    session: Session, *, offset: int, limit: int, scopes: list[tuple[str, str, str | None, str | None]] | None = None
) -> tuple[list[tuple[Complaint, BackgroundJob, ComplaintAnalysis | None]], bool]:
    if scopes is not None:
        scope_conditions = []
        for scope_type, jurisdiction_id, ward_id, _department_id in scopes:
            if scope_type == "jurisdiction":
                scope_conditions.append(Complaint.jurisdiction_id == jurisdiction_id)
            elif scope_type == "ward":
                scope_conditions.append(and_(Complaint.jurisdiction_id == jurisdiction_id, Complaint.ward_id == ward_id))
        if not scope_conditions:
            return [], False
    else:
        scope_conditions = None
    needs_human_review = ComplaintAnalysis.result["human_review_recommended"].as_boolean().is_(True)
    latest_analysis_review = (
        select(ComplaintStaffReview.decision)
        .where(
            ComplaintStaffReview.complaint_id == Complaint.id,
            ComplaintStaffReview.review_type == "analysis",
        )
        .order_by(ComplaintStaffReview.created_at.desc(), ComplaintStaffReview.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    statement = (
        select(Complaint, BackgroundJob, ComplaintAnalysis)
        .join(BackgroundJob, BackgroundJob.complaint_id == Complaint.id)
        .outerjoin(ComplaintAnalysis, ComplaintAnalysis.complaint_id == Complaint.id)
        .where(
            BackgroundJob.work_type == "complaint_analysis",
            or_(BackgroundJob.status == "failed", needs_human_review),
            latest_analysis_review.is_distinct_from("accepted_as_recommendation"),
        )
        .order_by(Complaint.created_at.asc(), Complaint.id.asc())
        .offset(offset)
        .limit(limit + 1)
    )
    if scope_conditions is not None:
        statement = statement.where(or_(*scope_conditions))
    rows = list(session.execute(statement).all())
    has_more = len(rows) > limit
    return rows[:limit], has_more


def get_complaint_media(session: Session, *, public_reference: str) -> ComplaintMedia | None:
    needs_human_review = ComplaintAnalysis.result["human_review_recommended"].as_boolean().is_(True)
    statement = (
        select(ComplaintMedia)
        .join(Complaint, Complaint.id == ComplaintMedia.complaint_id)
        .join(BackgroundJob, BackgroundJob.complaint_id == Complaint.id)
        .outerjoin(ComplaintAnalysis, ComplaintAnalysis.complaint_id == Complaint.id)
        .where(
            Complaint.public_reference == public_reference,
            ComplaintMedia.purpose == "complaint_image_normalized",
            BackgroundJob.work_type == "complaint_analysis",
            or_(BackgroundJob.status == "failed", needs_human_review),
        )
        .order_by(ComplaintMedia.created_at.desc())
    )
    return session.scalars(statement).first()


def list_owned_complaints(
    session: Session, *, actor_subject: str, offset: int, limit: int
) -> tuple[list[Complaint], bool]:
    statement = (
        select(Complaint)
        .where(Complaint.owner_subject == actor_subject)
        .order_by(Complaint.created_at.desc(), Complaint.id.desc())
        .offset(offset)
        .limit(limit + 1)
    )
    results = list(session.scalars(statement).all())
    has_more = len(results) > limit
    return results[:limit], has_more


def list_citizen_visible_events(
    session: Session,
    *,
    complaint_id: UUID,
    offset: int,
    limit: int,
) -> tuple[list[ComplaintEvent], bool]:
    statement = (
        select(ComplaintEvent)
        .where(
            ComplaintEvent.complaint_id == complaint_id,
            ComplaintEvent.visibility == "citizen",
        )
        .order_by(ComplaintEvent.occurred_at, ComplaintEvent.id)
        .offset(offset)
        .limit(limit + 1)
    )
    results = list(session.scalars(statement).all())
    has_more = len(results) > limit
    return results[:limit], has_more


def transition_complaint(
    session: Session,
    *,
    public_reference: str,
    context: TransitionContext,
    target_state: str,
    correlation_id: str | None = None,
    citizen_visible: bool = False,
) -> Complaint | None:
    """Apply a candidate transition and its audit event in one transaction.

    This internal operation is not exposed by an API route. Callers must build
    ``context`` from a verified actor and server-side ownership/assignment data;
    once an assignment model exists, its scope must be checked before calling.
    """

    complaint = session.scalar(
        select(Complaint)
        .where(Complaint.public_reference == public_reference)
        .with_for_update()
    )
    if complaint is None:
        return None

    try:
        previous_state = complaint.status
        next_state = validate_transition(previous_state, target_state, context)
        complaint.status = next_state.value
        session.add(
            ComplaintEvent(
                complaint_id=complaint.id,
                event_type="complaint_state_changed",
                actor_subject=context.actor_subject,
                previous_state=previous_state,
                resulting_state=next_state.value,
                reason=context.reason,
                correlation_id=correlation_id,
                visibility="citizen" if citizen_visible else "internal",
            )
        )
        session.commit()
        session.refresh(complaint)
    except Exception:
        session.rollback()
        raise
    return complaint
