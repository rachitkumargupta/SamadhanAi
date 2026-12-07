# Samadhan AI — College Demo Runbook

This runbook uses the **synthetic evaluator municipality** already loaded in the local PostgreSQL database. Its ward, department, officer, SLA, senior authority, and reviewer records are fictional and are not official municipal data or policy. Do not use real citizen complaints or personal images in the demonstration.

## 1. What must be ready

- PostgreSQL 17 running locally; the existing `samadhan` database must remain intact and at Alembic head `0009_staff_authz`.
- A working local `.env` and `frontend/.env.local`; never share their contents or place a service-role key in the frontend.
- Supabase dashboard checks completed by the project owner: existing system administrator Auth account can sign in; demo account identities have been created or confirmed; Google AI project billing/quota is understood before any live inference request.
- Demo staff principals provisioned as described in [DEMO_STAFF_SETUP.md](DEMO_STAFF_SETUP.md).
- Two non-sensitive demo images: the complaint image `tests/fixtures/demo_potholes_commons.jpg`, and a separate image that actually represents completed repair for the proof step. Do not show the pothole image as proof of repair.
- Five PowerShell terminals. The database is already migrated and seeded; do **not** run migrations, bootstrap, or seed commands as part of this run.

The current local configuration uses `gemini-3.1-flash-lite` for Agent 1, Agent 2, and Agent 3. This runbook does not guarantee free quota. No live Gemini request should be made until the project owner has checked billing/quota and approved the controlled request.

### Google AI billing and quota preflight (project owner)

