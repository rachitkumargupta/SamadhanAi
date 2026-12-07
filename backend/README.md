# Backend (complaint intake, analysis, routing proposals and monitoring)

The backend supports anonymous image-first intake, deterministic configured location-to-ward resolution, durable Agent 1 analysis and Agent 2 routing proposals, composite child tickets, staff review and assignment against active approved references, and Agent 3 monitoring/verification. Staff identity integration validates Supabase asymmetric JWTs and applies Samadhan-owned capabilities and scopes. Migrations create no jurisdiction or municipal reference rows; an optional, idempotent seed command loads clearly labelled synthetic evaluator data. Synthetic references are not official municipal records or policies. A live Supabase project/user, official reference-data approval, external notification delivery, production storage/scanning, and municipal policy approval remain deployment tasks.

## Provisional choices

- Python 3.13 (workspace runtime observed)
- FastAPI for HTTP
- PostgreSQL through SQLAlchemy 2.x and psycopg
- Alembic for schema migrations
- Anonymous citizen access uses a separate high-entropy complaint secret; staff sign-in uses Supabase Auth asymmetric JWTs and Samadhan-owned grants/scopes (see [ADR-003](../docs/decisions/ADR-003-staff-identity.md)).

The API validates staff JWTs through the configured Supabase JWKS endpoint and does not issue staff tokens or store provider passwords. Samadhan loads staff authorization from PostgreSQL on each request. Anonymous submissions return a 256-bit URL-safe access secret once; PostgreSQL stores only its keyed HMAC-SHA256 verifier and key ID. The secret expires after the configurable 365-day provisional default and can be revoked by its holder. Tracking and submission are throttled using PostgreSQL-backed, HMAC-keyed client buckets; default limits are 60 tracking requests/minute and 10 submissions/minute per client address. These are engineering defaults, not approved municipal policy. Keep `ANONYMOUS_ACCESS_HMAC_KEY` server-side and rotate it only with an explicit credential migration plan. The Complaint Analyst worker is a durable database-backed Python process; PostgreSQL is required for safe multi-worker job claiming. The local filesystem store is a development adapter and is not an approved production object-storage solution.

## Configuration

Copy the root `.env.example` to `.env`. Set the local PostgreSQL URL, citizen JWT configuration, server-only `ANONYMOUS_ACCESS_HMAC_KEY`, and Supabase project URL/audience/algorithm. Set `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` from `frontend/.env.example`; the browser key is the provider's public/publishable key, never a service-role secret. `.env` is ignored by Git. See [ADR-003](../docs/decisions/ADR-003-staff-identity.md).

## Local setup status

The requirements are installed into the ignored `.venv`. PostgreSQL 17.12 is configured at `localhost:5432` with the `samadhan` database; Alembic is at `0009_staff_authz` with no detected schema drift. The local database contains a synthetic evaluator dataset loaded by `backend.scripts.seed_demo_reference_data`; migrations themselves do not seed fictional records. A Supabase Auth user and its system-administrator principal have been configured, but a real browser sign-in and provider-issued token accepted by the local API have not yet been verified. Live Gemini image inference is also not yet verified. Backend tests, including opt-in PostgreSQL integration tests, use provider stubs and make no model calls.

## Run locally

1. Create and activate a Python virtual environment.
2. Install the root `requirements.txt`; use `requirements-dev.txt` when running the tests.
3. Start a local PostgreSQL instance and configure `.env`.
4. For a new empty database only, apply migrations with `alembic -c backend/alembic.ini upgrade head`. For the already prepared demo database, inspect `alembic current` and `alembic check`; do not rerun migrations or seed data unnecessarily.
5. Start the API with `uvicorn backend.app.main:app --reload` from the workspace root.
6. For a new evaluator database only, load fictional references with `python -m backend.scripts.seed_demo_reference_data` (use `--dry-run` to inspect planned actions). The current local demo database is already seeded.
7. In a separate process, start the shared Agent 1 and Agent 2 worker with `python -m backend.app.workers.complaint_analysis_worker`.
8. In another process, start Agent 3 monitoring with `python -m backend.app.workers.monitoring_worker`.

