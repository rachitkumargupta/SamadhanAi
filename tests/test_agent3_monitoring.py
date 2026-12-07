from __future__ import annotations

import json
import os
import time
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo
from unittest.mock import patch

import jwt
from fastapi.testclient import TestClient
from PIL import Image
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from backend.app.agents.monitoring_escalation import (
    AuthorityCandidate,
    EscalationAgentError,
    EscalationEvent,
    EscalationOutcome,
    EscalationProposal,
    GeminiEscalationProvider,
    MonitoringEscalationAgent,
)
from backend.app.config import get_settings
from backend.app.database import get_session
from backend.app.main import app
from backend.app.models import (
    Complaint,
    MonitoringAuthority,
    MonitoringCase,
    MonitoringEvent,
    MonitoringJob,
    MonitoringNotification,
    StaffCapabilityGrant,
    StaffPrincipal,
    StaffResourceScope,
)
from backend.app.monitoring import calculate_verification_deadline
from backend.app.workers.monitoring_worker import MonitoringWorker


def _event(authorities: list[AuthorityCandidate] | None = None) -> EscalationEvent:
    return EscalationEvent(
        event_id=str(uuid4()), event_type="SLA_BREACHED", breach_confirmed=True,
        complaint_reference="SAM-TEST", ticket_reference="SAM-TEST", ticket_state="in_progress",
        sla_policy_id="policy-test", sla_policy_version="1", deadline_utc="2026-01-01T00:00:00+00:00",
        breached_at_utc="2026-01-01T00:01:00+00:00", escalation_hierarchy=authorities or [],
        case_history=["SLA deadline passed without proof."],
    )


class _FakeGeminiModels:
    def __init__(self, text: str):
        self.text = text
        self.kwargs = None

    def generate_content(self, **kwargs):
        self.kwargs = kwargs
        return SimpleNamespace(text=self.text)


class _StubEscalationProvider:
    def __init__(self, *, fail_first: bool = False):
        self.calls = 0
        self.fail_first = fail_first

    def propose(self, *, event: EscalationEvent) -> EscalationProposal:
        self.calls += 1
        if self.fail_first and self.calls == 1:
            raise RuntimeError("simulated provider outage")
        target = event.escalation_hierarchy[0].authority_id if event.escalation_hierarchy else None
        return EscalationProposal(
            outcome=EscalationOutcome.COMPLETED,
            breach_summary="The recorded SLA deadline passed without a completion event.",
            explanation=["The supplied case history contains a confirmed breach."],
            recommended_authority_id=target,
        )


class Agent3ContractTests(unittest.TestCase):
    def test_only_confirmed_breach_event_can_invoke_provider(self):
        class NeverCall:
            def propose(self, *, event):
                raise AssertionError("provider must not be called")

        bad = _event([AuthorityCandidate(authority_id="a", display_name="Reviewer", level="1", eligibility_basis="test")])
        with self.assertRaises(EscalationAgentError):
            MonitoringEscalationAgent(NeverCall()).handle(bad.model_copy(update={"breach_confirmed": False}))

    def test_empty_authority_list_returns_review_without_provider_call(self):
        class NeverCall:
            def propose(self, *, event):
                raise AssertionError("provider must not be called")

        result = MonitoringEscalationAgent(NeverCall()).handle(_event())
        self.assertEqual(result.outcome, EscalationOutcome.NEEDS_REVIEW)
        self.assertIsNone(result.recommended_authority_id)

    def test_gemini_provider_uses_configured_model_and_structured_schema(self):
        authority = AuthorityCandidate(authority_id="authority-1", display_name="Senior Officer", level="1", eligibility_basis="approved reference")
        output = {
            "outcome": "completed",
            "breach_summary": "The deadline passed without recorded completion.",
            "explanation": ["The stored SLA deadline preceded the breach event."],
            "recommended_authority_id": "authority-1",
            "unresolved_dependencies": [], "missing_context": [], "review_flags": [],
        }
        models = _FakeGeminiModels(json.dumps(output))
        provider = GeminiEscalationProvider(
            api_key="test-key-unused", model="gemini-3.1-flash-lite", timeout_seconds=4,
            client=SimpleNamespace(models=models),
        )
        result = provider.propose(event=_event([authority]))
        self.assertEqual(result.outcome, EscalationOutcome.COMPLETED)
        self.assertEqual(models.kwargs["model"], "gemini-3.1-flash-lite")
        self.assertEqual(models.kwargs["config"]["response_mime_type"], "application/json")
        self.assertEqual(models.kwargs["config"]["temperature"], 0)
        schema = models.kwargs["config"]["response_json_schema"]
        self.assertNotIn("schema_version", schema["properties"])
        self.assertEqual(schema["properties"]["outcome"]["enum"], [item.value for item in EscalationOutcome])
        self.assertNotIn("test-key-unused", json.dumps(models.kwargs))

    def test_invalid_json_and_missing_response_are_rejected(self):
        for text in ("not-json", ""):
            provider = GeminiEscalationProvider(
                api_key="test-key-unused", model="gemini-3.1-flash-lite", timeout_seconds=4,
                client=SimpleNamespace(models=_FakeGeminiModels(text)),
            )
            with self.assertRaises(EscalationAgentError):
                provider.propose(event=_event())

    def test_model_cannot_select_an_authority_outside_the_allowlist(self):
        allowed = AuthorityCandidate(authority_id="approved", display_name="Officer", level="1", eligibility_basis="approved")

        class BadProvider:
            def propose(self, *, event):
                return EscalationProposal(
                    outcome=EscalationOutcome.COMPLETED,
                    breach_summary="A concise summary.",
                    recommended_authority_id="invented",
                )

        result = MonitoringEscalationAgent(BadProvider()).handle(_event([allowed]))
        self.assertEqual(result.outcome, EscalationOutcome.NEEDS_REVIEW)
        self.assertIsNone(result.recommended_authority_id)
        self.assertIn("unrecognized_escalation_target", result.review_flags)


