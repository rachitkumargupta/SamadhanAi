# Samadhan AI — Demo Readiness Audit

**Audit date:** 2026-12-07  
**Scope:** Current local repository and configured PostgreSQL state, assessed for a college project demonstration.  
**Audit type:** Implementation and verification update after the initial audit. This report tracks code/documentation changes from the demo-readiness phase. No secrets are included.

## 1. Executive Summary

The repository contains substantial working implementation for anonymous image-first intake, durable AI analysis and routing jobs, staff authorization, deterministic monitoring, and citizen verification. In this phase, the existing admin dashboard was extended to manage audited resource scopes, protected evidence calls now share consistent 401 handling, the complaint form guides the operator to a resolvable synthetic location, and setup/runbook documentation was added. The backend regression suite passes, PostgreSQL remains at migration head with no detected schema drift, and the frontend production build succeeds.

**The project is partially ready for a controlled demonstration, but the full live workflow is not yet verified.** The API, analysis worker, monitoring worker, and frontend are now running locally and their process/HTTP checks succeeded. No live browser login or complaint workflow was performed. The current database has no monitoring cases, and its only staff principal is the system administrator; the synthetic officer, senior-authority, and reviewer references have no matching authenticated staff principals. No real image has been sent through Agent 1 in this phase, and live Gemini inference remains unverified.

The shortest path to demo readiness is for the project owner to check Google AI billing/quota and create/confirm the separate demo Auth accounts, then provision them through the existing admin UI and run one controlled end-to-end scenario. The project already contains the needed synthetic routing data, including a 60-second SLA policy per department. The actual Google AI tier/quota and browser login remain user-side checks; this phase made no model request and created no accounts.

### What is verified

- `91 passed` in the backend suite, including opt-in PostgreSQL integration tests. Integration tests use an outer transaction that is rolled back; the Analyst is stubbed and no Gemini request is made.
- `npm run build` succeeds. Vite reports a non-blocking JavaScript chunk larger than 500 kB.
- Alembic reports `0009_staff_authz` at head; `alembic check` reports no new upgrade operations.
- The PostgreSQL database contains 26 public tables, two complaints, two media rows, two analysis rows, one routing proposal, three succeeded background jobs, and three completed agent runs.
- The synthetic evaluator reference data is present: one jurisdiction, four wards, twelve location aliases, five departments, ten eligible-officer references, ten SLA policies (five at 60 seconds), ten senior-authority references, and two independent-reviewer references.
- One `system_administrator` principal, one active `staff:manage` grant, and one authorization audit record exist. There are no demo officer/reviewer/senior staff principals.
- FastAPI health returns `alive`; Vite responds HTTP 200; FastAPI docs respond HTTP 200. The two worker commands remain active without startup errors, and the queue is idle.
- The frontend production build passes with the existing non-blocking chunk-size warning. `DEMO_STAFF_SETUP.md` and `DEMO_RUNBOOK.md` now provide the exact provisioning and demonstration sequence.

### Main demonstration risks

1. Live browser sign-in, actual Gemini image inference, and the full human routing/monitoring/verification journey remain unverified.
2. Assignment requires authenticated staff records matching the seeded synthetic directory subjects. Those records are currently absent.
3. There are no monitoring cases, so an escalation cannot yet be shown.
4. The project owner must prepare a separate non-sensitive image of completed repair; the existing pothole image is not suitable as resolution proof.
5. The currently running services are local to this environment. The complaint form now starts with an empty location and shows the exact alias `Ward 01 Civic Center` for the synthetic demo; entering a real geocoder address may not resolve against the synthetic directory.

## 2. Architecture and Implementation

### Actual repository architecture