Citizen complaint submission and per-complaint tracking do not require login. The one-time secret is returned only by successful submission and must be saved by the citizen. Protected staff routes require a valid Supabase-issued asymmetric JWT and an active Samadhan staff principal with current grants/scopes; there is no development token endpoint.

## Current API

- `POST /api/v1/complaints` — submit an image-first complaint anonymously; response includes a one-time `access_secret`.
- `GET /api/v1/complaints/{public_reference}/analysis` — retrieve the analysis status/result with `X-Complaint-Access-Token`.
- `GET /api/v1/complaints` — list the caller's complaints (`limit` and `offset`, bounded).
- `GET /api/v1/complaints/{public_reference}` — retrieve the complaint with `X-Complaint-Access-Token`.
- `GET /api/v1/complaints/{public_reference}/events` — retrieve citizen-visible history with `X-Complaint-Access-Token`.
- `POST /api/v1/complaints/{public_reference}/access/revoke` — revoke that complaint's access secret.

The complaint-list endpoint remains JWT-protected for any future registered citizen integration. Anonymous citizens track each complaint using its reference and one-time secret; the public reference alone never grants access. The frontend's “My Grievance History” view asks for those two values and does not save the secret to browser storage.
- `GET /health/live` — process liveness only.

See the root [DEMO_RUNBOOK.md](../DEMO_RUNBOOK.md) for the evaluator sequence, including real staff identity prerequisites and the synthetic location/SLA.

Complaint creation uses multipart form data. `image` is required; `description` (up to 5,000 characters) and `location_text` (up to 500 characters) are optional. The image is decoded, limited to 10 MiB and 20 megapixels, EXIF-oriented, normalized to JPEG, and stored outside the web root under an opaque key. Only the normalized copy is currently retained. The storage/evidence policy, malware scanning, retention and production object store still require approval before real-citizen use.

When `location_text` contains an active configured alias that maps to exactly one ward, intake records its jurisdiction and ward. Unknown or ambiguous locations remain unassigned; the AI does not infer jurisdiction. The anonymous submission response includes the resolved `jurisdiction_id` and `ward_id` when available.

Complaint, media reference, initial audit event, and Agent 1 job are committed in one database transaction before the provider is called. The worker records an `agent_runs` row for each attempt and stores successful proposals in `complaint_analysis`. When that result commits, one idempotent Agent 2 job is queued in the same transaction. Agent 2 strictly adapts persisted `detected_issues`, retrieves local draft policy text using TF-IDF, and requests department-label proposals from Gemini using the shared `GEMINI_API_KEY`. `RESOLUTION_ROUTING_MODEL` defaults to `gemini-3.1-flash-lite`; there is no paid-provider fallback. Google's current [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing) lists free-tier input/output pricing for this model and a paid tier; actual limits depend on the API project's tier. Keep the key on a project without billing enabled if the demo must never incur inference charges. Quota exhaustion creates a review-only proposal; only transient failures receive one bounded retry. Tests mock the provider and make no live model calls.

Agent 2 persists proposals separately from assignments. It receives the approved department labels for the complaint's resolved jurisdiction; output labels must match that allowlist exactly or the result is sent to review. Stable issue keys are derived from the Agent 1 analysis ID and issue position because Agent 1 schema v1.2 does not define native issue IDs. Evidence, facts, inferences, uncertainty and priority context are preserved. All recommendations require human review and carry no jurisdiction, municipal IDs, officer, SLA, or deadline. A multi-issue result creates one child complaint per issue, keyed uniquely by parent and issue key; children retain the original citizen narrative and jurisdiction/ward and are independently assignable/monitored. When child assignment, resolution submission, confirmation/dispute, or reviewer decision changes a child status, the application derives the parent status from the persisted child states and writes an internal audit event.

