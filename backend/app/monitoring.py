"""Application integration points for Agent 2 and resolution workflows."""
from datetime import datetime, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.models import Complaint, MonitoringCase


class MonitoringRegistrationError(ValueError):
    pass


def register_monitoring_case(
    session: Session,
    *,
    complaint_id: UUID,
    complaint_reference: str,
    jurisdiction_id: str,
    jurisdiction_timezone: str | None = None,
    department_id: str,
    assigned_officer_subject: str,
    sla_policy_id: str,
    sla_policy_version: str,
    sla_deadline_at: datetime,
) -> MonitoringCase:
    """Persist Agent 2's already-validated SLA assignment for Agent 3 to monitor.

    Call this in the same transaction that persists the validated ticket routing.
    This function does not choose or calculate an SLA.
    """
    if sla_deadline_at.tzinfo is None or sla_deadline_at.utcoffset() is None:
        raise MonitoringRegistrationError("SLA deadline must be timezone-aware.")
    if not all((jurisdiction_id, department_id, assigned_officer_subject, sla_policy_id, sla_policy_version)):
        raise MonitoringRegistrationError("Routing and versioned SLA references are required.")
    if jurisdiction_timezone is not None:
        try:
            ZoneInfo(jurisdiction_timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise MonitoringRegistrationError("Jurisdiction timezone must be a valid IANA timezone name.") from None
    complaint = session.get(Complaint, complaint_id)
    if complaint is None or complaint.public_reference != complaint_reference:
        raise MonitoringRegistrationError("Complaint ID and public reference do not match an existing complaint.")

    normalized_deadline = sla_deadline_at.astimezone(timezone.utc)
    case = session.scalar(
        select(MonitoringCase).where(MonitoringCase.complaint_id == complaint_id).with_for_update()
    )
    values = {
        "complaint_reference": complaint_reference,
        "jurisdiction_id": jurisdiction_id,
        "jurisdiction_timezone": jurisdiction_timezone,
        "department_id": department_id,
        "assigned_officer_subject": assigned_officer_subject,
        "sla_policy_id": sla_policy_id,
        "sla_policy_version": sla_policy_version,
        "sla_deadline_at": normalized_deadline,
    }
    if case is not None:
        existing_deadline = case.sla_deadline_at
        if existing_deadline.tzinfo is None or existing_deadline.utcoffset() is None:
            existing_deadline = existing_deadline.replace(tzinfo=timezone.utc)
        if all(
            (existing_deadline == value if key == "sla_deadline_at" else getattr(case, key) == value)
            for key, value in values.items()
        ):
            return case
        raise MonitoringRegistrationError("A different monitoring assignment already exists for this complaint.")

    case = MonitoringCase(
        complaint_id=complaint_id,
        **values,
        work_status="assigned",
        sla_status="active",
        escalation_status="none",
        verification_status="not_started",
    )
    session.add(case)
    session.flush()
    return case


def record_resolution_submission(
    session: Session,
    *,
    complaint_id: UUID,
    actor_subject: str,
    evidence_ref: str,
    verification_deadline_at: datetime,
    submitted_at: datetime | None = None,
) -> MonitoringCase:
    """Record officer completion; the monitor starts citizen verification on its next scan."""
    case = session.query(MonitoringCase).filter_by(complaint_id=complaint_id).with_for_update().one_or_none()
    if case is None:
        raise MonitoringRegistrationError("No monitoring record exists for the complaint.")
    if case.assigned_officer_subject != actor_subject:
        raise MonitoringRegistrationError("Only the assigned officer may submit resolution proof.")
    if not evidence_ref.strip():
        raise MonitoringRegistrationError("A private evidence reference is required.")
    if case.work_status not in {"assigned", "in_progress"}:
        raise MonitoringRegistrationError("The work item is not in a resolvable state.")
    now = submitted_at or datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None or verification_deadline_at.tzinfo is None or verification_deadline_at.utcoffset() is None:
        raise MonitoringRegistrationError("Submission and verification deadlines must be timezone-aware.")
    now = now.astimezone(timezone.utc)
    deadline = verification_deadline_at.astimezone(timezone.utc)
    if deadline <= now:
        raise MonitoringRegistrationError("Verification deadline must be in the future.")
    case.work_status = "resolution_submitted"
    case.work_completed_at = now
    case.resolution_evidence_ref = evidence_ref
    case.verification_status = "not_started"
    case.verification_deadline_at = deadline
    case.verification_started_at = now
    case.verification_reminder_sent_at = None
    session.flush()
    return case


def calculate_verification_deadline(
    started_at: datetime,
    jurisdiction_timezone: str | None,
    *,
    calendar_days: int = 7,
) -> tuple[datetime, str, bool]:
    """Return the same local wall time N calendar days later, as a UTC instant.

    Missing jurisdiction timezone uses the explicit UTC fallback and is surfaced
    in the persisted verification-start event and citizen notification. At an
    ambiguous DST time, choose the earlier occurrence (fold=0). If that local
    time does not exist, move forward to the first valid local minute.
    """
    if started_at.tzinfo is None or started_at.utcoffset() is None:
        raise MonitoringRegistrationError("Verification start time must be timezone-aware.")
    if calendar_days < 1:
        raise MonitoringRegistrationError("Verification calendar days must be positive.")
    timezone_fallback = jurisdiction_timezone is None
    timezone_name = jurisdiction_timezone or "UTC"
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        raise MonitoringRegistrationError("Jurisdiction timezone must be a valid IANA timezone name.") from None

    local_start = started_at.astimezone(zone)
    target_wall_time = local_start.replace(tzinfo=None) + timedelta(days=calendar_days)
    # A jurisdiction may have a DST gap or a skipped local day. Bounded search
    # applies the documented forward-to-first-valid-time rule without guessing.
    for minute in range(24 * 60 + 1):
        candidate_wall_time = target_wall_time + timedelta(minutes=minute)
        candidate = candidate_wall_time.replace(tzinfo=zone, fold=0)
        round_trip = candidate.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)
        if round_trip == candidate_wall_time:
            return candidate.astimezone(timezone.utc), timezone_name, timezone_fallback
    raise MonitoringRegistrationError("Could not resolve the jurisdiction's local verification deadline.")