- **API:** FastAPI application in `backend/app/main.py`; complaint and workflow routes in `backend/app/routes.py`; protected staff administration and work queues in `backend/app/staff_routes.py`.
- **Business logic:** SQLAlchemy-backed services in `backend/app/services.py`, jurisdiction resolution in `backend/app/jurisdiction.py`, anonymous access control in `backend/app/anonymous_access.py`, and SLA/verification transitions in `backend/app/monitoring.py`.
- **Persistence:** PostgreSQL through SQLAlchemy models in `backend/app/models.py`, with Alembic migrations under `backend/migrations/versions/`.
- **Agents:** Agent 1 in `backend/app/agents/complaint_analyst.py`; Agent 2 in `backend/app/agents/resolution_routing.py`; Agent 3 in `backend/app/agents/monitoring_escalation.py`. They use the shared Gemini client in `backend/app/agents/gemini_client.py`.
- **Durable workers:** `backend/app/workers/complaint_analysis_worker.py` runs Agent 1 and then queues/runs Agent 2. `backend/app/workers/monitoring_worker.py` deterministically scans persisted deadlines and jobs, records breaches, and queues escalation/verification work. FastAPI does not start these workers; each must run as a separate process.
- **Identity and authorization:** Supabase Auth issues staff identity tokens. `backend/app/staff_identity.py` verifies the provider JWT and resolves the identity to database-managed principals, grants, and scopes. The UI does not grant authority.
- **Frontend:** React/TypeScript/Vite in `frontend/`; API requests are in `frontend/src/api/client.ts`; `frontend/src/context/AuthContext.tsx` handles staff session state; `frontend/src/pages/StaffPortalPage.tsx` is the active staff workspace.
- **Synthetic data:** `backend/seed_data/demo_municipality.json` and `backend/scripts/seed_demo_reference_data.py` define/load clearly labelled evaluator-only records. The data is fictional and is not official municipal policy.

### Orchestration distinction

The supplied project context and `docs/architecture/ai-agent-architecture.md` describe LangGraph as a target recommendation. The current implementation does **not** use LangGraph: the dependency is absent and there is no `StateGraph` implementation in the backend. The actual handoff is a PostgreSQL-backed job sequence implemented by the workers. Documentation now explicitly records this. Decide whether LangGraph is a grading requirement before investing in it; do not claim it is implemented.

### Documentation status mismatch

The stale `docs/README.md` status was corrected. Root, backend, and architecture documentation now distinguish implemented code, test verification, unverified browser/provider activity, empty-by-default migrations, and the synthetic local evaluator dataset. Official municipal approval remains outstanding; the local synthetic references are not official data.

## 3. Feature-by-Feature Audit