`GET /api/v1/staff/routing-proposals` lists scoped proposals and can be filtered with `public_reference`; `GET /api/v1/staff/routing-proposals/{proposal_id}` reads one. A Department Administrator's Samadhan `complaint:routing:assign` grant and resource scope are required. Each issue must first have a persisted human approval through `POST /api/v1/staff/routing-proposals/{proposal_id}/decision`. Assignment through `/assign` then requires active approved department, provisioned officer identity with a live `complaint:resolve` grant, matching officer scope/eligibility, jurisdiction, and SLA. A department choice differing from Agent 2's suggestion requires a reason. The application checks officer capacity, calculates the deadline from the selected synthetic or approved policy duration, writes the audit event, and calls Agent 3's `register_monitoring_case` in the same transaction. The model never changes complaint status or authorizes assignment.

Each complaint event stores the request correlation ID when one is available. The API validates or generates this ID and returns it in the `X-Correlation-ID` response header, allowing support staff to relate an audit event to request logs. Existing events remain valid with a null correlation ID.

Application-raised errors, request validation failures, and framework-generated HTTP errors use the shared safe error envelope with a correlation ID. Unknown paths and unsupported methods therefore have the same response shape as other HTTP errors.

The candidate lifecycle state machine in `backend/app/domain/lifecycle.py` remains separate and is not the active complaint workflow. HTTP routes and the PostgreSQL monitoring worker implement Agent 3 verification, overdue-review, and child-status synchronization. The React staff workspace connects to the API for analysis review, routing/assignment, officer resolution proof, independent review, and notifications. Live provider setup, approved municipal reference data, external notification delivery, production storage/scanning, and policy approval remain deployment dependencies. See [target lifecycle](../docs/architecture/complaint-lifecycle.md), [roadmap](../docs/planning/roadmap.md), and [ADR-003](../docs/decisions/ADR-003-staff-identity.md).

## Complaint Analyst workflow

`POST /api/v1/complaints` returns the complaint reference and `analysis_status: pending`. Use `GET /api/v1/complaints/{public_reference}/analysis` to poll the job; a successful result includes the versioned proposal and run ID. A terminal failure returns a generic manual-review message without exposing provider details.

The callable core in `backend/app/agents/complaint_analyst.py` returns a typed proposal with visible evidence, facts/inferences, category and severity/priority recommendations, uncertainty, missing/contradictory information, multi-department possibility, and human-review recommendation. Taxonomy and deterministic priority scoring are configurable in the versioned provisional policy. Its criteria and thresholds are engineering defaults, not approved municipal policy; recommendations must not trigger workflow actions.

Configure `GEMINI_API_KEY`, `COMPLAINT_ANALYST_MODEL` and `RESOLUTION_ROUTING_MODEL` (both default to `gemini-3.1-flash-lite`), the corresponding timeouts, optional Analyst policy settings, media storage, and worker polling. Agent 3 reuses the same Gemini credential and defaults to `MONITORING_ESCALATION_MODEL=gemini-3.1-flash-lite`; no paid provider fallback is configured. Gemini free-tier availability depends on the Google AI project, model quota, and billing configuration and is not guaranteed. Missing credentials or provider failures leave durable work available for retry or staff review. See the [MVP analysis framework](../docs/architecture/complaint-analysis-mvp-policy.md), [Analyst contract](../docs/architecture/complaint-analyst-integration.md), and [Agent 3 workflow](../docs/architecture/agent3-monitoring-implementation.md).

