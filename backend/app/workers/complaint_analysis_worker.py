"""Lease and process persisted Complaint Analyst jobs."""

from __future__ import annotations

import argparse
import hashlib
import logging
import random
import socket
import time
from datetime import datetime, timedelta, timezone
from typing import Callable
from uuid import UUID, uuid4

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from backend.app.agents.complaint_analyst import (
    ANALYSIS_SCHEMA_VERSION,
    AnalystInput,
    AnalystInputError,
    AnalystProviderError,
    AnalystUnavailable,
    ComplaintAnalyst,
    build_complaint_analyst,
)
from backend.app.config import Settings, get_settings
from backend.app.database import SessionLocal
from backend.app.models import (
    AgentRun,
    BackgroundJob,
    Complaint,
    ComplaintAnalysis,
    ComplaintMedia,
    RoutingProposal,
    RoutingDepartmentReference,
    JurisdictionReference,
    ComplaintEvent,
)
from backend.app.agents.resolution_routing import (
    RoutingInputError, RoutingProviderError, adapt_analysis, build_routing_proposal,
    create_recommender, retrieve_draft_context,
)
from backend.app.storage import PrivateLocalMediaStore


logger = logging.getLogger(__name__)
LEASE_SECONDS = 180
MAX_RETRY_DELAY_SECONDS = 300


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ComplaintAnalysisWorker:
    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        media_store: PrivateLocalMediaStore,
        analyst_factory: Callable[[], ComplaintAnalyst],
        settings: Settings,
        worker_id: str | None = None,
    ):
        self._session_factory = session_factory
        self._media_store = media_store
        self._analyst_factory = analyst_factory
        self._settings = settings
        self._worker_id = worker_id or f"{socket.gethostname()[:80]}:{uuid4().hex[:12]}"

    def claim_one(self) -> UUID | None:
        now = utc_now()
        with self._session_factory() as session:
            # A crash on the final permitted attempt must become terminal after lease expiry.
            exhausted_ids = list(
                session.scalars(
                    select(BackgroundJob.id).where(
                        BackgroundJob.work_type.in_(("complaint_analysis", "resolution_routing")),
                        BackgroundJob.status == "running",
                        BackgroundJob.lease_expires_at <= now,
                        BackgroundJob.attempt_count >= BackgroundJob.max_attempts,
                    )
                ).all()
            )
            if exhausted_ids:
                session.execute(
                    update(AgentRun)
                    .where(AgentRun.job_id.in_(exhausted_ids), AgentRun.status == "running")
                    .values(
                        status="abandoned",
                        error_code="worker_attempts_exhausted",
                        completed_at=now,
                    )
                )
                session.execute(
                    update(BackgroundJob)
                    .where(
                        BackgroundJob.id.in_(exhausted_ids)
                    )
                    .values(
                        status="failed",
                        error_code="worker_attempts_exhausted",
                        lease_owner=None,
                        lease_expires_at=None,
                        completed_at=now,
                    )
                )
            job = session.scalar(
                select(BackgroundJob)
                .where(
                    BackgroundJob.work_type.in_(("complaint_analysis", "resolution_routing")),
                    BackgroundJob.attempt_count < BackgroundJob.max_attempts,
                    or_(
                        (BackgroundJob.status == "pending") & (BackgroundJob.available_at <= now),
                        (BackgroundJob.status == "running")
                        & (BackgroundJob.lease_expires_at <= now),
                    ),
                )
                .order_by(BackgroundJob.available_at, BackgroundJob.created_at)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if job is None:
                session.commit()
                return None
            if job.status == "running":
                session.execute(
                    update(AgentRun)
                    .where(AgentRun.job_id == job.id, AgentRun.status == "running")
                    .values(status="abandoned", error_code="lease_expired", completed_at=now)
                )
            job.status = "running"
            job.attempt_count += 1
            job.lease_owner = self._worker_id
            job.lease_expires_at = now + timedelta(seconds=LEASE_SECONDS)
            job.started_at = job.started_at or now
            session.commit()
            return job.id

    def process_one(self) -> bool:
        job_id = self.claim_one()
        if job_id is None:
            return False

        with self._session_factory() as session:
            claimed = session.get(BackgroundJob, job_id)
            is_routing_job = claimed is not None and claimed.work_type == "resolution_routing"
        if is_routing_job:
            return self._process_routing(job_id)

        with self._session_factory() as session:
            job = session.get(BackgroundJob, job_id)
            if job is None or job.lease_owner != self._worker_id:
                return True
            complaint = session.get(Complaint, job.complaint_id)
            media = session.get(ComplaintMedia, job.media_id)
            if complaint is None or media is None or media.complaint_id != job.complaint_id:
                job.status = "failed"
                job.error_code = "analysis_context_unavailable"
                job.completed_at = utc_now()
                job.lease_owner = None
                job.lease_expires_at = None
                session.commit()
                return True

            run = AgentRun(
                complaint_id=complaint.id,
                job_id=job.id,
                attempt_number=job.attempt_count,
                agent_name="complaint_analyst",
                provider="google_gemini",
                model=self._settings.complaint_analyst_model,
                schema_version=ANALYSIS_SCHEMA_VERSION,
                status="running",
            )
            session.add(run)
            session.commit()
            run_id = run.id
            object_key = media.object_key
            expected_size = media.size_bytes
            expected_sha256 = media.sha256
            description = complaint.description
            location_text = complaint.location_text

        try:
            image_bytes = self._media_store.read_image(object_key)
            if len(image_bytes) != expected_size or hashlib.sha256(image_bytes).hexdigest() != expected_sha256:
                raise AnalystInputError("Stored image integrity check failed.")
            analyst = self._analyst_factory()
            result = analyst.analyze(
                AnalystInput(image=image_bytes, description=description, location_text=location_text)
            )
        except AnalystUnavailable:
            self._finish_failure(job_id, run_id, "provider_not_configured", retryable=False)
            return True
        except AnalystInputError:
            self._finish_failure(job_id, run_id, "stored_media_invalid", retryable=False)
            return True
        except AnalystProviderError as exc:
            self._finish_failure(job_id, run_id, exc.code, retryable=exc.retryable)
            return True
        except OSError:
            self._finish_failure(job_id, run_id, "media_read_failed", retryable=True)
            return True

        now = utc_now()
        with self._session_factory() as session:
            job = session.get(BackgroundJob, job_id)
            run = session.get(AgentRun, run_id)
            if job is None or run is None or job.lease_owner != self._worker_id:
                return True
            run.status = "completed"
            run.completed_at = now
            analysis_record = ComplaintAnalysis(
                    complaint_id=job.complaint_id,
                    media_id=job.media_id,
                    agent_run_id=run.id,
                    schema_version=result.schema_version,
                    provider="google_gemini",
                    model=self._settings.complaint_analyst_model,
                    result=result.model_dump(mode="json"),
                )
            session.add(analysis_record)
            session.flush()
            session.add(BackgroundJob(
                complaint_id=job.complaint_id,
                media_id=job.media_id,
                work_type="resolution_routing",
                payload={"analysis_id": str(analysis_record.id)},
                idempotency_key=f"resolution_routing:{analysis_record.id}",
                status="pending",
                max_attempts=2,
            ))
            job.status = "succeeded"
            job.lease_owner = None
            job.lease_expires_at = None
            job.completed_at = now
            job.error_code = None
            session.commit()
        return True

    def _process_routing(self, job_id: UUID) -> bool:
        with self._session_factory() as session:
            job = session.get(BackgroundJob, job_id)
            if job is None or job.lease_owner != self._worker_id:
                return True
            try:
                analysis_id = UUID(job.payload["analysis_id"])
            except (KeyError, ValueError, TypeError):
                self._finish_failure(job_id, UUID(int=0), "routing_analysis_reference_invalid", retryable=False)
                return True
            analysis = session.get(ComplaintAnalysis, analysis_id)
            complaint = session.get(Complaint, job.complaint_id)
            if analysis is None or complaint is None or analysis.complaint_id != complaint.id:
                self._finish_failure(job_id, UUID(int=0), "routing_analysis_unavailable", retryable=False)
                return True
            if session.scalar(select(RoutingProposal.id).where(RoutingProposal.analysis_id == analysis.id)):
                job.status = "succeeded"
                job.completed_at = utc_now()
                job.lease_owner = None
                job.lease_expires_at = None
                session.commit()
                return True
            run = AgentRun(
                complaint_id=complaint.id, job_id=job.id,
                attempt_number=job.attempt_count, agent_name="resolution_routing",
                provider="google_gemini", model=self._settings.resolution_routing_model,
                schema_version="1.0", status="running",
            )
            session.add(run)
            session.flush()
            run_id, analysis_id = run.id, analysis.id
            agent_result = analysis.result
            complaint_id, public_reference = complaint.id, complaint.public_reference
            description, location_text = complaint.description, complaint.location_text
            jurisdiction_id = complaint.jurisdiction_id
            eligible_department_labels = list(session.scalars(
                select(RoutingDepartmentReference.display_name)
                .join(JurisdictionReference, JurisdictionReference.jurisdiction_id == RoutingDepartmentReference.jurisdiction_id)
                .where(
                    RoutingDepartmentReference.jurisdiction_id == jurisdiction_id,
                    RoutingDepartmentReference.approved.is_(True),
                    RoutingDepartmentReference.active.is_(True),
                    JurisdictionReference.active.is_(True),
                ).order_by(RoutingDepartmentReference.display_name)
            )) if jurisdiction_id else []
            session.commit()

        failure_code = None
        try:
            routed_input = adapt_analysis(
                analysis_id=analysis_id, complaint_id=complaint_id,
                public_reference=public_reference, original_complaint=description,
                location_text=location_text, result=agent_result,
            )
        except RoutingInputError:
            routed_input = None
            failure_code = "agent1_result_not_routable"
        draft, context = None, []
        if routed_input is not None:
            if not jurisdiction_id:
                failure_code = "jurisdiction_unresolved"
            elif not eligible_department_labels:
                failure_code = "routing_department_references_unavailable"
            else:
                try:
                    query = " ".join([issue.category or "" for issue in routed_input.issues] + [issue.description for issue in routed_input.issues])
                    context = retrieve_draft_context(query, self._settings.resolution_routing_policy_dir)
                    draft = create_recommender(self._settings).recommend(routed_input, context, eligible_department_labels)
                except RoutingProviderError as exc:
                    if exc.retryable:
                        self._finish_failure(job_id, run_id, exc.code, retryable=True)
                        return True
                    failure_code = exc.code
                except OSError:
                    failure_code = "routing_policy_retrieval_failed"
                except Exception as exc:
                    logger.warning("Agent 2 proposal deferred error_type=%s", type(exc).__name__)
                    failure_code = "routing_processing_failed"

        if routed_input is None:
            proposal = {
                "schema_version": "1.0", "analysis_id": str(analysis_id),
                "complaint_id": str(complaint_id), "public_reference": public_reference,
                "analysis_outcome": "needs_review", "issues": [],
                "multi_department_recommended": False, "human_review_required": True,
                "human_review_reasons": [failure_code], "missing_information": [],
                "retrieved_context": [], "retrieved_sources_are_authoritative": False,
                "failure_code": failure_code,
            }
        else:
            try:
                proposal = build_routing_proposal(
                    analysis_id=analysis_id, routed_input=routed_input, draft=draft,
                    retrieved_context=context, failure_code=failure_code,
                    eligible_department_labels=eligible_department_labels,
                )
            except RoutingInputError:
                proposal = build_routing_proposal(
                    analysis_id=analysis_id, routed_input=routed_input, draft=None,
                    retrieved_context=context, failure_code="routing_response_invalid",
                )
        with self._session_factory() as session:
            job, run = session.get(BackgroundJob, job_id), session.get(AgentRun, run_id)
            if job is None or run is None or job.lease_owner != self._worker_id:
                return True
            session.add(RoutingProposal(
                complaint_id=complaint_id, analysis_id=analysis_id,
                agent_run_id=run.id, result=proposal,
            ))
            self._create_composite_children(session, job, proposal)
            session.add(ComplaintEvent(
                complaint_id=complaint_id,
                event_type="agent2_routing_proposal_recorded",
                actor_subject="system:resolution_routing",
                reason="Provisional routing proposal stored; assignment awaits approved references and staff authorization.",
                visibility="internal",
            ))
            run.status, run.completed_at = "completed", utc_now()
            job.status, job.completed_at = "succeeded", utc_now()
            job.lease_owner = job.lease_expires_at = None
            job.error_code = None
            session.commit()
        return True

    @staticmethod
    def _create_composite_children(session: Session, job: BackgroundJob, proposal: dict) -> None:
        issues = proposal.get("issues") or []
        if len(issues) < 2:
            return
        parent = session.get(Complaint, job.complaint_id)
        if parent is None:
            return
        for item in issues:
            issue_id = item.get("issue_id")
            if not issue_id:
                continue
            child = session.scalar(select(Complaint).where(
                Complaint.parent_complaint_id == parent.id,
                Complaint.child_issue_key == issue_id,
            ).with_for_update())
            if child is not None:
                continue
            child = Complaint(
                public_reference=f"{parent.public_reference}-{issue_id.replace('-', '')[:8].upper()}",
                owner_subject=parent.owner_subject, description=parent.description,
                location_text=parent.location_text, status=parent.status,
                parent_complaint_id=parent.id, child_issue_key=issue_id,
                jurisdiction_id=parent.jurisdiction_id,
                ward_id=parent.ward_id,
            )
            session.add(child)
            session.flush()
            session.add(ComplaintEvent(
                complaint_id=child.id, event_type="composite_child_created",
                actor_subject="system:resolution_routing", resulting_state=child.status,
                reason=f"Child ticket for detected issue {issue_id}; original citizen report remains on parent.",
                visibility="internal",
            ))

    def _finish_failure(
        self, job_id: UUID, run_id: UUID, error_code: str, *, retryable: bool
    ) -> None:
        now = utc_now()
        with self._session_factory() as session:
            job = session.get(BackgroundJob, job_id)
            run = session.get(AgentRun, run_id)
            if job is None or job.lease_owner != self._worker_id:
                return
            if run is not None:
                run.status = "failed"
                run.error_code = error_code
                run.completed_at = now
            can_retry = retryable and job.attempt_count < job.max_attempts
            if can_retry:
                base_delay = min(2**job.attempt_count, MAX_RETRY_DELAY_SECONDS)
                delay = random.uniform(base_delay * 0.8, base_delay * 1.2)
                job.status = "pending"
                job.available_at = now + timedelta(seconds=delay)
            else:
                job.status = "failed"
                job.completed_at = now
            job.error_code = error_code
            job.lease_owner = None
            job.lease_expires_at = None
            session.commit()
        logger.warning("Complaint analysis job finished with %s", error_code)

    def run_forever(self, *, poll_seconds: float) -> None:
        while True:
            try:
                worked = self.process_one()
            except Exception as exc:
                logger.error(
                    "Complaint analysis worker iteration failed error_type=%s",
                    type(exc).__name__,
                )
                worked = False
            if not worked:
                time.sleep(poll_seconds)


def create_worker(settings: Settings | None = None) -> ComplaintAnalysisWorker:
    configured = settings or get_settings()
    return ComplaintAnalysisWorker(
        session_factory=SessionLocal,
        media_store=PrivateLocalMediaStore(configured.complaint_media_storage_dir),
        analyst_factory=lambda: build_complaint_analyst(configured),
        settings=configured,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the durable Complaint Analyst worker")
    parser.add_argument("--once", action="store_true", help="process at most one available job")
    args = parser.parse_args()
    settings = get_settings()
    worker = create_worker(settings)
    if args.once:
        worker.process_one()
    else:
        worker.run_forever(poll_seconds=settings.complaint_analysis_worker_poll_seconds)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
