# Samadhan AI Agent 3: Monitoring and Escalation

**Purpose:** Explain the current Agent 3 implementation and the database and worker pieces that support it.

**Scope:** Agent 3 monitors assigned complaint work, reacts to confirmed SLA breaches, and routes unanswered resolution verification to an independent reviewer. It does not decide the SLA policy or perform the officer's work.

## 1. The three roles in this workflow

- **Agent 2 / approved policy data** supplies the selected SLA policy ID, its version, and the deadline. Agent 3 stores and monitors those values; it does not invent or calculate them.
- **Deterministic monitoring worker** checks due deadlines, updates states, records events, and creates durable jobs and in-app notification records. Deadline comparison is ordinary database/application logic; no language model is used for it.
- **Agent 3 (LLM)** uses the shared Gemini Developer API client and `GEMINI_API_KEY`, defaulting to `gemini-3.1-flash-lite`. It is invoked only for a durable job created after the worker confirms an SLA breach. It summarizes the case history and may recommend an eligible senior authority from configured database records. Its output is a proposal, not a policy decision or an independent action. No paid fallback is configured; free-tier availability depends on the Google AI project quota and billing configuration.

## 2. End-to-end workflow

```mermaid
flowchart TD
    A[Agent 2 / approved policy provides SLA ID, version, deadline] --> B[Application saves monitoring case]
    B --> C[Deterministic worker scans due cases]
    C --> D{Officer submitted proof by SLA deadline?}
    D -- Yes --> E[Mark SLA met]
    D -- No --> F[Record SLA_BREACHED event and durable job]
    F --> G[Agent 3 summarizes history and recommends eligible senior authority]
    G --> H[Validate recommendation against active database authority]
    H --> I[Save proposal and create senior authority notification record]
    E --> J{Officer submits resolution image?}
    I --> J
    J -- Yes --> K[Keep complaint open; set pending citizen verification]
    K --> L[Create citizen notification record with protected proof link]
    L --> M{Citizen responds before verification deadline?}
    M -- Confirms --> N[Close complaint and record citizen confirmation]
    M -- Disputes --> O[Assign senior authority in same department]
    O --> O2{Senior authority outcome?}
    O2 -- Confirms complete --> O3[Close complaint]
    O2 -- Returns for work --> O4[Reopen work for assigned officer]
    M -- No response --> P[Record overdue event and assign independent reviewer]
    P --> Q[Create reviewer notification record with protected proof link]
    Q --> R{Reviewer outcome?}
    R -- Confirms complete --> R1[Close complaint]
    R -- Finds incomplete --> R2[Return work to assigned officer]
    R -. Late citizen response is recorded for reviewer; it cannot close or cancel review .-> Q
```

The worker runs on a configurable interval and examines indexed due rows. It is a deterministic service, not an LLM polling loop. Only the escalation reasoning step calls the LLM, and only after an `SLA_BREACHED` event exists.

## 3. What happens when work is completed

1. The assigned officer submits an image through the resolution-proof route.
2. The image is stored privately; the database keeps an opaque evidence reference and media metadata.
3. The complaint is **not closed**. The monitoring case moves through `resolution_submitted` to `pending_citizen_verification`; the complaint status is `resolved_pending_verification`.
4. The citizen receives an in-app notification record and a protected proof URL.
5. At 48 elapsed hours without a citizen response, the worker records one reminder event and queues one in-app reminder; the case stays pending. At the same local wall-clock time seven calendar days after verification starts, the worker records `VERIFICATION_OVERDUE` and assigns an eligible independent reviewer from the same jurisdiction, with no department affiliation.

The officer proof upload and protected proof reads are implemented. Citizens can confirm completion or dispute it; both disputes and seven-day silence go to an assigned Independent Reviewer. The reviewer can confirm completion and close the case, or return the work to the officer. Late citizen responses after reviewer assignment are recorded for the reviewer and cannot auto-close or cancel the review. A recipient-scoped in-app notification API is implemented. A frontend inbox and email/SMS/WhatsApp delivery are not included.

### Officer proof API

- `POST /api/v1/staff/complaints/{public_reference}/resolution-proof` accepts an image from the assigned officer with the `complaint:resolve` permission.
- `GET /api/v1/complaints/{public_reference}/verification-proof` serves the proof only to the complaint owner.
- `GET /api/v1/staff/verification-reviews/{public_reference}/proof` serves it only to the assigned active Independent Reviewer with the Samadhan `complaint_verification:review` grant and matching resource scope. External token permission claims are ignored.
- `POST /api/v1/complaints/{public_reference}/verification-decision` accepts citizen `confirm` or `dispute`; disputes require a reason and are assigned to an eligible Independent Reviewer from the same jurisdiction, outside the department under review.
- `GET /api/v1/staff/verification-reviews/{public_reference}` returns overdue or dispute review context, including late citizen responses, only to the assigned independent reviewer.
- `POST /api/v1/staff/verification-reviews/{public_reference}/decision` lets the assigned reviewer confirm completion or return the work to the officer for either review type.
- `GET /api/v1/notifications?unread_only=true` lists only notifications addressed to the caller; staff require `monitoring_notifications:read`.
- `PATCH /api/v1/notifications/{notification_id}/read` marks only the caller's notification as read.
- Upload stores a normalized private image and metadata, changes the complaint status to `resolved_pending_verification`, and does not close it. The deterministic worker starts the citizen verification window and records the citizen notification on its next scan. Late responses after reviewer assignment are retained for the reviewer and cannot auto-close or cancel review.

These routes require an existing `monitoring_cases` record. Agent 2's staff assignment operation now registers that case transactionally when, and only when, approved routing and SLA reference rows validate.