For a local integrated run, configure PostgreSQL and the environment names in the root `.env.example`, install `requirements.txt`, run `alembic -c backend/alembic.ini upgrade head`, and load the optional dataset with `python -m backend.scripts.seed_demo_reference_data`. Configure Supabase and the frontend as described in [ADR-003](../docs/decisions/ADR-003-staff-identity.md); the browser uses `frontend/.env.local` copied from `frontend/.env.example`. Before any staff principal exists, run `python -m backend.scripts.bootstrap_staff_admin` once after creating the initial Auth user. Start the API with `python -m uvicorn backend.app.main:app --reload`, the Agent 1/Agent 2 worker with `python -m backend.app.workers.complaint_analysis_worker`, and Agent 3 with `python -m backend.app.workers.monitoring_worker` in separate terminals. FastAPI does not start either worker. Submit `POST /api/v1/complaints` with multipart `image` (required), optional `description`, and optional `location_text`; save the one-time `access_secret` privately. Poll `GET /api/v1/complaints/{public_reference}/analysis` with `X-Complaint-Access-Token`. Department Administrators review Agent 1 items and routing proposals in the staff portal; Agent 2 assignment requires an explicit saved approval, scoped references and a mapped officer. Gemini inference requires internet and an available configured Gemini project quota. The synthetic seed data is for evaluation only and is not a representation of official municipal records.

The backend environment names include `DATABASE_URL`, citizen `JWT_SECRET`/`JWT_ISSUER`/`JWT_AUDIENCE`, staff `SUPABASE_URL`/`SUPABASE_JWT_AUDIENCE`/`SUPABASE_JWT_ALGORITHM`, `ANONYMOUS_ACCESS_HMAC_KEY`, and the model keys/configuration shown in `.env.example`. No secret values belong in documentation. To revise or deactivate a synthetic reference, edit the labelled JSON row and set `active` to `false` as needed, then rerun the loader. It only updates rows it previously marked synthetic, skips unrelated ID collisions, preserves officer workload, and never deletes rows. Provision staff identities through the authorized workflow; the provider proves identity while Samadhan's database remains the permission authority. Do not create a JWT by hand or use a test-generated token for an evaluator run.

Use the 60-second SLA only when you deliberately select a clearly synthetic `DEMO-...-ESCALATION-60S` policy for a controlled evaluator case. It is not an official SLA. The default worker polling interval is configurable; a short process-level `MONITORING_WORKER_POLL_SECONDS` value can make this synthetic scenario easier to observe. A real Agent 3 escalation request requires a confirmed breach and a live Gemini quota; the model's free-tier availability is not guaranteed.

## Evaluator runbook

For the already prepared local demonstration database, verify the current migration and schema only. Its synthetic reference data is already loaded; do not rerun the seed script unnecessarily:

```powershell
.\.venv\Scripts\python.exe -m alembic -c backend/alembic.ini current
.\.venv\Scripts\python.exe -m alembic -c backend/alembic.ini check
```

For a separate new empty evaluator database only, apply the head migration, inspect the seed script with `--dry-run`, and load the labelled synthetic references once. Do not use those commands to reset or replace the existing demo database.

