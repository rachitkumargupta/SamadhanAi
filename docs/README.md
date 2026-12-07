# Samadhan AI documentation

This documentation set is aligned to the supplied **Complete Project Specification & Implementation Blueprint** on 2026-10-21. [Master implementation blueprint](architecture/implementation-blueprint.md) is the cross-document baseline. It describes the target, not proof of implementation. Product/privacy decisions explicitly marked pending must be approved before real-user/production use.

## Current status

The backend implements image-first anonymous intake, durable Agent 1 analysis and Agent 2 proposal processing, parent/child tickets, jurisdiction resolution from configured aliases, staff-authorized assignment, and Agent 3 monitoring/verification. React includes citizen tracking and connected staff workflows. Migrations create the reference tables empty; the current local database has a separately loaded, clearly labelled synthetic evaluator dataset. The administrator workflow provisions staff principals against those existing references; no general municipal-reference administration UI is implemented. Automated tests and PostgreSQL integration checks pass, but real Supabase browser login, live Gemini image inference, and a complete browser-driven lifecycle remain unverified. The workers implement the current orchestration; LangGraph remains a target-scope decision. Official municipal data/policy approval, external notification delivery, and production media integrations remain outstanding. Check [backend setup and implementation status](../backend/README.md), [Agent 2 integration](architecture/agent2-integration.md), [Agent 3 implementation notes](architecture/agent3-monitoring-implementation.md), and [roadmap](planning/roadmap.md) before treating target capabilities as live-verified.

## Contents

- [Master implementation blueprint](architecture/implementation-blueprint.md)
- [Product requirements](requirements/PRD.md)
- [Functional requirements](requirements/functional-requirements.md)
- [Non-functional requirements](requirements/non-functional-requirements.md)
- [MVP scope and release gates](requirements/MVP-scope.md)
- [Roles and use cases](requirements/user-roles-and-use-cases.md)
- [System architecture](architecture/system-architecture.md)
- [Backend architecture](architecture/backend-architecture.md)
- [Three-agent contracts](architecture/ai-agent-architecture.md)
- [Agent 2 integration](architecture/agent2-integration.md)
- [Complaint lifecycle](architecture/complaint-lifecycle.md)
- [Conceptual data model](database/data-model.md)
- [Security design](security/security-design.md)
- [API guidelines](api/api-guidelines.md)
- [API error handling](api/error-handling.md)
- [Architecture decisions](decisions/README.md)
- [Development standards](development/standards.md)
- [Roadmap and workstream boundaries](planning/roadmap.md)

## Status conventions

“Target” reflects the supplied blueprint. “Proposed” or “pending approval” means a policy, provider, deployment or operational owner still needs to decide. “Implemented” is reserved for code present in the repository; “verified” requires recorded checks. Demonstration policies must be labelled and must not be presented as official municipal rules.