| Feature | Implementation status | Evidence | Verification level | Remaining work |
|---|---|---|---|---|
| Anonymous image-first complaint intake | Implemented and connected | `LodgeGrievancePage.tsx`; `POST /api/v1/complaints` in `backend/app/routes.py`; `PrivateLocalMediaStore` | PostgreSQL integration tests pass; two records/media rows exist. No current browser submission. | Run one browser submission and confirm returned reference/secret is saved by the user. |
| Image validation and storage | Implemented | `normalize_image` in `backend/app/agents/complaint_analyst.py`; upload handling in `create_complaint`; storage in `backend/app/storage.py` | Unit/integration coverage; no current live upload. | Use the non-sensitive fixture `tests/fixtures/demo_potholes_commons.jpg` for the controlled demo. Production scanning/object storage is outside college-demo scope. |
| Agent 1 Gemini image analysis | Implemented; live image path unverified | `ComplaintAnalyst`, `GeminiDeveloperAPIProvider`; persisted job handled by `ComplaintAnalysisWorker` | Contract/unit and integration coverage use stubs. No real image-analysis request was made in this audit. | Verify billing/quota, then perform one controlled request with the demo fixture and inspect persisted analysis. |
| Citizen analysis/tracking UI | Connected in code | `GrievanceStatusPage.tsx`; `GET /api/v1/complaints/{reference}/analysis`, complaint and event routes; one-time access secret | Backend tests; no browser flow. Database has two analyses but tracking UI not exercised. | Verify submission redirects to tracking, analysis polling completes, and secret-based history works after navigation. |
| Agent 2 routing proposal | Implemented as a recommendation stage | `ResolutionRoutingAgent` in `backend/app/agents/resolution_routing.py`; worker handoff; `routing_proposals`; staff routing APIs | Unit/PG tests; database has one proposal. No live Gemini route proposal in this audit. | Verify a fresh proposal and human review in a live run. Recommendations are not assignments. |
| Human-approved assignment and SLA registration | Implemented, currently blocked by demo identities | `/api/v1/staff/routing-proposals/{id}/decision` and `/assign`; routing validation in `backend/app/routes.py`; monitoring registration in `backend/app/monitoring.py` | Tests cover guarded paths; no monitoring cases currently exist. No officer `StaffPrincipal` matches any seeded demo officer subject. | Provision a real Supabase Auth officer identity and matching Samadhan principal/grant/scope, then approve and assign using the synthetic 60-second policy. |
| Composite parent/child complaints | Implemented in backend | Analysis worker creates child records; `parent_complaint_id`; parent status synchronization in `backend/app/services.py` | Automated tests, including PostgreSQL integration; no current browser composite scenario. | Optional for a short demo; show only if time and a suitable multi-issue image are available. |
| Agent 3 SLA detection and escalation | Implemented; no active demonstration case | Deterministic deadline processing in `MonitoringWorker`; event-triggered Agent 3 in `monitoring_escalation.py`; escalation queue in `StaffPortalPage.tsx` | Unit and PostgreSQL integration tests pass with provider stubs. Database has zero monitoring cases/events/jobs. Worker is stopped. | Create a properly assigned case, run monitoring worker, wait beyond the selected 60-second synthetic deadline, and verify persisted breach/event/escalation output. |
| Officer proof and citizen verification | Implemented and connected in code | `/api/v1/staff/complaints/{reference}/resolution-proof`; citizen verification routes in `backend/app/routes.py`; status UI in `GrievanceStatusPage.tsx` | Backend tests; no active monitoring case and no live UI exercise. | After assignment/escalation, submit a demo proof image and exercise confirm or dispute using the complaint access secret. |
| Overdue independent review | Implemented; no live actor/case | Monitoring worker deadline handling and reviewer routes in `backend/app/routes.py`; reviewer queue in `StaffPortalPage.tsx` | Automated tests; no reviewer principal or current case. | Provision mapped reviewer identity; for a short demo, use a dispute path rather than waiting seven calendar days. |
| Staff Supabase authentication | Implemented; browser/provider-issued token unverified | `AuthContext.tsx` calls Supabase `signInWithPassword`; `staff_identity.py` verifies asymmetric JWTs using configured issuer, audience, algorithm, and JWKS | Staff identity tests; config/JWKS previously inspected. No real browser login or live API token acceptance in this audit. | Perform a real login using the existing administrator account and confirm `/api/v1/staff/me` returns the expected profile. |
| Admin/staff management UI | Implemented for principals, grants, and scopes | `StaffPortalPage.tsx`; new `StaffScopeManager.tsx`; `backend/app/staff_routes.py` admin endpoints | Build passes. Existing backend endpoints validate/audit scope addition/removal; no live browser use. One administrator principal exists. | Browser-verify principal listing and scope controls, then provision additional actors through the authenticated workflow. |
| In-app notifications | Implemented; currently no notification records | `/api/v1/notifications`; notifications tab in `StaffPortalPage.tsx`; PostgreSQL notification tables | Code/tests; zero current notifications; no active workflow to generate one. | Generated by proof/monitoring/review actions; verify after the lifecycle run. Email/SMS is not implemented. |
| Location and jurisdiction | Implemented via aliases, not GPS coordinates | `LocationPicker.tsx`; `LodgeGrievancePage.tsx`; `resolve_location` in `backend/app/jurisdiction.py`; twelve seeded aliases | Direct read-only lookup confirms `Ward 01 Civic Center` resolves to the seeded jurisdiction and Ward 01. The form now starts blank and displays the alias hint; browser submission remains unverified. | Use the exact synthetic alias for the demo. The location is mandatory in the UI although backend intake treats it as optional; GPS/geocoded values may not match the synthetic dataset. |
| Demo reference dataset | Present and synthetic | `demo_municipality.json`; `seed_demo_reference_data.py`; local PostgreSQL counts | Read-only DB counts verified. Five 60-second SLA policies are active. | No reseed is needed for the current DB. Continue labelling the data synthetic; do not call it official policy. |

