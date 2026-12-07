# Agent 2 integration

**Status:** Integrated into the existing PostgreSQL-backed complaint worker. Recommendations are persisted; real assignments require approved municipal references and explicit staff authorization.

## Workflow

1. The Agent 1 worker saves a validated `ComplaintAnalysis` and queues one `resolution_routing` job in the same transaction. Its unique idempotency key is scoped to the analysis ID.
2. Agent 2 loads that persisted result and validates the exact Agent 1 schema. The adapter maps `detected_issues`; it preserves category, evidence, analysis facts/inferences, confidence, severity/priority recommendation, priority score/rationale, uncertainty, missing-information codes, contradictions, generated-description context and review reasons. Agent 1 v1.2 has no issue IDs, so the adapter derives stable UUIDv5 keys from analysis ID and issue position.
3. Local TF-IDF retrieval may return draft policy excerpts. They are labeled `DRAFT`, are not official, and cannot authorize an assignment or deadline.
4. Gemini Developer API receives only the validated text result and draft excerpts. It uses the shared `GEMINI_API_KEY`; model setting `RESOLUTION_ROUTING_MODEL` defaults to `gemini-3.1-flash-lite`. Google's current [pricing page](https://ai.google.dev/gemini-api/docs/pricing) lists free-tier standard input/output for this model as well as paid-tier pricing. The project tier controls actual quota and billing; configure a no-billing project if the demonstration must not incur charges. The request is single-attempt with a bounded timeout. There is no Ollama, Voyage, Beam, or other paid-provider fallback in the integrated route; only transient errors receive one bounded durable retry. Automated tests stub the provider.
5. The model receives active, approved department labels for the already-resolved complaint jurisdiction and returns one label per issue. Pydantic and application checks reject empty inputs, malformed results, duplicate/unknown/missing issue keys, and labels outside that department allowlist. Department labels are recommendations only; no IDs, officer, jurisdiction, or SLA are accepted from the model. Complaint text and retrieved excerpts are explicitly treated as untrusted data, never instructions.
6. Agent 2 stores a `routing_proposals` record and audit event. Unavailable credentials, quota/access failure, malformed Agent 1 output, uncertainty, or missing references leave a review-only proposal. Retryable provider/network errors use the durable job's bounded retry policy.
7. A multi-issue proposal creates one child `complaints` row per issue, with a self-referencing parent, stable issue key, uniqueness protection, and internal event. Retries reuse existing children. Child descriptions retain the original citizen text; model-generated issue wording stays in the proposal. Child status changes synchronize a parent status projection transactionally and append an internal audit event.
8. A Department Administrator signs in through Supabase; the API verifies the asymmetric token and reads the active `complaint:routing:assign` grant and resource scope from Samadhan's database. Each issue needs a saved human approval. Assignment then requires a verified jurisdiction, approved active department/officer/SLA references, a provisioned officer with `complaint:resolve`, matching scope, and available capacity. The application derives the deadline, writes the audit event, and registers Agent 3 monitoring in the same transaction. Agent 3 applies its deterministic SLA breach scheduler and event-triggered escalation flow.

## Physical data

Migration `0006_resolution_routing` adds:

- `routing_proposals`: versioned JSON proposal, source complaint, Agent 1 analysis and Agent 2 run.
- Self-referential `complaints.parent_complaint_id`, `child_issue_key`, and optional verified `jurisdiction_id`.
- `background_jobs.payload` for the source analysis ID.
- `routing_department_references`, `routing_officer_eligibility`, and `routing_sla_policies`.

Migrations intentionally leave reference tables empty. An opt-in, idempotent seed command loads the fictional records from `backend/seed_data/demo_municipality.json`; each row carries a `synthetic` marker and a `SYNTHETIC DEMO ONLY` source label and must never be represented as official policy or municipal data. `backend/app/jurisdiction.py` resolves configured location aliases only when they identify one active ward; missing/ambiguous locations remain unassigned. The loader is the current import interface; a staff reference-data admin UI and verified real-world sources are not implemented. With no active references, assignment safely conflicts. Each assigned child receives its own Agent 3 monitoring case and SLA clock.

## Run and verify

Apply schema updates with `alembic -c backend/alembic.ini upgrade head`. Run the API with `python -m uvicorn backend.app.main:app --reload` and the combined Agent 1/Agent 2 durable worker with `python -m backend.app.workers.complaint_analysis_worker`.

Run offline routing tests with `python -m unittest tests.test_resolution_routing -v`; run the opt-in PostgreSQL workflow test with `SAMADHAN_RUN_POSTGRES_INTEGRATION=1 python -m unittest tests.test_anonymous_postgres_integration -v`. Neither test makes a Gemini request.

## Remaining integration work

- Obtain verified municipal jurisdiction, department, officer eligibility/workload, and versioned SLA data before any non-demo deployment.
- Review the implemented parent status aggregation rules and define citizen-visible parent/child history behavior.
- Supply verified municipal references and map actual provider users to synthetic evaluator identities where needed. The staff review/assignment UI and Supabase JWT integration are implemented; live provider setup has not been verified.
- Validate current Gemini model access and quota in a separately authorized live check; implementation tests do not make provider calls.
