"""Opt-in integration test for anonymous intake on the configured PostgreSQL database.

Run explicitly with SAMADHAN_RUN_POSTGRES_INTEGRATION=1. The test uses an outer
PostgreSQL transaction and rolls it back; the uploaded test image is also removed.
The Analyst is stubbed so this test never calls Gemini or incurs provider charges.
"""

from __future__ import annotations

import os
import unittest
from io import BytesIO
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from unittest.mock import patch
from cryptography.hazmat.primitives.asymmetric import rsa

import jwt
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from backend.app.agents.complaint_analyst import (
    ANALYSIS_SCHEMA_VERSION,
    AnalystInput,
    AnalysisOutcome,
    ComplaintAnalysis as Proposal,
    DetectedIssue,
    IssueCategory,
    RecommendationLevel,
)
from backend.app.config import get_settings
from backend.app.database import get_session
from backend.app.main import app
from backend.app.models import (
    AgentRun,
    AnonymousComplaintCredential,
    BackgroundJob,
    Complaint,
    ComplaintAnalysis,
    ComplaintMedia,
    JurisdictionReference,
    WardReference,
    LocationJurisdictionMapping,
    MonitoringCase,
    RoutingProposal,
    RoutingDepartmentReference,
    RoutingOfficerEligibility,
    RoutingSLAPolicy,
    StaffPrincipal,
    StaffCapabilityGrant,
    StaffResourceScope,
)
from backend.app.agents.resolution_routing import DepartmentSuggestion, RoutingDraft, RoutingProviderError
from backend.app.storage import PrivateLocalMediaStore
from backend.app.services import sync_parent_complaint_status
from backend.app.workers.complaint_analysis_worker import ComplaintAnalysisWorker


class _IntegrationAnalyst:
    def analyze(self, request: AnalystInput) -> Proposal:
        return Proposal(
            schema_version=ANALYSIS_SCHEMA_VERSION,
            outcome=AnalysisOutcome.COMPLETED,
            generated_description="Synthetic PostgreSQL integration smoke test.",
            visible_evidence=["A test image was received."],
            facts=["The uploaded test image is readable."],
            inferences=[],
            category=IssueCategory.OTHER_UNCERTAIN.value,
            severity_recommendation=RecommendationLevel.LOW,
            priority_recommendation=RecommendationLevel.LOW,
            uncertainty=[],
            missing_information=[],
            contradictory_information=[],
            possible_multi_department=False,
            human_review_recommended=False,
            human_review_reasons=[],
        )


class _CompositeAnalyst:
    def analyze(self, request: AnalystInput) -> Proposal:
        return Proposal(
            schema_version=ANALYSIS_SCHEMA_VERSION,
            outcome=AnalysisOutcome.NEEDS_REVIEW,
            generated_description="Synthetic composite report.",
            visible_evidence=["Two separate civic issues are visible."],
            facts=["Two issues are reported."], inferences=[],
            category="roads_potholes", severity_recommendation=RecommendationLevel.MEDIUM,
            priority_recommendation=RecommendationLevel.MEDIUM,
            uncertainty=[], missing_information=[], contradictory_information=[],
            detected_issues=[
                DetectedIssue(problem_description="Road surface damage", category="roads_potholes",
                              confidence_level="high", visible_evidence=["A pothole is visible."],
                              human_review_recommended=False),
                DetectedIssue(problem_description="Accumulated waste", category="garbage_sanitation",
                              confidence_level="medium", visible_evidence=["Waste is visible."],
                              human_review_recommended=True),
            ],
            possible_multi_department=True, confidence_level="medium",
            human_review_recommended=True, human_review_reasons=["multiple_issues"],
        )


class _StubDepartmentRecommender:
    def recommend(self, routed_input, retrieved_context, eligible_department_labels):
        return RoutingDraft(suggestions=[
            DepartmentSuggestion(issue_id=issue.issue_id, department_label=f"Suggested team {index + 1}",
                                 rationale="Category and visible evidence support this provisional label.", confidence=0.8)
            for index, issue in enumerate(routed_input.issues)
        ])


class _TransientRoutingFailure:
    def recommend(self, routed_input, retrieved_context, eligible_department_labels):
        raise RoutingProviderError("provider_network_error", True)