1. Sign in to [Google AI Studio](https://aistudio.google.com/) with the Google account that owns the project used by the configured API key.
2. Open [API keys](https://aistudio.google.com/api-keys) and identify the associated project from its project entry. Do not reveal, copy, or share the key. Do not click **Set up billing** during a no-charge verification.
3. Open [Projects](https://aistudio.google.com/projects) and check that project's **Billing Tier**/billing state. If it is a paid tier or a billing account is linked, requests may incur charges; stop unless the owner accepts that. Google documents the Free and Paid tiers and billing setup in its [billing documentation](https://ai.google.dev/gemini-api/docs/billing).
4. Open [Rate limits](https://aistudio.google.com/rate-limit) and check the row for `gemini-3.1-flash-lite` in the project's currently active tier. Review the model's request/token limits and current usage. The limits are project- and model-dependent; the dashboard is the authoritative live view. Google describes the usage dimensions and current dashboard in its [rate limits documentation](https://ai.google.dev/gemini-api/docs/rate-limits).
5. Open AI Studio **Dashboard → Usage** and review recent usage for the same project. Confirm the account still has available quota for a single controlled image-analysis request and, if showing Agent 3, one escalation-brief request.
6. Record only the tier/billing state and whether model quota is available. Do not share the API key, billing details, access tokens, or account screenshots containing secrets. If the tier or cost exposure is uncertain, do not call Gemini; ask the project owner to decide.

## 2. Start the services

Open PowerShell in the repository root:

```powershell
Set-Location C:\Users\HP\OneDrive\Desktop\SamadhanAI
```

Before starting, avoid duplicate processes and verify database connectivity and migration state:

```powershell
Get-NetTCPConnection -State Listen -LocalPort 8000,5173 -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe -c "from sqlalchemy import text; from backend.app.database import SessionLocal; db=SessionLocal(); print('database query:', db.execute(text('select 1')).scalar()); db.close()"
.\.venv\Scripts\python.exe -m alembic -c backend\alembic.ini current
.\.venv\Scripts\python.exe -m alembic -c backend\alembic.ini check
```

Expected migration state is `0009_staff_authz`, and the schema check should report no new upgrade operations. Do not use `alembic upgrade`, seed, or bootstrap commands for this already-prepared local database.

Start one command per terminal, all from the repository root:

**Terminal 1 — FastAPI**

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

**Terminal 2 — Agent 1 and Agent 2 durable worker**

```powershell
.\.venv\Scripts\python.exe -m backend.app.workers.complaint_analysis_worker
```

**Terminal 3 — Agent 3 monitoring worker**

```powershell
.\.venv\Scripts\python.exe -m backend.app.workers.monitoring_worker
```

**Terminal 4 — React/Vite**

```powershell
Set-Location C:\Users\HP\OneDrive\Desktop\SamadhanAI\frontend
npm run dev -- --host 127.0.0.1
```

Wait for startup messages in all four terminals. The backend workers are separate processes; starting FastAPI does not start them. Open a fifth terminal and check:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health/live
Invoke-WebRequest -Method Head http://127.0.0.1:5173
```

Expected URLs:

- Citizen and staff application: `http://127.0.0.1:5173`
- FastAPI health: `http://127.0.0.1:8000/health/live`
- FastAPI interactive docs: `http://127.0.0.1:8000/docs`

The Vite development proxy forwards `/api` and `/health` to the FastAPI server on port 8000.

## 3. Sign in and verify the staff personas

1. Open `http://127.0.0.1:5173` and select **Staff**.
2. Sign in with the existing system administrator's Supabase Auth credentials. Do not put credentials in this runbook, terminal command, or screenshot.
3. Confirm the administrator profile is authorized and open **Staff access**. The system administrator provisions accounts; it is not an officer, reviewer, or routing administrator.
4. Follow [DEMO_STAFF_SETUP.md](DEMO_STAFF_SETUP.md) to create/confirm separate Supabase users and their Samadhan principals. Required demo personas are a department administrator, a roads officer, a roads senior authority, and an independent reviewer.
5. Sign in as each persona and confirm the expected role-specific tabs. For endpoint verification, inspect the response to `GET /api/v1/staff/me` in Developer Tools → Network; never copy or share the Authorization header.

## 4. Submit a citizen complaint

1. In the app, choose **Lodge complaint**.
2. Upload `tests/fixtures/demo_potholes_commons.jpg` from the repository.
3. Enter the exact location alias **Ward 01 Civic Center**. The form's location text is sent to the API; the synthetic alias resolves to `SAMADHAN-DEMO-MUNICIPALITY` / `SAMADHAN-DEMO-WARD-01`. Do not use GPS/reverse-geocoding for this synthetic routing scenario, because a real geocoder address may not match the fictional dataset.
4. Keep or edit the description to accurately describe the complaint image, then submit.
5. Save the displayed complaint reference and one-time access secret somewhere private for the demonstration. The secret is only returned at submission. Do not include it in a shared screenshot or report.
6. The app should open the status view and poll the analysis while its durable job runs. If you navigate away, use the reference and secret in **Track a complaint**.

The UI can show a completion/error result, but a live Agent 1 analysis still requires Gemini internet access, available project quota, and a successful provider response. If the API reports a terminal analysis error, use the worker logs and safe status shown by the UI; do not retry repeatedly or paste provider credentials into chat.

## 5. Review and assign the routing proposal

1. Sign out of the citizen view if needed; sign in with the **department administrator** demo account.
2. Open **Routing** and select the new proposal for the complaint.
3. Review the recommendation and the supporting reasoning. A recommendation is not an assignment. Record a reason when approving or rejecting it.
4. Approve the proposed issue. If using a different department, provide an override reason.
5. Prepare assignment. Select the approved synthetic roads department, the provisioned officer matching `demo:officer:roads-01`, and the policy `DEMO-DEMO_ROADS-ESCALATION-60S` (60 seconds). The application validates the decision, active references, officer identity/grant/scope, and SLA before registering monitoring.
6. Assign and confirm the UI reports success. This creates the monitoring case transactionally with assignment.

If no officer appears in the selection list, first verify that the selected Auth UUID is mapped to the exact officer directory subject, has `complaint:resolve`, and has a matching jurisdiction/department scope. Do not edit the database manually.

## 6. Demonstrate SLA breach and escalation

1. Sign in as the **roads senior authority** and open **Escalations** and **Notifications** in another browser session/profile if available. Separate sessions make role changes easier to follow.
2. Keep the monitoring worker terminal open. The selected 60-second SLA is synthetic and is only for the controlled demonstration; it is not a municipal service commitment.
3. Wait until the persisted SLA deadline has passed and allow the worker polling interval to run. The worker detects the deadline deterministically, persists the breach event, and queues Agent 3 only after the confirmed breach.
4. Wait for the Agent 3 job to complete. Confirm the escalation item/brief appears to the authorized senior authority and that relevant in-app notifications are visible.

The AI-generated brief still depends on configured Gemini availability/quota. The breach itself is determined by application/database deadlines, not continuous LLM polling.

## 7. Submit proof and complete citizen verification

1. Sign in as the **roads officer** and open **My assigned work**.
2. Open the assigned complaint. Upload the separate non-sensitive image that accurately depicts completed repair as resolution proof. Do not reuse the original pothole image unless it truly depicts the completed work.
3. Confirm the officer submission succeeds. It should move the complaint into pending citizen verification, not directly to final closure.
4. Return to the citizen status view using the complaint reference and one-time secret. Inspect the proof and choose **Confirm resolution** or **Lodge dispute** with a reason.
5. To show independent review without waiting seven days, choose dispute. Sign in as the **independent reviewer**, open **Verification**, review the proof/history, and record a reasoned outcome (confirm completion or return it for more work).
6. Confirm the resulting complaint status and generated in-app notifications in the UI. The citizen's silence must not close the case; the overdue route is a separate seven-calendar-day workflow and is too long for this short demonstration.

## 8. Safe database verification

For a high-level read-only check that does not print citizen secrets, run this from the repository root after the demo:

```powershell
.\.venv\Scripts\python.exe -c "from sqlalchemy import inspect, text; from backend.app.database import SessionLocal; db=SessionLocal(); i=inspect(db.bind); tables=set(i.get_table_names(schema='public')); names=['complaints','complaint_analysis','routing_proposals','monitoring_cases','monitoring_events','monitoring_jobs','monitoring_notifications','staff_authorization_audit']; [print(n, db.execute(text(f'SELECT count(*) FROM public.\"{n}\"')).scalar()) for n in names if n in tables]; db.close()"
```

For an individual complaint, use the citizen page with the reference and secret. Do not query or display access-secret verifier values, identity tokens, passwords, API keys, or private image bytes.

## 9. Troubleshooting

| Symptom | Check |
|---|---|
| Frontend cannot connect | Confirm FastAPI is running on port 8000 and Vite on 5173; check `GET /health/live`. |
| Complaint submits but analysis stays pending | Confirm the complaint worker is running and connected to PostgreSQL; inspect its terminal for a safe provider/job error. |
| Analysis fails | Verify `GEMINI_API_KEY` is present without printing it, the configured model is `gemini-3.1-flash-lite`, outbound connectivity works, and the Google AI project has quota. Check billing/quota in the dashboard before any retry. |
| No jurisdiction/department references | Enter exact alias `Ward 01 Civic Center`; do not use a geocoded real address for this synthetic dataset. |
| No officer in routing selection | Confirm the officer's actual Supabase Auth UUID is mapped to the selected existing `demo:officer:roads-01` subject with the officer role, grants, and matching scope. |
| No escalation appears after a minute | Confirm assignment registered a monitoring case with the `...ESCALATION-60S` synthetic policy; keep the monitoring worker running and check its terminal. |
| 401 in staff portal | Sign in again with the correct Supabase account; inspect `/api/v1/staff/me` and confirm the account maps to an active Samadhan principal. |
| 403 in staff portal | The authenticated account lacks the required role, capability, or resource scope. Correct the principal through the system administrator workflow; do not weaken authorization. |
| Gemini is unavailable or quota is uncertain | Stop before repeated requests. Verify project billing/quota in Google AI settings; do not claim live AI completion until a single controlled inference succeeds. |

## 10. Shut down

When the demonstration is over, press `Ctrl+C` in each of the four service terminals (FastAPI, both workers, and Vite). Do not stop or modify PostgreSQL unless you are deliberately shutting down the local database service.