## 4. What happens when an SLA is breached

1. The worker locks due active cases to prevent duplicate processing.
2. It treats work as timely if the officer's completion/proof submission was recorded at or before the stored deadline. Otherwise it records `SLA_BREACHED`, marks escalation open, and creates one idempotent durable job.
3. A worker claims the job with a lease and retry limit.
4. The LLM receives bounded case history, the recorded policy ID/version/deadline, and candidates already selected from active authority records.
5. The returned recommendation is checked against the current authority records. If eligible, the proposal is stored and an in-app notification record is created for that senior authority.

The model cannot choose a person outside the supplied authority list, change a deadline, close a complaint, or claim a notification was delivered. The real-world authority hierarchy and eligibility data must be approved and loaded by the project.

## 5. Database tables

| Table | Purpose |
|---|---|
| `monitoring_cases` | One monitoring record per complaint; stores assigned officer, Agent 2's SLA reference/version/deadline, work state, verification state, proof reference, and escalation state. |
| `monitoring_authorities` | Approved senior-authority and independent-reviewer directory used to find eligible recipients. |
| `monitoring_events` | Append-oriented record of breach, verification, and Agent 3 proposal events. Idempotency keys help prevent duplicates. |
| `monitoring_jobs` | Durable, retryable Agent 3 work created from a confirmed breach event. |
| `monitoring_notifications` | Durable in-app notification records for citizens, senior authorities, and reviewers. It is not itself an email or SMS service. |

Existing tables are also used: `complaints` holds the complaint and citizen owner; `complaint_events` provides complaint history; `complaint_media` stores image metadata while the image bytes live in private object storage.

Authority subject fields on `monitoring_cases` correspond to identity subjects but are not foreign keys because the identity provider is external. `monitoring_cases.complaint_id` references `complaints.id`.

## 6. Important states

| Record | State | Meaning |
|---|---|---|
| SLA | `active` | Waiting for the recorded deadline or officer completion. |
| SLA | `met` | Completion/proof submission was recorded by the deadline. |
| SLA | `breached` | Deadline passed without completion recorded by that deadline. |
| Work | `resolution_submitted` | Officer submitted proof; verification has not yet started. |
| Work | `pending_citizen_verification` | Proof is available and the citizen has a response window. This is not closed. |
| Verification | `pending_citizen` | Waiting for citizen confirmation or dispute. |
| Verification | `review_required` | No citizen response by the deadline; reviewer assignment is required. |
| Verification | `approved` | Citizen or assigned reviewer/authority confirmed completion; case is closed. |
| Verification | `disputed` | Citizen dispute is awaiting the assigned Independent Reviewer. |

## 7. Run the database migration and worker

From the project root, configure PostgreSQL in `.env`, then apply all migrations:

```powershell
alembic -c backend/alembic.ini upgrade head
```

Load only approved authority-directory records into `monitoring_authorities`. The application integration should register each case using Agent 2's already-selected policy and deadline. Then start the deterministic worker in a separate process:

The direct `PUT /api/v1/staff/monitoring/cases/{public_reference}` integration remains protected by `complaint:monitoring:register` for trusted integrations. The root Agent 2 route is preferred for normal assignments: `POST /api/v1/staff/routing-proposals/{proposal_id}/assign` requires `complaint:routing:assign`, verifies approved department, officer eligibility/workload, complaint jurisdiction and SLA policy rows, then invokes `register_monitoring_case` in the same transaction. It derives the deadline from the approved SLA duration; Agent 3 itself does not choose policy. The migration creates no reference rows, so the assignment route remains closed until verified data has been loaded.

```powershell
python -m backend.app.workers.monitoring_worker
```

For a single local iteration, use:

```powershell
python -m backend.app.workers.monitoring_worker --once
```

## 8. Configuration and decisions still needed

- The overdue threshold defaults to seven calendar days; the 48-hour reminder is separately configurable. Routing reference rows may provide an IANA timezone, which is copied to each monitoring case. If it is absent, the current engineering fallback calculates in UTC and sets `timezone_fallback_used` in the verification-start event and notification; this fallback is visible and must not be described as an official municipal timezone policy. For daylight-saving transitions, ambiguous times choose the earlier occurrence; nonexistent local times move forward to the first valid minute.
- The configured authority directory must reflect the approved jurisdiction and department hierarchy. Reviewer independence must be enforced by trusted data and permissions.
- Confirm image storage, malware scanning, retention, and model-provider data handling before production.
- Build a frontend notification inbox or approved external delivery adapter if users need to receive notification records outside the API.
- Load approved jurisdiction, department, officer eligibility/capacity, and SLA data before enabling assignment.
- Populate the optional timezone on each approved department/jurisdiction routing reference from a verified source. Missing timezone does not block the 48-hour reminder; the seven-calendar-day deadline uses the explicit, surfaced UTC fallback until verified timezone data is supplied.
- Multi-department parent/child tickets now have separate complaint rows; each assigned child receives its own monitoring case and child status changes update the parent projection. Review the aggregate states and citizen-visible history rules before production.

## 9. Source locations

- Agent contract: `backend/app/agents/monitoring_escalation.py`
- Deterministic monitor and durable jobs: `backend/app/workers/monitoring_worker.py`
- Agent 2 SLA registration and officer proof integration: `backend/app/monitoring.py`
- Database models: `backend/app/models.py`
- Agent 3 migration: `backend/migrations/versions/0004_agent3_monitoring.py`
- Existing implementation notes: `docs/architecture/agent3-monitoring-implementation.md`
