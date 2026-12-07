# Retired Agent 2 prototype

This directory retains draft policy texts only for local TF-IDF retrieval. Its former independent FastAPI entry point, cloud-model/embedding adapters, provider test scripts, and nested dependency set have been retired.

The integrated Agent 2 implementation is `backend/app/agents/resolution_routing.py` and runs through the root PostgreSQL job worker in `backend/app/workers/complaint_analysis_worker.py`. Do not run or import the former prototype modules. The text files under `policies/` are drafts, not approved municipal policy.