Start three processes from the same root directory, using the configured `.env`:

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --reload
.\.venv\Scripts\python.exe -m backend.app.workers.complaint_analysis_worker
.\.venv\Scripts\python.exe -m backend.app.workers.monitoring_worker
```

Start the React citizen/staff portal in a fourth PowerShell terminal. If `frontend/.env.local` does not exist, copy the example once and fill it with the Supabase project URL and public anon/publishable key from ADR-003. Do not copy a service-role key into the frontend. Keep the backend `.env` and frontend `.env.local` values private.

```powershell
if (-not (Test-Path frontend/.env.local)) { Copy-Item frontend/.env.example frontend/.env.local }
Set-Location frontend
npm ci
npm run dev
```

Open the Vite URL printed by the command. The citizen complaint form is available without staff sign-in. Staff workflows require a configured Supabase project, provider-created staff users, a bootstrapped system administrator, and Samadhan-side capability/scope provisioning as described in ADR-003. Never treat a successful frontend build or mocked authentication tests as live sign-in verification.

Submit the bundled non-sensitive pothole image with its configured synthetic ward alias. Keep the response secret private; it is returned only once.

```powershell
$reply = curl.exe -sS -F "image=@tests/fixtures/demo_potholes_commons.jpg;type=image/jpeg" -F "description=A pothole is visible on the road surface." -F "location_text=Near Ward 01 Civic Center, Samadhan Demo Municipality" http://127.0.0.1:8000/api/v1/complaints | ConvertFrom-Json
$reference = $reply.public_reference
$accessSecret = $reply.access_secret
Write-Output $reference
```

Poll the actual analysis result without printing the one-time access secret:

```powershell
Invoke-RestMethod -Headers @{ "X-Complaint-Access-Token" = $accessSecret } "http://127.0.0.1:8000/api/v1/complaints/$reference/analysis"
Invoke-RestMethod -Headers @{ "X-Complaint-Access-Token" = $accessSecret } "http://127.0.0.1:8000/api/v1/complaints/$reference"
```

The second response reports the resolved jurisdiction and ward. Protected staff APIs include `GET /api/v1/staff/routing-proposals` (optionally filter with `public_reference`), `POST /api/v1/staff/routing-proposals/{proposal_id}/decision`, and `POST /api/v1/staff/routing-proposals/{proposal_id}/assign`. The workflow requires external Supabase sign-in, active Samadhan grants/scopes, a human approval, active approved references, and a mapped officer account. The React staff workspace provides those review/assignment and officer/reviewer/notification workflows. Officer proof uses `POST /api/v1/staff/complaints/{reference}/resolution-proof`; citizens use `POST /api/v1/complaints/{reference}/verification-decision` with their saved access secret. In-app notifications are available at `GET /api/v1/notifications` for an authenticated recipient. Agent 3 job status is available through `GET /api/v1/staff/monitoring/escalation-jobs/{job_id}` to its assigned, scoped senior authority.

Run tests after installing `requirements-dev.txt` with `python -m pytest -q`. To include the PostgreSQL integration tests, set `SAMADHAN_RUN_POSTGRES_INTEGRATION=1` before running pytest; these tests use an outer rollback transaction and remove uploaded test media. Agent tests stub Gemini and make no live model calls. Use the separate evaluator runbook above for real provider-backed requests.

## Officer resolution-proof flow

- `POST /api/v1/staff/complaints/{public_reference}/resolution-proof` accepts an image from the assigned officer. The Supabase identity must map to the active assigned officer with a current Samadhan `complaint:resolve` grant and matching resource scope.
- The image is normalized and stored privately; the database records its opaque key, size, SHA-256 digest, and a citizen-visible audit event.
- The complaint status becomes `resolved_pending_verification`. It is **not closed**. The monitoring worker starts citizen verification and writes the citizen notification record on its next scan.
- `GET /api/v1/complaints/{public_reference}/verification-proof` returns the image only to the complaint owner.
- `GET /api/v1/staff/verification-reviews/{public_reference}/proof` returns it only to the assigned independent reviewer after the case enters `review_required`.
- `POST /api/v1/complaints/{public_reference}/verification-decision` lets the complaint owner confirm or dispute before the deadline.
- `GET /api/v1/staff/verification-reviews/{public_reference}` and `GET /api/v1/staff/verification-reviews/{public_reference}/proof` provide the assigned independent reviewer the dispute or overdue case context, recorded late citizen responses, and proof.
- `POST /api/v1/staff/verification-reviews/{public_reference}/decision` lets the assigned independent reviewer record a reasoned outcome for a dispute or overdue case.
- `GET /api/v1/notifications?unread_only=true` lists the caller's own notification records; staff require `monitoring_notifications:read`.
- `PATCH /api/v1/notifications/{notification_id}/read` marks only the caller's notification as read.

The routes require an existing `monitoring_cases` row and configured authorization claims. Agent 2 registers the case in the same PostgreSQL transaction that authorizes assignment. A citizen can confirm to close the case or dispute to route it to an assigned Independent Reviewer. If the citizen does not respond within seven calendar days, the monitoring worker assigns an independent reviewer. The reviewer can confirm completion and close the case, or return it to the officer for more work. Late citizen responses after reviewer assignment are recorded for that reviewer and cannot auto-close or cancel the review. A reminder notification is queued after 48 elapsed hours while the case remains pending.
