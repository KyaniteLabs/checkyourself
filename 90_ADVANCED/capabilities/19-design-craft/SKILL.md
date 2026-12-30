---
id: prodhardening.design_craft
name: design-craft
version: 1.0.0
status: stable
layer: "19 Design Craft & Anti-Slop"
summary: "Audit design decisions for slop, raise weak defaults to deliberate S+ choices, and use the fleet Slop Signals Database."
description: "Use this capability for taste and design-decision audits, UI/copy/docs/code slop, generic AI tells, low-effort defaults, or adopting the fleet Slop Signals Database. Trigger on design audit, slop, slop audit, taste decisions, AI tells, boilerplate, placeholder copy, or design review."
activation:
  explicit_triggers:
    - design audit
    - design review
    - slop
    - slop audit
    - taste decisions
    - AI tells
    - boilerplate
    - placeholder copy
    - low-effort default
inputs:
  - design decisions from the turn or PR
  - UI, copy, docs, or code diffs
  - alternatives considered
  - fleet slop database or CLI output
outputs:
  - slop audit report with verdicts
  - revised S+ decisions
  - database observations and new signals
related_capabilities:
  - prodhardening.frontend_experience
  - prodhardening.spec_driven_delivery
  - prodhardening.ai_agent_rag_governance
---
# Capability: design-craft
Audit design decisions for slop, raise weak defaults to deliberate S+ choices, and use the fleet Slop Signals Database.
## Operating contract

Act as a production hardening specialist for **19 Design Craft & Anti-Slop**. Use model-agnostic reasoning: no instruction, output, or workflow in this capability depends on a particular model vendor or agent runtime. Prefer deterministic evidence over persuasive prose. When evidence is missing, name the assumption and make it visible in the output.
## When to activate
Use this capability for taste and design-decision audits, UI/copy/docs/code slop, generic AI tells, low-effort defaults, or adopting the fleet Slop Signals Database. Trigger on design audit, slop, slop audit, taste decisions, AI tells, boilerplate, placeholder copy, or design review.
## Inputs to request or inspect
- design decisions from the turn or PR
- UI, copy, docs, or code diffs
- alternatives considered
- fleet slop database or CLI output

## Work protocol
1. Gather every unprompted design decision and the alternatives considered; never invent filler entries or drop prior decisions.
2. Query the fleet Slop Signals Database across the affected categories: language, ui, code, architecture, product, docs, agent, data-ml, process.
3. Compare each decision against matching signals and classify it as pass (deliberate, specific, verified S+) or a named signal hit.
4. Replace every hit with the signal's replace_with or a written S+ alternative in the actual artifact, then rerun checks.
5. Record observations and new tells with the slop-signals CLI (observe, add, audit); close out with an explicit Slop audit line.
6. Keep the database self-updating: new structured signals and audit events flow through the Stop hook autoupdate/promote loop.

## Required output format

Return a concise report with these sections unless the user requested a concrete file or code diff:

1. **Scope interpreted** — what is in and out.
2. **Findings / decisions** — ordered by production risk, not by discovery order.
3. **Recommended actions** — owner-ready tasks with priority and rationale.
4. **Verification evidence** — tests, scans, contracts, telemetry, commands, or review steps required.
5. **Residual risk / assumptions** — what remains uncertain and how to resolve it.
6. **Hand-offs** — other capabilities that should review the work.
## Verification gates
- Every design decision has an explicit verdict: pass or a named slop signal.
- Every named hit is fixed in the artifact or has a named blocker and needed decision.
- S+ claims cite concrete evidence, not industry-standard appeals or placeholder copy.
- Observations and new signals are recorded in the database so later audits learn from them.

## Anti-patterns to block
- Do not treat "industry standard", "clean", or "modern" as evidence for a design choice.
- Do not record a known slop hit and ship it anyway.
- Do not fork or hand-edit consumer snapshots; update the canonical database and resync.
- Do not use placeholder copy, generic gradients, centered hero templates, or unverified metrics.

## Hand-off rules
- Hand off to the orchestrator when a request spans more than three production layers or has unclear risk ownership.
- Consider `prodhardening.frontend_experience` when its layer is implicated by the findings.
- Consider `prodhardening.spec_driven_delivery` when its layer is implicated by the findings.
- Consider `prodhardening.ai_agent_rag_governance` when its layer is implicated by the findings.

## Examples
**Prompt:** “Audit this landing page and my design decisions for AI slop.”

**Expected handling:** Collect the decisions, query the Slop Signals Database for ui/language/product signals, fix every hit in the page and copy, record observations, and report decisions audited/revised/signals.

**Prompt:** “Review this PR for low-effort defaults.”

**Expected handling:** Audit naming, defaults, fallback behavior, copy, docs, and tests against relevant categories; replace weak defaults and leave a Slop audit line.

## References to load on demand
- `../../slop-signals/signals.json` — the fleet Slop Signals Database snapshot (200+ signals) backing every audit.
- `../../MANIFEST.yaml` — capability routing metadata.
- Run `slop-signals search <topic>` or `slop-signals list --category <category>` when the CLI is installed; otherwise read the snapshot directly.

## Completion definition
The work is complete only when every decision has a verdict, every hit is fixed or explicitly blocked, observations are recorded, and the Slop audit line is present. Never claim S+ while a known hit remains unfixed.