@unittest.skipUnless(
    os.environ.get("SAMADHAN_RUN_POSTGRES_INTEGRATION") == "1",
    "set SAMADHAN_RUN_POSTGRES_INTEGRATION=1 to use the configured PostgreSQL database",
)
class AnonymousPostgreSQLIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = get_settings()
        self.settings.supabase_url = "https://samadhan-test.supabase.co"
        self.settings.supabase_jwt_algorithm = "RS256"
        self.staff_private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        if make_url(self.settings.database_url).get_backend_name() != "postgresql":
            self.fail("PostgreSQL integration test requires a PostgreSQL DATABASE_URL")

        self.engine = create_engine(self.settings.database_url, pool_pre_ping=True)
        self.connection = self.engine.connect()
        self.outer_transaction = self.connection.begin()
        self.sessions = sessionmaker(
            bind=self.connection,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )
        self.store = PrivateLocalMediaStore(self.settings.complaint_media_storage_dir)
        self.object_key: str | None = None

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
        if self.object_key:
            try:
                self.store.delete(self.object_key)
            except OSError:
                pass

    def _staff_token(self, subject: str, capability: str) -> str:
        issuer = f"{self.settings.supabase_url}/auth/v1"
        with self.sessions() as session:
            principal = session.scalar(select(StaffPrincipal).where(
                StaffPrincipal.identity_issuer == issuer, StaffPrincipal.identity_subject == subject,
            ))
            if principal is None:
                principal = StaffPrincipal(identity_issuer=issuer, identity_subject=subject, directory_subject=subject,
                    display_name="Synthetic integration staff", role="department_administrator", active=True)
                session.add(principal); session.flush()
                session.add(StaffResourceScope(staff_principal_id=principal.id, scope_type="jurisdiction", jurisdiction_id="integration-test-jurisdiction"))
            if not session.scalar(select(StaffCapabilityGrant.id).where(
                StaffCapabilityGrant.staff_principal_id == principal.id, StaffCapabilityGrant.capability == capability,
                StaffCapabilityGrant.revoked_at.is_(None),
            )):
                session.add(StaffCapabilityGrant(staff_principal_id=principal.id, capability=capability,
                    granted_by_subject="integration-test", reason="Synthetic integration fixture"))
            session.commit()
        return jwt.encode({"sub":subject,"iss":issuer,"aud":"authenticated","exp":datetime.now(timezone.utc)+timedelta(minutes=5),
            "role":"forged-token-role","permissions":["*"]}, self.staff_private_key,
            algorithm="RS256", headers={"kid":"integration-key"})

    def test_anonymous_intake_and_existing_worker_persist_through_postgresql(self) -> None:
        image = BytesIO()
        Image.new("RGB", (64, 64), color=(120, 120, 120)).save(image, format="PNG")
        response = self.client.post(
            "/api/v1/complaints",
            files={"image": ("postgres-smoke.png", image.getvalue(), "image/png")},
            data={"description": "Synthetic integration test; not a real citizen complaint."},
        )
        self.assertEqual(response.status_code, 201, response.text)
        submitted = response.json()
        reference = submitted["public_reference"]
        secret = submitted["access_secret"]

        with self.sessions() as session:
            complaint = session.scalar(select(Complaint).where(Complaint.public_reference == reference))
            self.assertIsNotNone(complaint)
            credential = session.scalar(
                select(AnonymousComplaintCredential).where(
                    AnonymousComplaintCredential.complaint_id == complaint.id
                )
            )
            job = session.scalar(select(BackgroundJob).where(BackgroundJob.complaint_id == complaint.id))
            media = session.scalar(select(ComplaintMedia).where(ComplaintMedia.complaint_id == complaint.id))
            if media is not None:
                self.object_key = media.object_key
            self.assertIsNotNone(credential)
            self.assertNotEqual(credential.token_verifier, secret)
            self.assertIsNotNone(job)
            self.assertEqual(job.status, "pending")
            self.assertIsNotNone(media)
            complaint_id = complaint.id

        authorized = self.client.get(
            f"/api/v1/complaints/{reference}",
            headers={"X-Complaint-Access-Token": secret},
        )
        self.assertEqual(authorized.status_code, 200)

        worker = ComplaintAnalysisWorker(
            session_factory=self.sessions,
            media_store=self.store,
            analyst_factory=_IntegrationAnalyst,
            settings=self.settings,
            worker_id=f"postgres-integration-{uuid4().hex[:8]}",
        )
        self.assertTrue(worker.process_one())
        with self.sessions() as session:
            job = session.scalar(select(BackgroundJob).where(BackgroundJob.complaint_id == complaint_id))
            analysis = session.scalar(select(ComplaintAnalysis).where(ComplaintAnalysis.complaint_id == complaint_id))
            self.assertEqual(job.status, "succeeded")
            self.assertIsNotNone(analysis)
            self.assertEqual(analysis.result["outcome"], "completed")
        # The Agent 1 fixture deliberately has no routable detected_issues, so
        # Agent 2 must persist an explicit human-review proposal without calling Gemini.
        self.assertTrue(worker.process_one())
        with self.sessions() as session:
            routing_job = session.scalar(select(BackgroundJob).where(
                BackgroundJob.complaint_id == complaint_id,
                BackgroundJob.work_type == "resolution_routing",
            ))
            routing = session.scalar(select(RoutingProposal).where(RoutingProposal.complaint_id == complaint_id))
            self.assertEqual(routing_job.status, "succeeded")
            self.assertIsNotNone(routing)
            self.assertTrue(routing.result["human_review_required"])
            self.assertEqual(routing.result["failure_code"], "agent1_result_not_routable")

    def test_composite_agent2_result_persists_idempotent_children_and_assignment_stays_gated(self) -> None:
        source = "SYNTHETIC DEMO ONLY: integration fixture"
        with self.sessions() as session:
            session.add(JurisdictionReference(
                jurisdiction_id="integration-test-jurisdiction", display_name="Synthetic Integration Municipality",
                timezone_name="UTC", source_reference=source, synthetic=True, active=True,
            ))
            session.flush()
            session.add(WardReference(
                jurisdiction_id="integration-test-jurisdiction", ward_id="integration-test-ward",
                display_name="Synthetic Integration Ward", source_reference=source, synthetic=True, active=True,
            ))
            session.flush()
            session.add(LocationJurisdictionMapping(
                normalized_alias="integration ward", display_alias="Integration Ward",
                jurisdiction_id="integration-test-jurisdiction", ward_id="integration-test-ward",
                source_reference=source, synthetic=True, active=True,
            ))
            for index, name in enumerate(("Suggested team 1", "Suggested team 2")):
                session.add(RoutingDepartmentReference(
                    jurisdiction_id="integration-test-jurisdiction", department_id=f"integration-test-department-{index}",
                    display_name=name, source_reference=source, synthetic=True, approved=True, active=True,
                ))
            session.commit()
        image = BytesIO()
        Image.new("RGB", (64, 64), color=(90, 110, 130)).save(image, format="PNG")
        response = self.client.post(
            "/api/v1/complaints",
            files={"image": ("composite-test.png", image.getvalue(), "image/png")},
            data={"description": "Synthetic report with road damage and waste.", "location_text": "Integration Ward"},
        )
        self.assertEqual(response.status_code, 201, response.text)
        submitted = response.json()
        with self.sessions() as session:
            complaint = session.scalar(select(Complaint).where(Complaint.public_reference == submitted["public_reference"]))
            self.assertIsNotNone(complaint)
            self.assertEqual(complaint.jurisdiction_id, "integration-test-jurisdiction")
            self.assertEqual(complaint.ward_id, "integration-test-ward")
            complaint_id = complaint.id
            media = session.scalar(select(ComplaintMedia).where(ComplaintMedia.complaint_id == complaint_id))
            self.object_key = media.object_key
        worker = ComplaintAnalysisWorker(
            session_factory=self.sessions, media_store=self.store, analyst_factory=_CompositeAnalyst,
            settings=self.settings, worker_id=f"postgres-composite-{uuid4().hex[:8]}",
        )
        with patch("backend.app.workers.complaint_analysis_worker.create_recommender", side_effect=[_TransientRoutingFailure(), _StubDepartmentRecommender()]):
            self.assertTrue(worker.process_one())
            self.assertTrue(worker.process_one())
            with self.sessions() as session:
                retry_job = session.scalar(select(BackgroundJob).where(
                    BackgroundJob.complaint_id == complaint_id,
                    BackgroundJob.work_type == "resolution_routing",
                ))
                self.assertEqual(retry_job.status, "pending")
                retry_job.available_at = datetime.now(timezone.utc) - timedelta(seconds=1)
                session.commit()
            self.assertTrue(worker.process_one())
            self.assertFalse(worker.process_one())
        with self.sessions() as session:
            proposal = session.scalar(select(RoutingProposal).where(RoutingProposal.complaint_id == complaint_id))
            children = list(session.scalars(select(Complaint).where(Complaint.parent_complaint_id == complaint_id)))
            cases = list(session.scalars(select(MonitoringCase).where(
                MonitoringCase.complaint_id.in_([child.id for child in children])
            )))
            self.assertIsNotNone(proposal)
            routing_job = session.scalar(select(BackgroundJob).where(
                BackgroundJob.complaint_id == complaint_id,
                BackgroundJob.work_type == "resolution_routing",
            ))
            routing_runs = list(session.scalars(select(AgentRun).where(AgentRun.job_id == routing_job.id)))
            self.assertEqual(routing_job.attempt_count, 2)
            self.assertEqual(len(routing_runs), 2)
            self.assertTrue(proposal.result["multi_department_recommended"])
            self.assertTrue(all(issue["is_provisional"] and not issue["assignment_authorized"] for issue in proposal.result["issues"]))
            self.assertEqual(len(children), 2)
            self.assertEqual(len(cases), 0)
            proposal_id = proposal.id
            issue_id = proposal.result["issues"][0]["issue_id"]

        # No token is never sufficient for assignment, even if someone knows a proposal ID.
        denied = self.client.post(
            f"/api/v1/staff/routing-proposals/{proposal_id}/assign",
            json={"issue_id": issue_id, "department_id": "x", "officer_subject": "x", "sla_policy_id": "x"},
        )
        self.assertEqual(denied.status_code, 401)
        token = self._staff_token("routing-reviewer", "complaint:routing:assign")
        wrong_permission_token = self._staff_token("routing-reader", "complaint_analysis:review")
        forbidden = self.client.post(
            f"/api/v1/staff/routing-proposals/{proposal_id}/assign",
            headers={"Authorization": f"Bearer {wrong_permission_token}"},
            json={"issue_id": issue_id, "department_id": "x", "officer_subject": "x", "sla_policy_id": "x"},
        )
        self.assertEqual(forbidden.status_code, 403)
        blocked = self.client.post(
            f"/api/v1/staff/routing-proposals/{proposal_id}/assign",
            headers={"Authorization": f"Bearer {token}"},
            json={"issue_id": issue_id, "department_id": "x", "officer_subject": "x", "sla_policy_id": "x"},
        )
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(blocked.json()["error"]["code"], "routing_reference_unavailable")

        # Verify that assignment still fails when jurisdiction is deliberately unresolved.
        with self.sessions() as session:
            child = session.scalar(select(Complaint).where(
                Complaint.parent_complaint_id == complaint_id,
                Complaint.child_issue_key == issue_id,
            ))
            child.jurisdiction_id = "integration-test-jurisdiction"
            session.commit()
        missing_refs = self.client.post(
            f"/api/v1/staff/routing-proposals/{proposal_id}/assign",
            headers={"Authorization": f"Bearer {token}"},
            json={"issue_id": issue_id, "department_id": "x", "officer_subject": "x", "sla_policy_id": "x"},
        )
        self.assertEqual(missing_refs.status_code, 409)
        self.assertEqual(missing_refs.json()["error"]["code"], "routing_reference_unavailable")

        # Synthetic, transaction-scoped approved rows exercise the positive path;
        # no reference data escapes this rolled-back integration test.
        assignments = []
        with self.sessions() as session:
            children = list(session.scalars(select(Complaint).where(Complaint.parent_complaint_id == complaint_id).order_by(Complaint.child_issue_key)))
            for index, (child, issue) in enumerate(zip(children, proposal.result["issues"])):
                child.jurisdiction_id = "integration-test-jurisdiction"
                department_id = f"integration-test-department-{index}"
                officer_subject = f"integration-test-officer-{index}"
                sla_id = f"integration-test-sla-{index}"
                # The allowlisted department display label must match Agent 2's
                # recommendation; an authorized override requires a reason.
                if not session.scalar(select(RoutingDepartmentReference.id).where(
                    RoutingDepartmentReference.department_id == department_id
                )):
                    session.add(RoutingDepartmentReference(
                        jurisdiction_id=child.jurisdiction_id, department_id=department_id,
                        display_name=f"Suggested team {index + 1}", source_reference=source,
                        synthetic=True, approved=True, active=True,
                    ))
                session.add(RoutingOfficerEligibility(
                    jurisdiction_id=child.jurisdiction_id, department_id=department_id,
                    officer_subject=officer_subject, workload=0, capacity=2,
                    source_reference=source, synthetic=True, approved=True, active=True,
                ))
                officer_principal = StaffPrincipal(
                    identity_issuer=f"{self.settings.supabase_url}/auth/v1",
                    identity_subject=f"idp-officer-{index}-{uuid4()}",
                    directory_subject=officer_subject,
                    display_name=f"Synthetic assigned officer {index}",
                    role="officer", active=True,
                )
                session.add(officer_principal); session.flush()
                session.add(StaffCapabilityGrant(
                    staff_principal_id=officer_principal.id,
                    capability="complaint:resolve",
                    granted_by_subject="integration-test",
                    reason="Synthetic assignment fixture",
                ))
                session.add(StaffResourceScope(
                    staff_principal_id=officer_principal.id,
                    scope_type="department",
                    jurisdiction_id=child.jurisdiction_id,
                    department_id=department_id,
                ))
                session.add(RoutingSLAPolicy(
                    jurisdiction_id=child.jurisdiction_id, department_id=department_id,
                    policy_id=sla_id, version="test-v1", duration_seconds=3600 + index,
                    source_reference=source, synthetic=True, approved=True, active=True,
                ))
                assignments.append((issue["issue_id"], department_id, officer_subject, sla_id))
            session.commit()
        mismatch = self.client.post(
            f"/api/v1/staff/routing-proposals/{proposal_id}/assign",
            headers={"Authorization": f"Bearer {token}"},
            json={"issue_id": assignments[0][0], "department_id": assignments[1][1],
                  "officer_subject": assignments[1][2], "sla_policy_id": assignments[1][3]},
        )
        self.assertEqual(mismatch.status_code, 409)
        self.assertEqual(mismatch.json()["error"]["code"], "routing_recommendation_override_reason_required")
        for issue_key, department_id, officer_subject, sla_id in assignments:
            reviewed = self.client.post(
                f"/api/v1/staff/routing-proposals/{proposal_id}/decision",
                headers={"Authorization": f"Bearer {token}"},
                json={"issue_id": issue_key, "decision": "approve", "reason": "Synthetic evaluator review confirms this proposed assignment for the integration test."},
            )
            self.assertEqual(reviewed.status_code, 201, reviewed.text)
            accepted = self.client.post(
                f"/api/v1/staff/routing-proposals/{proposal_id}/assign",
                headers={"Authorization": f"Bearer {token}"},
                json={"issue_id": issue_key, "department_id": department_id,
                      "officer_subject": officer_subject, "sla_policy_id": sla_id},
            )
            self.assertEqual(accepted.status_code, 200, accepted.text)
            self.assertEqual(accepted.json()["status"], "assigned")
        with self.sessions() as session:
            cases = list(session.scalars(select(MonitoringCase).where(
                MonitoringCase.complaint_id.in_([child.id for child in children])
            )))
            self.assertEqual(len(cases), 2)
            self.assertEqual({case.sla_policy_id for case in cases}, {item[3] for item in assignments})
            self.assertTrue(all(case.sla_deadline_at is not None and case.sla_status == "active" for case in cases))
            parent = session.get(Complaint, complaint_id)
            children = list(session.scalars(select(Complaint).where(Complaint.parent_complaint_id == complaint_id)))
            self.assertEqual(parent.status, "assigned")
            children[0].status = "closed"
            sync_parent_complaint_status(session, children[0])
            self.assertEqual(parent.status, "assigned")
            children[1].status = "closed"
            sync_parent_complaint_status(session, children[1])
            self.assertEqual(parent.status, "closed")
