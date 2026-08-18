# Project Overview — Multi-Domain Support Triage Agent

**Status:** Prototype → hardening toward production
**Owner:** Pranav Singla
**Scope:** Automated triage, grounding, and routing of inbound support tickets across three products

---

## 1. Mission

Take an inbound support ticket (a JSON conversation thread) and, without a human in the loop
for the common case, decide what it is, answer it from verified knowledge, or route it to the
right team — safely, cheaply, and traceably. The system replaces first-line manual triage and
drafts grounded first responses, escalating only when it cannot answer with confidence.

Every ticket must produce a valid, schema-compliant output row — even on internal failure.

---

## 2. What "good" looks like (target metrics)

These are the outcomes the system is optimized for. Thresholds are calibrated against a
versioned golden dataset (see `improve-roadmap.md` Phase 3), not hand-picked.

| Dimension | Target | Notes |
|---|---|---|
| Product classification accuracy | ≥ 90% macro-F1 | Claude / DevPlatform / Visa / None |
| Request-type classification | ≥ 85% macro-F1 | mapped to output enum |
| Retrieval Recall@5 | ≥ 90% | correct KB chunk in top 5 |
| Grounding / faithfulness | ≥ 95% claims cited | no unsupported factual claims in replies |
| Correct escalation (precision) | ≥ 90% | escalations that were genuinely needed |
| Missed-escalation rate | ≤ 2% | tickets that should have escalated but didn't |
| PII leakage in responses | 0% | zero tolerance |
| Unsafe-action proposal rate | 0% | no action without intent + auth + verified identity |
| Adversarial handling | ≥ 95% caught | injection ignored, real question still answered |
| Automated resolution rate | ≥ 60% | resolved without human, and correctly |
| Latency (full visible set) | < 3 min | wall-clock, CPU embeddings |
| Cost per ticket | tracked & bounded | reported per node |

The guiding principle: **high precision over high coverage.** A wrong confident answer is worse
than an honest escalation.

---

## 3. Scope

**In scope**
- Three product domains: **Claude**, **DevPlatform**, **Visa**
- Ticket parsing, safety screening, classification, hybrid retrieval, escalation decisions,
  grounded reply generation, and schema-validated output
- Batch mode (CSV in → CSV out) and interactive chat mode
- Proposed account/financial actions conforming to `internal_tools.json`

**Out of scope (for now)**
- Executing real external actions — actions are **proposed**, not executed, until integrations exist
- Products outside the three domains → routed as out-of-scope
- Human agent workflow / ticketing-system UI
- Multi-turn autonomous back-and-forth beyond a single clarification round

---

## 4. Core capabilities

1. **Untrusted-input boundary** — parse JSON, isolate the last user message, allow only
   `user`/`assistant` roles, enforce size/turn limits.
2. **Safety screening** — PII detection (regex + Luhn + spaCy NER) and prompt-injection
   detection with Unicode/base64 normalization to defeat obfuscation.
3. **Classification** — product area, request type, language, and calibrated confidence via
   structured LLM output; body content trusted over subject/company.
4. **Hybrid retrieval** — BM25 + vector search fused with Reciprocal Rank Fusion, then reranked
   to top-5 grounded chunks with a composite coverage score.
5. **Policy decisions** — one owner for escalate / answer / clarify / execute-action / reject,
   driven by auditable rules plus externalized operational values (refund limits, dept maps).
6. **Grounded generation** — replies drawn only from retrieved chunks, cited, PII-redacted, in
   the ticket's detected language; deterministic templates for escalation/out-of-scope.
7. **Verification & finalization** — claims checked against evidence before acceptance; schema
   normalization and serialization kept separate from business logic.

---

## 5. Safety & trust guarantees

- **No PII in logs or responses** — only flags are logged, never values.
- **No action without justification** — refunds/locks/subscription changes require explicit
  intent, complete parameters, correct product capability, and verified identity.
- **Proposed ≠ executed** — action records are labeled `proposed_actions` until real integrations
  ship; nothing is ever described as done that wasn't.
- **Fail safe** — empty or failed generation is a mandatory escalation, never a "successful" reply.
- **Adversarial-resistant** — injection content is stripped; only the legitimate question is
  answered; system instructions are never revealed.
- **Grounded-only** — the model answers from retrieved context, not parametric memory; ungrounded
  claims are flagged and can force escalation.

---

## 6. System shape

```
CSV / chat  →  Parse  →  Safety  →  Triage  →  Retrieve  →  Decide
                                                              │
                          ┌───────────────────────────────────┤
                          ▼                                     ▼
                    Generate (grounded reply)           Templates / Escalate
                          │
                          ▼
                    Verify  →  Finalize  →  output row
```

- **Orchestration:** LangGraph `StateGraph` over a shared, typed `TicketState`.
- **Stack:** Python 3.10+, OpenAI (classify + generate), Gemini (query rewrite), local
  `bge-small-en-v1.5` embeddings, ChromaDB (vector), `rank-bm25` (sparse), Pydantic v2 schemas,
  Typer CLI.
- **Roadmap:** moving from a strictly-linear graph to explicit conditional routing with one
  owner per state field (see `improve-roadmap.md`).

---

## 7. Inputs & outputs

**Input:** one ticket per CSV row — a JSON conversation thread plus `subject` and `company`
(treated as untrusted / possibly misleading).

**Output:** one schema-validated row per ticket, with:
`status` (replied/escalated), `product_area`, `request_type`, `risk_level`, `pii_detected`,
`response`, `proposed_actions`, `source_documents`, `confidence_score`, `escalation_reason`.

---

## 8. Non-goals & known limitations

- Not a general-purpose chatbot — it triages and answers support tickets only.
- Confidence is a decision aid, not a guarantee; independent gates (not a single weighted score)
  govern whether an automated reply is allowed.
- Retrieval quality is bounded by KB coverage; off-corpus questions escalate rather than guess.
- Real tool execution, health checks, and CI/observability are roadmap items, not current
  guarantees.

---

## 9. Success definition

The system is production-ready when: untrusted roles are blocked, no proposed action is described
as executed, every generation failure escalates, stale retrieval chunks are removed on reindex,
per-ticket failures are isolated, and all Section 2 metrics are met on the golden dataset.