## 4. End-to-End Demo Workflow

| Intended demonstration step | Current status | Evidence and what remains |
|---|---|---|
| 1. Citizen submits an image complaint | **Implemented, not browser-verified** | Form/API exist and PostgreSQL tests pass. API process is currently stopped. Use the demo image fixture. |
| 2. Agent 1 analyzes the image with Gemini | **Unverified live** | Durable worker/provider implementation exists, but this audit made no model call. Worker is stopped; project billing/quota is unknown. |
| 3. Complaint and analysis persist | **Partially verified** | PostgreSQL currently contains two complaints and two analyses; integration tests also verify persistence within rollback transactions. Fresh live result not checked. |
| 4. Citizen receives tracking information | **Implemented, not browser-verified** | Submission returns reference plus one-time access secret; frontend holds them in memory and status/history calls use the secret header. Save the secret during demo. |
| 5. Agent 2 recommends a department | **Implemented, partially verified** | One proposal exists in the database; no current result was produced live in this audit. Routing requires jurisdiction references. |
| 6. Staff approves and assigns | **Implemented, currently blocked for a fresh end-to-end case** | No authenticated demo officer principal matches the seeded eligibility subjects. Use the admin UI to provision an actual provider user and matching synthetic directory subject before assignment. |
| 7. Authorized staff use the dashboard | **Implemented, browser flow unverified** | Admin principal/grant exists; Supabase login and staff API token acceptance have not been demonstrated in the browser. |
| 8. Monitoring detects the SLA breach | **Implemented, currently not runnable** | Monitoring worker is stopped and there are zero monitoring cases. A new assignment must register the case. |
| 9. Escalation is recorded and displayed | **Implemented, unverified live** | Agent 3 is event-triggered after deterministic breach; no case/job exists to display. It also requires available Gemini quota for the generated brief. |
| 10. Officer submits resolution proof | **Implemented, no active officer/case** | Upload endpoint and staff UI exist; needs a mapped officer account and assigned case. |
| 11. Citizen confirms or disputes | **Implemented, no active verification case** | Citizen status UI and access-secret route exist; exercise after proof is accepted into verification. |
| 12. Application completes or independently reviews | **Implemented, no active reviewer/case** | Confirmation/dispute and reviewer logic are present; reviewer identity is not provisioned in the database. |

The database currently has two complaint records with status `submitted`, three succeeded background jobs/three completed agent runs, one routing proposal, and no monitoring cases, monitoring jobs, or notifications. The API and workers are not listening/running at the time of inspection. This is not evidence of a completed live lifecycle.

## 5. Authentication and Dashboard

