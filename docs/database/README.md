# Samadhan AI database design and maintenance

## Purpose

The database supports complaint intake, Agent 1 analysis, Agent 2 routing proposals and child tickets, approved routing references, Agent 3 monitoring, and audit history.

## Core backend tables

- `complaints`: public reference, owner subject, description, location text, status, creation time.
- `anonymous_complaint_credentials`: complaint FK, unique keyed verifier, HMAC key ID, created/expiry/revocation timestamps. Raw access secrets are never persisted.
- `anonymous_access_rate_limits`: HMAC-keyed request buckets, window counters and temporary block times; raw client IPs are not persisted.
- `complaint_media`: media object metadata, type, size, checksum, uploader, and creation time.
- `complaint_events`: complaint event type, actor, previous/resulting state, reason, correlation ID, visibility, and timestamp.
- `background_jobs`: work type, status, retry information, lease fields, and timestamps.
- `agent_runs`: agent name, provider/model, schema version, attempt number, status, and timestamps.
- `complaint_analysis`: structured JSON analysis output linked to a complaint, media record, and agent run.
- `routing_proposals`: validated Agent 2 output linked to Agent 1 analysis and Agent 2 run.
- `routing_department_references`, `routing_officer_eligibility`, `routing_sla_policies`: active approved-source routing data. Migrations leave these empty; the optional seed command supplies explicitly synthetic evaluator records, not verified municipal records.
- `complaints.parent_complaint_id`, `child_issue_key`, and nullable `jurisdiction_id`: composite ticket linkage and trusted routing scope.

These descriptions summarize selected SQLAlchemy models; confirm details against the current source before changing the schema. Migrations `0005_anonymous_complaint_access` through `0008_jurisdiction_mapping` add anonymous access, routing proposals, composite complaint links, routing references, and explicit jurisdiction/ward location aliases.

## Relationships in supplied models

- A complaint can have many media records and events.
- A background job references a complaint and a media record.
- An agent run references a complaint and a background job.
- A complaint analysis record references a complaint, media record, and agent run.

The database also contains additional fields and relationships not represented in these six models. Do not remove them without team review.

## Development workflow

1. Create a local development database.
2. Configure `DATABASE_URL` privately in `.env`.
3. Install compatible PostgreSQL. pgvector is not required by the current TF-IDF routing implementation.
4. Apply reviewed schema revisions with `alembic -c backend/alembic.ini upgrade head`.
5. Verify migration state with `alembic -c backend/alembic.ini current` and compare ORM metadata with `alembic -c backend/alembic.ini check`.
6. Run PostgreSQL integration tests against the configured database with the documented opt-in flag.

## Security and change control

Never commit credentials, real citizen/complaint data, or local virtual environments. Coordinate schema changes with backend developers. Prefer repeatable reviewed migrations over undocumented manual edits.