class VerificationCalendarTests(unittest.TestCase):
    def test_deadline_is_seven_calendar_dates_at_same_local_time(self):
        started = datetime(2026, 1, 1, 9, 15, tzinfo=ZoneInfo("Asia/Kolkata"))
        deadline, used, fallback = calculate_verification_deadline(started, "Asia/Kolkata")
        local = deadline.astimezone(ZoneInfo("Asia/Kolkata"))
        self.assertEqual((local.year, local.month, local.day, local.hour, local.minute), (2026, 1, 8, 9, 15))
        self.assertEqual(used, "Asia/Kolkata")
        self.assertFalse(fallback)

    def test_nonexistent_dst_local_time_moves_forward_to_first_valid_minute(self):
        started = datetime(2024, 3, 3, 2, 30, tzinfo=ZoneInfo("America/New_York"))
        deadline, _, _ = calculate_verification_deadline(started, "America/New_York")
        local = deadline.astimezone(ZoneInfo("America/New_York"))
        self.assertEqual((local.day, local.hour, local.minute), (10, 3, 0))

    def test_ambiguous_dst_local_time_chooses_earlier_occurrence(self):
        started = datetime(2024, 10, 27, 1, 30, tzinfo=ZoneInfo("America/New_York"))
        deadline, _, _ = calculate_verification_deadline(started, "America/New_York")
        local = deadline.astimezone(ZoneInfo("America/New_York"))
        self.assertEqual((local.day, local.hour, local.minute, local.fold), (3, 1, 30, 0))
        self.assertEqual(local.utcoffset(), timedelta(hours=-4))

    def test_missing_timezone_uses_explicit_utc_fallback(self):
        started = datetime(2026, 1, 1, 9, 15, tzinfo=timezone.utc)
        deadline, used, fallback = calculate_verification_deadline(started, None)
        self.assertEqual(deadline, datetime(2026, 1, 8, 9, 15, tzinfo=timezone.utc))
        self.assertEqual(used, "UTC")
        self.assertTrue(fallback)