- **Citizen access:** Anonymous submission and tracking are implemented. The citizen receives a one-time secret at submission; the public reference alone does not authorize complaint access. The UI does not persist the secret in browser storage.
- **Staff identity:** Supabase Auth is the provider. The frontend passes its access token to FastAPI. `verify_staff_identity_token` checks the configured asymmetric JWT signature/key, issuer, audience, expiry, subject, and algorithm; `get_current_staff` maps issuer+subject to an active PostgreSQL `StaffPrincipal` and loads current grants/scopes. Authorization is application-managed, not inferred from a client role claim.
- **Administrator state:** The database confirms one active `system_administrator` principal with an active `staff:manage` grant and an audit record. This confirms bootstrap persistence, not a successful interactive login.
- **Operational identities:** There are zero principals whose identity/directory subject maps to the seeded `demo:` officer, senior-authority, or reviewer subjects. Admin login alone cannot act as those personas without explicit separate authorization records.
- **Dashboard:** `StaffPortalPage.tsx` provides capability-filtered analysis, routing, officer, verification, escalation, notifications, and administration tabs. The admin screen now adds/removes validated scopes through the existing authorized, audit-logged API. Real Supabase login, protected image retrieval under a provider-issued token, and end-user task completion have not been browser-tested.
- **Session handling:** `getReviewImageUrl` and `getStaffEvidence` now use the shared authenticated fetch path in `frontend/src/api/client.ts`. HTTP 401 clears the in-memory token and dispatches the existing session-expired event. HTTP 403 continues to throw a permission error without signing out; network failures remain errors; a missing review image remains a nullable not-found result. Sign-out behavior was not changed.

## 6. Configuration and External Dependencies

The local configuration loader succeeds and the inspected settings indicate values are present for database connectivity, Supabase project configuration, and the Gemini credential. **No secret values are included in this report.** The configured agent model identifiers are `gemini-3.1-flash-lite`; the staff JWT settings are ES256 with the `authenticated` audience.

Relevant names and setup:

- Backend `.env`: `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_JWT_AUDIENCE`, `SUPABASE_JWT_ALGORITHM`, `ANONYMOUS_ACCESS_HMAC_KEY`, `GEMINI_API_KEY`, `COMPLAINT_ANALYST_MODEL`, `RESOLUTION_ROUTING_MODEL`, `MONITORING_ESCALATION_MODEL`, and worker polling settings. The example file uses placeholders; do not copy a placeholder secret into a live environment.
- Frontend `frontend/.env.local`: `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` (publishable/anon key only). Never place a service-role key in browser configuration.
- Runtime: PostgreSQL is reachable and migrated. Run FastAPI plus the Agent 1/Agent 2 worker and Agent 3 monitoring worker in separate processes. Vite proxies `/api` and `/health` to port 8000.
- External services: Gemini inference requires internet and provider availability/quota. Supabase sign-in requires the project and valid user credentials. Map tiles and location lookup use OpenStreetMap/Nominatim; the approximate-IP fallback uses ipapi. These external location services are not necessary if the evaluator manually enters a seeded alias.
- Cost status: no fallback paid model is configured. This audit did not inspect Google AI project billing/quota and did not send any Gemini request, so free availability and current usage limits are **unverified**. A configured model name and key do not guarantee free quota.
- Media: current complaint images are stored locally in private storage. Production object storage, malware scanning, and retention controls are intentionally outside a college-demo blocker unless real citizen data is used.
- Delivery: notifications are persisted in-app only; no email/SMS provider is configured.

## 7. Prioritized Remaining Work

### P0 — Demo blockers

#### P0.1 — Provision real demo staff identities that match synthetic references

- **Problem:** No staff principal maps to a seeded officer, senior authority, or independent reviewer. Assignment requires a live officer identity, matching directory subject, capability, and scope; escalation/review queues also require authorized recipients.
- **Why it matters:** Without these records, a new complaint cannot traverse assignment → monitoring → officer proof → reviewer/escalation as the evaluator-facing staff.
- **Files/modules:** `backend/seed_data/demo_municipality.json`; `backend/app/staff_identity.py`; `backend/app/staff_routes.py`; admin tab in `frontend/src/pages/StaffPortalPage.tsx`.
- **Recommended implementation:** Using the existing administrator account in a real browser, provision separate Supabase Auth users as needed, then create their application principals with exact synthetic directory subjects and least-required roles/grants/scopes. Do not alter the existing administrator or invent government identities; label the accounts as demo identities.
- **Dependencies:** A working provider login; the existing admin’s `staff:manage` capability; user interaction to create/confirm provider identities and credentials.
- **Verification:** Each user signs in and `/api/v1/staff/me` returns the expected role/capability/scope; routing references resolve the selected officer; a test assignment produces a monitoring case for the correct officer.
- **Who:** Supabase account creation/login requires the project owner/user. Codex can guide or perform local API verification after user-provided browser authentication, but must not fabricate tokens.

