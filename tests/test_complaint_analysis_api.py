import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite+pysqlite:///:memory:")
os.environ.setdefault("JWT_SECRET", "test-signing-secret-that-is-at-least-32-bytes")
os.environ.setdefault("JWT_ISSUER", "https://issuer.invalid")
os.environ.setdefault("JWT_AUDIENCE", "samadhan-test")

from fastapi.testclient import TestClient
import jwt
from PIL import Image
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.agents.complaint_analyst import (
    ANALYSIS_SCHEMA_VERSION,
    AnalysisOutcome,
    ComplaintAnalysis as Proposal,
    IssueCategory,
    RecommendationLevel,
)
from backend.app.config import Settings, get_settings
from backend.app.database import Base, get_session
from backend.app.main import app
from backend.app.models import (
    AnonymousAccessRateLimit,
    AnonymousComplaintCredential,
    BackgroundJob,
    Complaint,
    ComplaintEvent,
)
from backend.app.storage import PrivateLocalMediaStore
from backend.app.workers.complaint_analysis_worker import ComplaintAnalysisWorker
from test_complaint_analysis_workflow import StubAnalyst


class ComplaintAnalysisApiTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.settings = Settings(
            database_url="sqlite+pysqlite:///:memory:",
            jwt_secret="test-signing-secret-that-is-at-least-32-bytes",
            jwt_issuer="https://issuer.invalid",
            jwt_audience="samadhan-test",
            anonymous_access_hmac_key="test-anonymous-access-hmac-key-at-least-32-bytes",
            complaint_media_storage_dir=str(Path(self.temp_dir.name) / "private"),
        )

        def override_session():
            with self.sessions() as session:
                yield session

        app.dependency_overrides[get_session] = override_session
        app.dependency_overrides[get_settings] = lambda: self.settings
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        self.client.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()
        self.temp_dir.cleanup()

    @staticmethod
    def image_upload():
        output = BytesIO()
        Image.new("RGB", (12, 12), color="gray").save(output, format="PNG")
        return output.getvalue()

    def test_multipart_intake_queues_job_and_status_endpoint_returns_saved_result(self):
        response = self.client.post(
            "/api/v1/complaints",
            files={"image": ("issue.png", self.image_upload(), "image/png")},
            data={"location_text": "Ward 4"},
        )
        self.assertEqual(response.status_code, 201, response.text)
        submitted = response.json()
        self.assertIsNone(submitted["description"])
        self.assertEqual(submitted["analysis_status"], "pending")
        self.assertTrue(submitted["access_secret"])

        with self.sessions() as session:
            job = session.scalar(select(BackgroundJob))
            self.assertIsNotNone(job)
            job_id = job.id
            complaint_id = job.complaint_id

        result = Proposal(
            schema_version=ANALYSIS_SCHEMA_VERSION,
            outcome=AnalysisOutcome.COMPLETED,
            generated_description="A civic issue is visible.",
            visible_evidence=["A damaged surface is visible."],
            facts=["A surface is damaged."],
            inferences=["It may be a pothole."],
            category=IssueCategory.ROADS_POTHOLES.value,
            severity_recommendation=RecommendationLevel.MEDIUM,
            priority_recommendation=RecommendationLevel.MEDIUM,
            uncertainty=[],
            missing_information=[],
            contradictory_information=[],
            possible_multi_department=False,
            human_review_recommended=False,
            human_review_reasons=[],
        )
        worker = ComplaintAnalysisWorker(
            session_factory=self.sessions,
            media_store=PrivateLocalMediaStore(self.settings.complaint_media_storage_dir),
            analyst_factory=lambda: StubAnalyst(result=result),
            settings=self.settings,
            worker_id="api-test-worker",
        )
        self.assertTrue(worker.process_one())
        with self.sessions() as session:
            persisted_job = session.get(BackgroundJob, job_id)
            self.assertEqual(persisted_job.complaint_id, complaint_id)
            self.assertEqual(persisted_job.status, "succeeded")

        analysis_response = self.client.get(
            f"/api/v1/complaints/{submitted['public_reference']}/analysis",
            headers={"X-Complaint-Access-Token": submitted["access_secret"]},
        )
        self.assertEqual(analysis_response.status_code, 200, analysis_response.text)
        body = analysis_response.json()
        self.assertEqual(body["status"], "succeeded")
        self.assertIsNotNone(body["run_id"])
        self.assertEqual(body["result"]["category"], IssueCategory.ROADS_POTHOLES.value)
        hidden_response = self.client.get(
            f"/api/v1/complaints/{submitted['public_reference']}/analysis",
            headers={"X-Complaint-Access-Token": "wrong-secret"},
        )
        self.assertEqual(hidden_response.status_code, 404)

    def test_analysis_endpoint_requires_secret_or_valid_citizen_jwt(self):
        response = self.client.get("/api/v1/complaints/SAM-UNKNOWN/analysis")
        self.assertEqual(response.status_code, 404)

    def submit_anonymous_complaint(self):
        response = self.client.post(
            "/api/v1/complaints",
            files={"image": ("issue.png", self.image_upload(), "image/png")},
            data={"description": "A damaged public footpath."},
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_anonymous_secret_is_persisted_only_as_a_keyed_verifier(self):
        submitted = self.submit_anonymous_complaint()
        with self.sessions() as session:
            credential = session.scalar(select(AnonymousComplaintCredential))
            complaint = session.scalar(select(Complaint))
            event = session.scalar(select(ComplaintEvent))
            self.assertIsNotNone(credential)
            self.assertEqual(len(credential.token_verifier), 64)
            self.assertNotEqual(credential.token_verifier, submitted["access_secret"])
            persisted_values = [str(value) for value in session.execute(
                select(AnonymousComplaintCredential.__table__)
            ).one()]
            self.assertNotIn(submitted["access_secret"], persisted_values)
            self.assertNotIn(submitted["access_secret"], complaint.owner_subject)
            self.assertNotIn(submitted["access_secret"], event.actor_subject)
            self.assertIsNotNone(credential.expires_at)

    def test_anonymous_secret_reads_only_its_own_complaint(self):
        first = self.submit_anonymous_complaint()
        second = self.submit_anonymous_complaint()
        good = self.client.get(
            f"/api/v1/complaints/{first['public_reference']}",
            headers={"X-Complaint-Access-Token": first["access_secret"]},
        )
        wrong = self.client.get(
            f"/api/v1/complaints/{first['public_reference']}",
            headers={"X-Complaint-Access-Token": "incorrect-secret"},
        )
        cross_complaint = self.client.get(
            f"/api/v1/complaints/{second['public_reference']}",
            headers={"X-Complaint-Access-Token": first["access_secret"]},
        )
        reference_only = self.client.get(f"/api/v1/complaints/{first['public_reference']}")
        self.assertEqual(good.status_code, 200)
        self.assertEqual(good.headers["cache-control"], "private, no-store")
        self.assertNotIn("access_secret", good.json())
        self.assertEqual(
            self.client.get(
                f"/api/v1/complaints/{first['public_reference']}/events",
                headers={"X-Complaint-Access-Token": first["access_secret"]},
            ).status_code,
            200,
        )
        self.assertEqual(wrong.status_code, 404)
        self.assertEqual(cross_complaint.status_code, 404)
        self.assertEqual(reference_only.status_code, 404)

    def test_revoked_and_expired_secrets_are_not_accepted(self):
        revoked = self.submit_anonymous_complaint()
        revoke_response = self.client.post(
            f"/api/v1/complaints/{revoked['public_reference']}/access/revoke",
            headers={"X-Complaint-Access-Token": revoked["access_secret"]},
        )
        revoked_read = self.client.get(
            f"/api/v1/complaints/{revoked['public_reference']}",
            headers={"X-Complaint-Access-Token": revoked["access_secret"]},
        )
        expired = self.submit_anonymous_complaint()
        with self.sessions() as session:
            credential = session.scalar(
                select(AnonymousComplaintCredential).where(
                    AnonymousComplaintCredential.complaint_id
                    == session.scalar(select(Complaint.id).where(Complaint.public_reference == expired["public_reference"]))
                )
            )
            credential.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            session.commit()
        expired_read = self.client.get(
            f"/api/v1/complaints/{expired['public_reference']}",
            headers={"X-Complaint-Access-Token": expired["access_secret"]},
        )
        self.assertEqual(revoke_response.status_code, 204)
        self.assertEqual(revoked_read.status_code, 404)
        self.assertEqual(expired_read.status_code, 404)
        with self.sessions() as session:
            revoke_event = session.scalar(
                select(ComplaintEvent).where(
                    ComplaintEvent.event_type == "anonymous_complaint_access_revoked"
                )
            )
            self.assertIsNotNone(revoke_event)
            self.assertNotIn(revoked["access_secret"], revoke_event.actor_subject)

    def test_anonymous_tracking_is_rate_limited_and_attempt_key_is_not_raw_ip(self):
        self.settings.anonymous_access_rate_limit = 2
        submitted = self.submit_anonymous_complaint()
        url = f"/api/v1/complaints/{submitted['public_reference']}"
        self.assertEqual(self.client.get(url, headers={"X-Complaint-Access-Token": "bad-1"}).status_code, 404)
        self.assertEqual(self.client.get(url, headers={"X-Complaint-Access-Token": "bad-2"}).status_code, 404)
        limited = self.client.get(url, headers={"X-Complaint-Access-Token": submitted["access_secret"]})
        self.assertEqual(limited.status_code, 429)
        with self.sessions() as session:
            bucket = session.scalar(select(AnonymousAccessRateLimit))
            self.assertIsNotNone(bucket)
            self.assertNotIn("testclient", bucket.bucket_key)

    def test_anonymous_submission_rate_limit_is_enforced(self):
        self.settings.anonymous_submission_rate_limit = 1
        first = self.client.post(
            "/api/v1/complaints",
            files={"image": ("issue.png", self.image_upload(), "image/png")},
        )
        second = self.client.post(
            "/api/v1/complaints",
            files={"image": ("issue.png", self.image_upload(), "image/png")},
        )
        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(second.status_code, 429)
        with self.sessions() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(Complaint)), 1)

    def token(self, *, subject: str, role: str, permissions: list[str] | None = None) -> str:
        now = datetime.now(timezone.utc)
        claims = {
            "sub": subject,
            "role": role,
            "iss": self.settings.jwt_issuer,
            "aud": self.settings.jwt_audience,
            "iat": now,
            "exp": now + timedelta(minutes=5),
        }
        if permissions is not None:
            claims["permissions"] = permissions
        return jwt.encode(claims, self.settings.jwt_secret.get_secret_value(), algorithm="HS256")

    def test_legacy_citizen_hs256_tokens_are_not_staff_identity_tokens(self):
        self.settings.supabase_url = "https://auth-test.supabase.co"
        for role in ("officer", "administrator", "citizen"):
            token = self.token(subject=f"{role}-1", role=role, permissions=["complaint_analysis:review"])
            response = self.client.get(
                "/api/v1/staff/complaint-analysis/reviews",
                headers={"Authorization": f"Bearer {token}"},
            )
            self.assertEqual(response.status_code, 401, response.text)

    def test_registered_citizen_jwt_validation_remains_available_for_list_route(self):
        token = self.token(subject="registered-citizen", role="citizen")
        response = self.client.get(
            "/api/v1/complaints",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(response.status_code, 200, response.text)

    def test_invalid_image_is_rejected_and_not_persisted(self):
        response = self.client.post(
            "/api/v1/complaints",
            files={"image": ("issue.png", b"not an image", "image/png")},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "invalid_image")
        with self.sessions() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(BackgroundJob)), 0)
        stored_files = list((Path(self.temp_dir.name) / "private").glob("*"))
        self.assertEqual(stored_files, [])


if __name__ == "__main__":
    unittest.main()