@unittest.skipUnless(
    os.environ.get("SAMADHAN_RUN_POSTGRES_INTEGRATION") == "1",
    "set SAMADHAN_RUN_POSTGRES_INTEGRATION=1 to use the configured PostgreSQL database",
)
class Agent3PostgreSQLIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = get_settings()
        self.settings.supabase_url = "https://samadhan-test.supabase.co"
        self.settings.supabase_jwt_algorithm = "RS256"
        self.staff_private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        if make_url(self.settings.database_url).get_backend_name() != "postgresql":
            self.fail("Agent 3 integration tests require the configured PostgreSQL database")
        from sqlalchemy import create_engine
        self.engine = create_engine(self.settings.database_url, pool_pre_ping=True)
        self.connection = self.engine.connect()
        self.outer_transaction = self.connection.begin()
        self.sessions = sessionmaker(
            bind=self.connection,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )
        self.media_keys: list[str] = []

        def override_session():
            with self.sessions() as session:
                yield session

        app.dependency_overrides[get_session] = override_session
        app.dependency_overrides[get_settings] = lambda: self.settings
        class _SigningKey:
            def __init__(self, key): self.key = key
        class _Jwks:
            def get_signing_key_from_jwt(_self, _token): return _SigningKey(self.staff_private_key.public_key())
        self.jwks_patch = patch("backend.app.staff_identity._client_for", return_value=_Jwks())
        self.jwks_patch.start()
        self.client = TestClient(app)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        self.jwks_patch.stop()
        self.client.close()
        self.outer_transaction.rollback()
        self.connection.close()
        self.engine.dispose()
        from backend.app.storage import PrivateLocalMediaStore
        store = PrivateLocalMediaStore(self.settings.complaint_media_storage_dir)
        for key in self.media_keys:
            try:
                store.delete(key)
            except OSError:
                pass

    def _token(self, subject: str, role: str, permissions: list[str] | None = None) -> str:
        if role == "citizen":
            return jwt.encode({"sub": subject, "role": role, "iss": self.settings.jwt_issuer,
                "aud": self.settings.jwt_audience, "exp": int(time.time()) + 3600},
                self.settings.jwt_secret.get_secret_value(), algorithm="HS256")
        from backend.app.staff_identity import ROLE_CAPABILITIES
        mapped_role = {"reviewer":"independent_reviewer", "administrator":"department_administrator", "supervisor":"department_administrator"}.get(role, role)
        issuer = f"{self.settings.supabase_url}/auth/v1"
        with self.sessions() as session:
            principal = session.scalar(select(StaffPrincipal).where(StaffPrincipal.identity_issuer == issuer, StaffPrincipal.identity_subject == subject))
            if principal is None:
                principal = StaffPrincipal(identity_issuer=issuer, identity_subject=subject, directory_subject=subject,
                    display_name="Synthetic test staff", role=mapped_role, active=True)
                session.add(principal); session.flush()
                session.add(StaffResourceScope(staff_principal_id=principal.id, scope_type="jurisdiction", jurisdiction_id="test-jurisdiction"))
            for capability in set(permissions or []) & ROLE_CAPABILITIES[mapped_role]:
                exists = session.scalar(select(StaffCapabilityGrant.id).where(StaffCapabilityGrant.staff_principal_id == principal.id,
                    StaffCapabilityGrant.capability == capability, StaffCapabilityGrant.revoked_at.is_(None)))
                if not exists:
                    session.add(StaffCapabilityGrant(staff_principal_id=principal.id, capability=capability,
                        granted_by_subject="integration-test", reason="Synthetic integration fixture"))
            session.commit()
        return jwt.encode({"sub": subject, "role": "forged-token-role", "permissions": ["*"],
            "iss": issuer, "aud": "authenticated", "exp": int(time.time()) + 3600},
            self.staff_private_key, algorithm="RS256", headers={"kid":"integration-key"})

    def _add_complaint_case(
        self,
        session,
        *,
        status: str = "in_progress",
        work_status: str = "in_progress",
        verification_status: str = "not_started",
        deadline: datetime | None = None,
        started_at: datetime | None = None,
        timezone_name: str | None = None,
        parent: Complaint | None = None,
    ) -> tuple[Complaint, MonitoringCase]:
        reference = f"SAM-{uuid4().hex[:12].upper()}"
        complaint = Complaint(
            public_reference=reference,
            owner_subject=f"citizen:{uuid4()}",
            description="Synthetic Agent 3 integration case.",
            status=status,
            jurisdiction_id="test-jurisdiction",
            parent_complaint_id=parent.id if parent else None,
            child_issue_key=f"child-{uuid4().hex[:8]}" if parent else None,
        )
        session.add(complaint)
        session.flush()
        now = datetime.now(timezone.utc)
        case = MonitoringCase(
            complaint_id=complaint.id,
            complaint_reference=reference,
            jurisdiction_id="test-jurisdiction",
            jurisdiction_timezone=timezone_name,
            department_id="test-department",
            assigned_officer_subject=f"officer:{uuid4()}",
            sla_policy_id="test-policy",
            sla_policy_version="v1",
            sla_deadline_at=deadline or now + timedelta(days=1),
            sla_status="active",
            work_status=work_status,
            verification_status=verification_status,
            verification_started_at=started_at,
            verification_deadline_at=(started_at + timedelta(days=7) if started_at else None),
            resolution_evidence_ref=(
                "private/test-proof.jpg"
                if work_status in {"resolution_submitted", "pending_citizen_verification", "disputed"}
                else None
            ),
        )
        session.add(case)
        session.flush()
        return complaint, case

    def _provision_reference_staff(self, session, subject: str, role: str, capability: str, jurisdiction_id: str) -> None:
        principal = StaffPrincipal(
            identity_issuer=f"{self.settings.supabase_url}/auth/v1",
            identity_subject=subject, directory_subject=subject,
            display_name="Synthetic provisioned authority", role=role, active=True,
        )
        session.add(principal); session.flush()
        session.add_all([
            StaffCapabilityGrant(staff_principal_id=principal.id, capability=capability,
                granted_by_subject="test-admin", reason="Synthetic integration fixture"),
            StaffResourceScope(staff_principal_id=principal.id, scope_type="jurisdiction",
                jurisdiction_id=jurisdiction_id),
        ])

    def _worker(self, provider=None, worker_id: str | None = None) -> MonitoringWorker:
        stub = provider or _StubEscalationProvider()
        return MonitoringWorker(
            session_factory=self.sessions,
            agent_factory=lambda: MonitoringEscalationAgent(stub),
            settings=self.settings,
            worker_id=worker_id or f"agent3-test-{uuid4().hex[:8]}",
        )

    def test_sla_breach_is_idempotent_persisted_and_recommendation_is_revalidated(self):
        now = datetime.now(timezone.utc)
        provider = _StubEscalationProvider()
        with self.sessions() as session:
            complaint, case = self._add_complaint_case(session, deadline=now - timedelta(seconds=1))
            authority = MonitoringAuthority(
                subject=f"senior:{uuid4()}", display_name="Approved senior", authority_type="senior_authority",
                jurisdiction_id=case.jurisdiction_id, department_id=case.department_id,
                escalation_level=1, eligibility_basis="synthetic approved fixture", active=True,
            )
            session.add(authority)
            self._provision_reference_staff(session, authority.subject, "senior_authority", "monitoring:escalation:read", case.jurisdiction_id)
            session.commit()
            case_id = case.id
        worker = self._worker(provider)
        self.assertEqual(worker.scan_due_sla_cases(now=now), 1)
        self.assertEqual(worker.scan_due_sla_cases(now=now + timedelta(seconds=1)), 0)
        with self.sessions() as session:
            case = session.get(MonitoringCase, case_id)
            event_count = session.scalar(select(func.count()).select_from(MonitoringEvent).where(
                MonitoringEvent.monitoring_case_id == case_id,
                MonitoringEvent.event_type == "SLA_BREACHED",
            ))
            job_count = session.scalar(select(func.count()).select_from(MonitoringJob).where(
                MonitoringJob.monitoring_case_id == case_id,
            ))
            self.assertEqual(case.sla_status, "breached")
            self.assertEqual((event_count, job_count), (1, 1))
        self.assertTrue(worker.process_one_agent_job())
        with self.sessions() as session:
            case = session.get(MonitoringCase, case_id)
            job = session.scalar(select(MonitoringJob).where(MonitoringJob.monitoring_case_id == case_id))
            self.assertEqual(job.status, "succeeded")
            self.assertEqual(case.senior_authority_subject, authority.subject)
            types = set(session.scalars(select(MonitoringNotification.notification_type).where(
                MonitoringNotification.monitoring_case_id == case_id,
            )))
            self.assertIn("sla_breach_detected", types)
            self.assertIn("sla_breach_escalation", types)
        escalation_queue = self.client.get("/api/v1/staff/monitoring/escalation-jobs", headers={
            "Authorization": f"Bearer {self._token(authority.subject, 'senior_authority', ['monitoring:escalation:read'])}"
        })
        self.assertEqual(escalation_queue.status_code, 200, escalation_queue.text)
        self.assertEqual(escalation_queue.json()["items"][0]["complaint_reference"], case.complaint_reference)

    def test_provider_failure_retries_and_worker_restart_recovers_expired_lease(self):
        now = datetime.now(timezone.utc)
        provider = _StubEscalationProvider(fail_first=True)
        with self.sessions() as session:
            _, case = self._add_complaint_case(session, deadline=now - timedelta(seconds=1))
            authority = MonitoringAuthority(
                subject=f"senior:{uuid4()}", display_name="Approved senior", authority_type="senior_authority",
                jurisdiction_id=case.jurisdiction_id, department_id=case.department_id,
                escalation_level=1, eligibility_basis="synthetic approved fixture", active=True,
            )
            session.add(authority)
            self._provision_reference_staff(session, authority.subject, "senior_authority", "monitoring:escalation:read", case.jurisdiction_id)
            session.commit()
            case_id = case.id
        first_worker = self._worker(provider, "worker-before-restart")
        first_worker.scan_due_sla_cases(now=now)
        self.assertTrue(first_worker.process_one_agent_job())
        with self.sessions() as session:
            job = session.scalar(select(MonitoringJob).where(MonitoringJob.monitoring_case_id == case_id))
            self.assertEqual(job.status, "pending")
            self.assertEqual(job.attempt_count, 1)
            job.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            session.commit()
        self.assertTrue(self._worker(provider, "worker-after-restart").process_one_agent_job())
        self.assertEqual(provider.calls, 2)
        with self.sessions() as session:
            job = session.scalar(select(MonitoringJob).where(MonitoringJob.monitoring_case_id == case_id))
            self.assertEqual(job.status, "succeeded")

    def test_worker_restart_reclaims_expired_lease(self):
        now = datetime.now(timezone.utc)
        with self.sessions() as session:
            _, case = self._add_complaint_case(session, deadline=now - timedelta(seconds=1))
            session.add(MonitoringAuthority(
                subject=f"senior:{uuid4()}", display_name="Approved senior", authority_type="senior_authority",
                jurisdiction_id=case.jurisdiction_id, department_id=case.department_id,
                escalation_level=1, eligibility_basis="synthetic approved fixture", active=True,
            ))
            case_id = case.id
            session.commit()
        worker_before_restart = self._worker(worker_id="worker-before-restart")
        worker_before_restart.scan_due_sla_cases(now=now)
        job_id = worker_before_restart.claim_one_job()
        self.assertIsNotNone(job_id)
        with self.sessions() as session:
            job = session.get(MonitoringJob, job_id)
            self.assertEqual(job.status, "running")
            self.assertEqual(job.attempt_count, 1)
            job.lease_expires_at = now - timedelta(seconds=1)
            session.commit()
        self.assertTrue(self._worker(worker_id="worker-after-restart").process_one_agent_job())
        with self.sessions() as session:
            job = session.get(MonitoringJob, job_id)
            self.assertEqual(job.status, "succeeded")
            self.assertEqual(job.attempt_count, 2)

    def test_parent_children_have_independent_breach_events(self):
        now = datetime.now(timezone.utc)
        with self.sessions() as session:
            parent = Complaint(
                public_reference=f"SAM-{uuid4().hex[:12].upper()}", owner_subject=f"citizen:{uuid4()}",
                description="Synthetic composite parent.", status="in_progress", jurisdiction_id="test-jurisdiction",
            )
            session.add(parent)
            session.flush()
            _, first = self._add_complaint_case(session, deadline=now - timedelta(minutes=2), parent=parent)
            _, second = self._add_complaint_case(session, deadline=now - timedelta(minutes=1), parent=parent)
            parent_id, first_id, second_id = parent.id, first.id, second.id
            session.commit()
        worker = self._worker()
        self.assertEqual(worker.scan_due_sla_cases(now=now), 2)
        self.assertTrue(worker.process_one_agent_job())
        self.assertTrue(worker.process_one_agent_job())
        with self.sessions() as session:
            cases = [session.get(MonitoringCase, case_id) for case_id in (first_id, second_id)]
            parent = session.get(Complaint, parent_id)
            self.assertEqual({case.sla_status for case in cases}, {"breached"})
            self.assertEqual({case.work_status for case in cases}, {"in_progress"})
            self.assertEqual(parent.status, "in_progress")
            events = session.scalar(select(func.count()).select_from(MonitoringEvent).where(
                MonitoringEvent.monitoring_case_id.in_((first_id, second_id)),
                MonitoringEvent.event_type == "SLA_BREACHED",
            ))
            self.assertEqual(events, 2)

    def test_reminder_and_overdue_route_are_idempotent_and_silence_never_closes(self):
        now = datetime.now(timezone.utc)
        started = now - timedelta(hours=49)
        with self.sessions() as session:
            complaint, case = self._add_complaint_case(
                session, status="resolved_pending_verification", work_status="pending_citizen_verification",
                verification_status="pending_citizen", deadline=now + timedelta(days=1), started_at=started,
                timezone_name="UTC",
            )
            reviewer = MonitoringAuthority(
                subject=f"reviewer:{uuid4()}", display_name="Independent reviewer", authority_type="independent_reviewer",
                jurisdiction_id=case.jurisdiction_id, department_id=None,
                escalation_level=1, eligibility_basis="synthetic approved fixture", active=True,
            )
            session.add(reviewer)
            self._provision_reference_staff(session, reviewer.subject, "independent_reviewer", "complaint_verification:review", case.jurisdiction_id)
            session.commit()
            case_id, complaint_id, reviewer_subject = case.id, complaint.id, reviewer.subject
            complaint_reference, owner_subject = complaint.public_reference, complaint.owner_subject
        worker = self._worker()
        self.assertEqual(worker.send_due_verification_reminders(now=now), 1)
        self.assertEqual(worker.send_due_verification_reminders(now=now + timedelta(minutes=1)), 0)
        with self.sessions() as session:
            case = session.get(MonitoringCase, case_id)
            case.verification_deadline_at = now - timedelta(seconds=1)
            session.commit()
        self.assertEqual(worker.route_due_verifications(now=now), 1)
        self.assertEqual(worker.route_due_verifications(now=now + timedelta(minutes=1)), 0)
        late_response = self.client.post(
            f"/api/v1/complaints/{complaint_reference}/verification-decision",
            headers={"Authorization": f"Bearer {self._token(owner_subject, 'citizen')}"},
            json={"decision": "confirm"},
        )
        self.assertEqual(late_response.status_code, 200, late_response.text)
        self.assertEqual(late_response.json()["action"], "recorded_for_independent_reviewer")
        review_context = self.client.get(
            f"/api/v1/staff/verification-reviews/{complaint_reference}",
            headers={"Authorization": f"Bearer {self._token(reviewer_subject, 'reviewer', ['complaint_verification:review'])}"},
        )
        self.assertEqual(review_context.status_code, 200, review_context.text)
        self.assertEqual(review_context.json()["late_citizen_responses"][0]["decision"], "confirm")
        with self.sessions() as session:
            case = session.get(MonitoringCase, case_id)
            complaint = session.get(Complaint, complaint_id)
            self.assertEqual(case.verification_status, "review_required")
            self.assertEqual(case.independent_reviewer_subject, reviewer_subject)
            self.assertEqual(complaint.status, "resolved_pending_verification")
            reminder_count = session.scalar(select(func.count()).select_from(MonitoringNotification).where(
                MonitoringNotification.monitoring_case_id == case_id,
                MonitoringNotification.notification_type == "citizen_verification_reminder",
            ))
            self.assertEqual(reminder_count, 1)

    def test_reviewer_unavailable_case_does_not_busy_loop_or_duplicate_events(self):
        now = datetime.now(timezone.utc)
        with self.sessions() as session:
            _, case = self._add_complaint_case(
                session, status="resolved_pending_verification", work_status="pending_citizen_verification",
                verification_status="pending_citizen", deadline=now - timedelta(seconds=1),
                started_at=now - timedelta(days=8),
            )
            case_id = case.id
            session.commit()
        worker = self._worker()
        self.assertEqual(worker.route_due_verifications(now=now), 1)
        self.assertEqual(worker.route_due_verifications(now=now + timedelta(minutes=1)), 0)
        with self.sessions() as session:
            events = session.scalar(select(func.count()).select_from(MonitoringEvent).where(
                MonitoringEvent.monitoring_case_id == case_id,
                MonitoringEvent.event_type == "VERIFICATION_OVERDUE_REVIEWER_UNAVAILABLE",
            ))
            self.assertEqual(events, 1)

    def test_late_citizen_response_before_reviewer_assignment_uses_normal_rules(self):
        now = datetime.now(timezone.utc)
        with self.sessions() as session:
            complaint, case = self._add_complaint_case(
                session, status="resolved_pending_verification", work_status="pending_citizen_verification",
                verification_status="pending_citizen", deadline=now - timedelta(seconds=1),
                started_at=now - timedelta(days=8),
            )
            reference, owner, case_id, complaint_id = complaint.public_reference, complaint.owner_subject, case.id, complaint.id
            session.commit()
        response = self.client.post(
            f"/api/v1/complaints/{reference}/verification-decision",
            headers={"Authorization": f"Bearer {self._token(owner, 'citizen')}"},
            json={"decision": "confirm"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["action"], "closed")
        with self.sessions() as session:
            case = session.get(MonitoringCase, case_id)
            complaint = session.get(Complaint, complaint_id)
            self.assertEqual(case.verification_status, "approved")
            self.assertEqual(complaint.status, "closed")
            late_events = session.scalar(select(func.count()).select_from(MonitoringEvent).where(
                MonitoringEvent.monitoring_case_id == case_id,
                MonitoringEvent.event_type == "CITIZEN_LATE_VERIFICATION_RESPONSE",
            ))
            self.assertEqual(late_events, 0)

    def test_resolution_proof_confirmation_dispute_and_independent_reviewer_scope(self):
        from backend.app.storage import PrivateLocalMediaStore
        store = PrivateLocalMediaStore(self.settings.complaint_media_storage_dir)
        with self.sessions() as session:
            citizen_case, _ = self._add_complaint_case(session)
            dispute_case, dispute_monitoring = self._add_complaint_case(session)
            reviewer_subject = f"reviewer:{uuid4()}"
            # An officer must never review their own resolution, even if a bad
            # directory row accidentally marks that same subject as a reviewer.
            session.add(MonitoringAuthority(
                subject=dispute_monitoring.assigned_officer_subject, display_name="Bad self reviewer",
                authority_type="independent_reviewer", jurisdiction_id=dispute_monitoring.jurisdiction_id,
                department_id=None, escalation_level=1, eligibility_basis="synthetic invalid fixture", active=True,
            ))
            session.add(MonitoringAuthority(
                subject=reviewer_subject, display_name="Independent reviewer", authority_type="independent_reviewer",
                jurisdiction_id=dispute_monitoring.jurisdiction_id, department_id=None,
                escalation_level=2, eligibility_basis="synthetic approved fixture", active=True,
            ))
            self._provision_reference_staff(session, reviewer_subject, "independent_reviewer", "complaint_verification:review", dispute_monitoring.jurisdiction_id)
            citizen_ref, citizen_owner = citizen_case.public_reference, citizen_case.owner_subject
            dispute_ref, dispute_owner = dispute_case.public_reference, dispute_case.owner_subject
            citizen_officer = citizen_monitoring = session.scalar(select(MonitoringCase).where(MonitoringCase.complaint_id == citizen_case.id))
            dispute_officer = dispute_monitoring.assigned_officer_subject
            session.commit()

        def png_bytes() -> bytes:
            buf = BytesIO()
            Image.new("RGB", (48, 48), (20, 90, 160)).save(buf, format="PNG")
            return buf.getvalue()

        def submit_proof(reference: str, officer_subject: str, *, as_subject: str | None = None):
            token = self._token(as_subject or officer_subject, "officer", ["complaint:resolve"])
            return self.client.post(
                f"/api/v1/staff/complaints/{reference}/resolution-proof",
                headers={"Authorization": f"Bearer {token}"},
                files={"image": ("proof.png", png_bytes(), "image/png")},
            )

        self.assertEqual(submit_proof(citizen_ref, citizen_monitoring.assigned_officer_subject, as_subject="wrong-officer").status_code, 403)
        invalid = self.client.post(
            f"/api/v1/staff/complaints/{citizen_ref}/resolution-proof",
            headers={"Authorization": f"Bearer {self._token(citizen_monitoring.assigned_officer_subject, 'officer', ['complaint:resolve'])}"},
            files={"image": ("bad.txt", b"not-an-image", "text/plain")},
        )
        self.assertEqual(invalid.status_code, 422)

        first_proof = submit_proof(citizen_ref, citizen_monitoring.assigned_officer_subject)
        self.assertEqual(first_proof.status_code, 202, first_proof.text)
        self.assertTrue(first_proof.json()["timezone_fallback_used"])
        citizen_token = self._token(citizen_owner, "citizen")
        confirmed = self.client.post(
            f"/api/v1/complaints/{citizen_ref}/verification-decision",
            headers={"Authorization": f"Bearer {citizen_token}"}, json={"decision": "confirm"},
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        with self.sessions() as session:
            self.assertEqual(session.scalar(select(Complaint).where(Complaint.public_reference == citizen_ref)).status, "closed")
            media = session.scalar(select(Complaint).where(Complaint.public_reference == citizen_ref))
            proof_row = session.scalar(select(MonitoringCase).where(MonitoringCase.complaint_id == media.id))
            if proof_row.resolution_evidence_ref:
                self.media_keys.append(proof_row.resolution_evidence_ref)

        second_proof = submit_proof(dispute_ref, dispute_officer)
        self.assertEqual(second_proof.status_code, 202, second_proof.text)
        disputed = self.client.post(
            f"/api/v1/complaints/{dispute_ref}/verification-decision",
            headers={"Authorization": f"Bearer {self._token(dispute_owner, 'citizen')}"},
            json={"decision": "dispute", "reason": "The reported defect remains visible."},
        )
        self.assertEqual(disputed.status_code, 200, disputed.text)
        with self.sessions() as session:
            case = session.scalar(select(MonitoringCase).where(MonitoringCase.complaint_reference == dispute_ref))
            self.assertEqual(case.verification_status, "disputed")
            self.assertEqual(case.independent_reviewer_subject, reviewer_subject)
            evidence_ref = case.resolution_evidence_ref
            self.media_keys.append(evidence_ref)
        denied = self.client.get(
            f"/api/v1/staff/verification-reviews/{dispute_ref}",
            headers={"Authorization": f"Bearer {self._token('someone-else', 'reviewer', ['complaint_verification:review'])}"},
        )
        self.assertEqual(denied.status_code, 404)
        reviewed = self.client.get(
            f"/api/v1/staff/verification-reviews/{dispute_ref}",
            headers={"Authorization": f"Bearer {self._token(reviewer_subject, 'reviewer', ['complaint_verification:review'])}"},
        )
        self.assertEqual(reviewed.status_code, 200, reviewed.text)
        proof = self.client.get(
            f"/api/v1/staff/verification-reviews/{dispute_ref}/proof",
            headers={"Authorization": f"Bearer {self._token(reviewer_subject, 'reviewer', ['complaint_verification:review'])}"},
        )
        self.assertEqual(proof.status_code, 200)
        returned = self.client.post(
            f"/api/v1/staff/verification-reviews/{dispute_ref}/decision",
            headers={"Authorization": f"Bearer {self._token(reviewer_subject, 'reviewer', ['complaint_verification:review'])}"},
            json={"outcome": "return_for_work", "reason": "Evidence does not show that the issue was fully resolved."},
        )
        self.assertEqual(returned.status_code, 200, returned.text)
        with self.sessions() as session:
            complaint = session.scalar(select(Complaint).where(Complaint.public_reference == dispute_ref))
            case = session.scalar(select(MonitoringCase).where(MonitoringCase.complaint_reference == dispute_ref))
            self.assertEqual(complaint.status, "in_progress")
            self.assertEqual(case.work_status, "in_progress")
            self.assertEqual(case.verification_status, "not_started")

    def test_notification_inbox_is_recipient_scoped_and_requires_staff_capability(self):
        with self.sessions() as session:
            complaint, case = self._add_complaint_case(session)
            session.add_all([
                MonitoringNotification(
                    monitoring_case_id=case.id, recipient_subject=complaint.owner_subject,
                    notification_type="citizen_verification_requested", idempotency_key=f"test:{uuid4()}", payload={},
                ),
                MonitoringNotification(
                    monitoring_case_id=case.id, recipient_subject="other-citizen",
                    notification_type="private", idempotency_key=f"test:{uuid4()}", payload={},
                ),
            ])
            owner = complaint.owner_subject
            session.commit()
        no_auth = self.client.get("/api/v1/notifications")
        self.assertEqual(no_auth.status_code, 401)
        response = self.client.get(
            "/api/v1/notifications",
            headers={"Authorization": f"Bearer {self._token(owner, 'citizen')}"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(all(item["notification_type"] != "private" for item in response.json()["items"]))
        staff_denied = self.client.get(
            "/api/v1/notifications",
            headers={"Authorization": f"Bearer {self._token('staff-no-inbox', 'officer', [])}"},
        )
        self.assertEqual(staff_denied.status_code, 403)


if __name__ == "__main__":
    unittest.main()