#### P0.2 — Verify the configured Gemini project can support the controlled demo at acceptable cost

- **Problem:** The credential is configured, but this audit did not verify its billing tier/quota or send an image. Model inference for Agent 1 and an escalation brief for Agent 3 remain live-unverified.
- **Why it matters:** The central AI claims cannot be demonstrated if the provider rejects the request or quota is exhausted. Free-tier status is project-specific and not established by repository configuration.
- **Files/modules:** `.env` setting names in `.env.example`; `backend/app/agents/gemini_client.py`; provider adapters in the three agent modules.
- **Recommended implementation:** In Google AI project settings, verify current billing/quota before the evaluator run. Then make one controlled Agent 1 request with `tests/fixtures/demo_potholes_commons.jpg` and no personal data. Do not send repeated requests on failure. If the provider cannot be used within the desired cost limit, report that accurately rather than claiming the demo is free.
- **Dependencies:** User access to Google AI project settings and confirmation to make a live inference request; outbound internet.
- **Verification:** One successful persisted analysis with provider/model/run status and no secret or personal data in output. For a full escalation demo, verify a confirmed breach can also obtain a provider response.
- **Who:** Dashboard/billing verification requires the user; Codex can run the controlled local test after explicit go-ahead.

#### P0.3 — Run one complete, browser-driven lifecycle with all local processes

- **Problem:** API, both workers, and Vite are now running and health-checked, but no live browser submission or monitoring case exists. A second, non-sensitive completed-repair image also needs to be available for the proof step.
- **Why it matters:** Existing tests validate slices, but the evaluator sees process startup, browser behavior, asynchronous polling, the human handoff, and resulting persisted workflow.
- **Files/modules:** `DEMO_RUNBOOK.md`; `backend/app/main.py`; `backend/app/workers/complaint_analysis_worker.py`; `backend/app/workers/monitoring_worker.py`; active React pages under `frontend/src/pages/`.
- **Recommended implementation:** Follow the runbook with the services already running. Submit the non-sensitive fixture, enter `Ward 01 Civic Center`, save the one-time access secret privately, complete routing approval/assignment, wait through the synthetic 60-second SLA, then submit a genuinely representative proof image and exercise citizen confirmation or dispute/reviewer decision.
- **Dependencies:** P0.1 operational identities, P0.2 provider availability/owner approval, and a suitable repair-proof image. PostgreSQL and synthetic references are present.
- **Verification:** Capture each UI transition and confirm in PostgreSQL that analysis, routing decision, monitoring case, breach/escalation or verification events, proof, final decision, and audit/notification rows were persisted.
- **Who:** Codex can start local services and assist with verification. The user must perform/observe real provider login and decide before a potentially billable external inference request.

### P1 — Important for a convincing demonstration

#### P1.1 — Confirm the academic scope for LangGraph

- **Problem:** The documented target mentions LangGraph, while runtime uses durable PostgreSQL jobs and no LangGraph dependency/state graph. Documentation now accurately records this.
- **Why it matters:** A grader may expect the documented technology. Do not claim LangGraph is implemented today.
- **Files/modules:** `docs/architecture/ai-agent-architecture.md`; `requirements.txt`; `backend/app/workers/complaint_analysis_worker.py`; `backend/app/workers/monitoring_worker.py`.
- **Recommended implementation:** Check the grading rubric. Do not install LangGraph or rewrite the working worker pipeline unless the course explicitly requires it. The documentation now describes the current worker orchestration.
- **Dependencies:** A product/academic scope decision; no dependency for demonstrating existing flows.
- **Verification:** Architecture statement matches dependencies and actual execution path; this repository review confirms the mismatch is documented.
- **Who:** User/team leader confirms the grading expectation; no implementation change is otherwise recommended.

