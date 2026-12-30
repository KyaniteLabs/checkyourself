# 90 — Advanced Capability Stack

This folder contains the full advanced production-hardening capability stack.

Most users should start with the standard diagnostic workflow. Use this advanced stack when the app is complex, high-risk, multi-tenant, AI-enabled, production-facing, or client/revenue-critical.

The advanced stack includes 20 capabilities covering:

- orchestration;
- spec-driven delivery;
- frontend;
- API/backend;
- data and migrations;
- auth and access control;
- multitenancy/RLS;
- security and threat modeling;
- secrets/config/runtime;
- testing;
- CI/CD and supply chain;
- hosting/deployment/release;
- cloud/IaC;
- performance/caching/rate limits;
- scaling/resilience;
- observability/SRE/incident response;
- recovery/continuity;
- AI/RAG/agent governance;
- privacy/compliance/data governance;
- design craft and anti-slop.

These are deliberately hidden under `90_ADVANCED/` so beginners are not overwhelmed, but serious users can go deep.

The capability pack is versioned independently from the CheckYourself product
version: `MANIFEST.yaml` carries the pack version, which only bumps when pack
content changes.