#### P1.2 — Documentation status reconciliation (completed)

- **Problem:** `docs/README.md` had said jurisdiction resolution and frontend workflow were outstanding despite connected implementation.
- **Why it matters:** Evaluators and contributors could misunderstand what is ready and what remains pending.
- **Files/modules:** `docs/README.md`; optionally `docs/architecture/ai-agent-architecture.md` and `backend/README.md` where implementation status is described.
- **Recommended implementation:** Status wording has been corrected in `README.md`, `docs/README.md`, `docs/architecture/ai-agent-architecture.md`, `docs/architecture/implementation-blueprint.md`, and `backend/README.md`; it distinguishes synthetic data, code/tests, and still-unverified live flows.
- **Dependencies:** None.
- **Verification:** Reviewed the updated claims against source, current database state, test results, and runtime checks.
- **Who:** Codex can complete this locally.

#### P1.3 — Shared expired-session handling for protected evidence (completed)

- **Problem:** Protected evidence fetch methods previously bypassed the shared request handler’s 401 event.
- **Why it matters:** A timed-out staff session may leave a confusing or stale dashboard state during evidence review.
- **Files/modules:** `frontend/src/api/client.ts`; `frontend/src/pages/StaffPortalPage.tsx`.
- **Recommended implementation:** Completed. Evidence requests use shared authenticated fetch/error handling; only 401 expires the session, while 403 remains a permission failure.
- **Dependencies:** None.
- **Verification:** TypeScript compilation/production build pass. A focused mocked API-client check confirms the evidence Authorization header, 401 event, and non-logout 403 behavior. No frontend test runner is configured; live browser expiry behavior remains unverified.
- **Who:** Codex can implement and test locally.

### P2 — Optional for a college demo

- The operator checklist and full practical evaluator sequence are now in `DEMO_RUNBOOK.md`.
- For location-dependent routing, use the seeded text alias; the complaint form now has an empty initial location and a demo-only helper. Live reverse-geocoding may return an address that does not match the fictional dataset.
- External email/SMS, production object storage/scanning, broad deployment automation, and performance work are not required to demonstrate the present local workflow. Do not present them as implemented.
- The legacy `frontend/src/pages/OfficerReviewPage.tsx` is not imported by `App.tsx`; it is not the active staff workspace. Avoid demoing it.

## 8. Recommended Execution Plan

### Phase 1 — Demo identities and external-service preflight (local runtime is ready)

1. User confirms Google AI billing/quota is within the intended cost limit.
2. User signs in through the real Supabase browser flow as the existing administrator; local API/workers/Vite are already started in this environment.
3. Provision separate demo officer, senior-authority, and reviewer identities and their matching application principals/grants/scopes, using the synthetic directory subjects already in the seed data.
4. Verify each role through `/api/v1/staff/me`; do not fabricate JWTs or reuse the administrator as another role.

### Phase 2 — Controlled end-to-end run

1. Confirm PostgreSQL (already available), FastAPI, Agent 1/2 worker, Agent 3 worker, and Vite are still running.
2. Submit the non-sensitive fixture through the real frontend using a supported demo ward alias; save the returned reference and one-time secret.
3. Verify the real Agent 1 result, persisted Agent 2 proposal, staff review, and human-approved assignment.
4. Observe the 60-second synthetic SLA breach and Agent 3 event/brief; submit proof; exercise citizen confirm or dispute and reviewer handling.
5. Confirm the expected records and final state in PostgreSQL without exposing secrets or personal data.

### Phase 3 — Close demonstration-specific gaps

1. Fix only defects actually observed in the browser run.
2. Reconcile stale docs and decide whether the LangGraph difference is acceptable for the course rubric.
3. Prepare a concise evaluator script and accurately state which records/policies are synthetic.

## 9. Final Verdict

1. **Is the project currently demo-ready?** Partially ready. Local services are running and key code/test checks pass, but the complete live workflow has not been verified.
2. **What prevents it?** There are no mapped operational staff principals or monitoring cases; live Gemini image inference and Supabase browser authentication remain unverified; a separate, truthful repair-proof image is not included in the repository.
3. **Minimum work to become demo-ready:** Verify provider quota/cost, provision real demo staff identities through Supabase and the admin workflow, use the existing synthetic reference data, and complete one controlled browser-driven lifecycle using a supported alias, complaint fixture, and suitable repair-proof image.
4. **What should not be done now?** Do not spend demo time on production hosting, official municipal-policy approval, external SMS/email, large-scale optimization, or replacing the current model without evidence. Do not install LangGraph unless the course rubric requires it. Production use with real citizens has separate storage, privacy, scanning, and policy requirements.
5. **First next phase:** Complete Google AI billing/quota preflight and real Supabase demo-account provisioning, then perform the controlled browser workflow.

## Checks Performed

- Inspected current application routes, workers, agent adapters, models, migrations, frontend pages/client/auth context, environment variable names, run instructions, tests, and implementation-status documentation.
- Read-only PostgreSQL inspection confirmed 26 public tables and current workflow/reference counts. Counts for complaints, media, analyses, routing proposals, monitoring cases/jobs, staff principal/grant, and audit records were unchanged before and after the tests.
- `alembic -c backend/alembic.ini current`: `0009_staff_authz`.
- `alembic -c backend/alembic.ini check`: no new upgrade operations detected.
- `.venv\Scripts\python.exe -m pytest -q` with the opt-in PostgreSQL integration flag: **91 passed** after frontend changes. Integration fixtures roll back their outer transaction and clean uploaded files; agent providers are stubbed.
- `npm run build` (TypeScript compilation plus Vite production build): **passed**; Vite emitted a non-blocking >500 kB chunk warning. The project has no frontend unit-test runner configured.
- `npm run lint`: exit 0 with ten React warnings in existing UI files; no warning was emitted for the new scope manager or API client helper.
- Focused mocked frontend API-client check: passed; private evidence includes the current Authorization header, 401 dispatches session expiry, and 403 does not dispatch it.
- `alembic current`: `0009_staff_authz`; `alembic check`: no new upgrade operations.
- PostgreSQL connection query succeeds; `Ward 01 Civic Center` resolves to the synthetic municipality and Ward 01. Complaint/media/analysis/routing/staff counts remain at the pre-phase values; background jobs remain three succeeded; monitoring cases/jobs remain zero.
- Runtime: FastAPI startup completed; `GET /health/live` returned `alive`; `/docs` returned HTTP 200; Vite returned HTTP 200 on `http://127.0.0.1:5173`. A no-token `GET /api/v1/staff/me` through the Vite proxy returned the expected 401, confirming proxy connectivity and that the protected profile route still requires authentication. Both workers were launched from their documented entry points and remained alive without startup errors. Their queues are idle. The local URLs are `http://127.0.0.1:5173`, `http://127.0.0.1:8000/health/live`, and `http://127.0.0.1:8000/docs`.
- No Gemini API request, Supabase dashboard/account change, browser login, migration upgrade, seed run, bootstrap, or live complaint submission was performed.
- No database record, credential, branch, commit, or Git history was modified. Existing uncommitted working-tree changes were preserved. Source changes are limited to the authenticated evidence helper, admin scope UI, and demo location guidance. The requested frontend build regenerated ignored `frontend/dist` output; tests may update ignored caches.
- `DEMO_STAFF_SETUP.md` and `DEMO_RUNBOOK.md` are now the operator guides. The former read-only findings have been updated to reflect this phase and the current runtime.
