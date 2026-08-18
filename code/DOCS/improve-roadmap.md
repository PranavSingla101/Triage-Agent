# Improvement Roadmap

**Project:** Multi-Domain Support Triage Agent
**Source:** `code/DOCS/suggested-improvements.md`
**Baseline:** Current eight-node linear pipeline (`Parse → Safety → Classify → Rewrite → Retrieve → Decide → Generate → Validate`)
**Goal:** Make routing explicit, give each state field one owner, separate action planning from execution, and verify responses before finalizing.

---

## Phase Overview

| Phase | Name | Priority | Est. Time | Status |
|---|---|---|---|---|
| 0 | Observability with LangSmith | Do first | 1–2 days | Not started |
| 1 | Safety & Correctness Fixes | P0 | 2–3 days | Not started |
| 2 | Structural Redesign | P1 | 4–6 days | Not started |
| 3 | Evaluation & Quality | P2 | 3–5 days | Not started |
| 4 | Operations & Scale | P3 | 3–4 days | Not started |

Each phase is independently shippable. **Phase 0 goes first** — it makes every later change measurable instead of speculative. P0 (Phase 1) must land before the agent is treated as production-ready; later phases build on the structural work in Phase 2.

---

## Phase 0 — Observability with LangSmith (do this first)

> **Why first:** We define target metrics (classification ≥90% F1, Recall@5 ≥90%, grounding ≥95%,
> etc.) but currently cannot *measure* them per ticket. Before tuning models, thresholds, or
> retrieval, we must see **why** the agent answered, **why** it escalated, **which** KB chunk drove
> the answer, and **which** node failed. Without traces, every improvement is guesswork. This is the
> highest-ROI change: it makes every later phase measurable instead of speculative.

**Goal:** Every ticket emits a complete, inspectable trace across all nodes, viewable in LangSmith
and exportable for offline evaluation. No behavior changes — pure instrumentation.

### 0A. Provision & auto-trace

- [ ] **0.1** Create a LangSmith project (e.g. `triage-agent`); add env vars to `.env.example` and `.env`: `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT=triage-agent`, `LANGSMITH_ENDPOINT` (if self-hosted); confirm `langsmith` is in `requirements.txt`
- [ ] **0.2** Enable automatic LangGraph tracing — runnables auto-export to LangSmith when tracing env vars are set; confirm the 8 nodes (`parse`, `safety`, `classify`, `rewrite`, `retrieve`, `decide`, `generate`, `validate`) each appear as a distinct child span under one parent run per ticket
- [ ] **0.3** Correlation & metadata: attach a stable `ticket_id` (not the row index); tag each run with `product_area`, `request_type`, `risk_level`, `status`, `is_adversarial`, `pii_detected` so traces can be sliced (e.g. "all escalated Visa fraud tickets")

### 0B. Answer the four questions

- [ ] **0.4** **Why answer / escalate?** → log `decision`, `escalation_reason`, `should_escalate`, and the rule that fired
- [ ] **0.5** **Which KB chunk caused the answer?** → log retrieved chunk IDs + scores + source paths, and mark which chunks were actually cited in the response
- [ ] **0.6** **Which node failed?** → capture per-node errors as run-level errors (LangSmith marks the failing span red) with a standard error record (stage, category, retryable, safe_message)

### 0C. Structured per-node fields (maps to `TicketState`)

- [ ] **0.7** Record per node:

  ```text
  Parser     → input_size, turns_count, parse_error, latest_user_message_len
  Safety     → pii_detected, pii_types, injection_detected, risk_level, obfuscation_flags
  Classifier → product_area, request_type, classification_confidence, language
  Rewriter   → search_query, used_fallback (bool)
  Retriever  → query, chunks:[{id, source_path, bm25, vector, fused, rerank}],
               retrieval_score, recall_hit, backend_health
  Decider    → decision, escalation_reason, requires_tool, suggested_tool
  Generator  → path (template|reply|escalation), tokens_in, tokens_out, latency, grounding_score
  Verifier   → grounded (bool), unsupported_claims, verification_passed
  ```

- [ ] **0.8** Cost & performance: verify LangSmith captures token usage + latency per LLM span for the OpenAI (classify/generate) and Gemini (rewrite) calls; add estimated cost per ticket as run metadata; make per-node latency attributable against the <3-min budget

### 0D. Local export & viewers

- [ ] **0.9** Emit the same structured trace as JSON lines to `traces.txt` (offline/no-network fallback), PII stripped — flags and types only:

  ```json
  {
    "ticket_id": 123,
    "classification": { "product": "Claude", "confidence": 0.93 },
    "retrieval": { "query": "refund policy",
                   "chunks": [ { "id": "kb_42", "score": 0.87 } ] },
    "decision": "reply",
    "generation": { "tokens": 500, "latency": 4.2 }
  }
  ```

- [ ] **0.10** Add a `--trace <ticket_id>` CLI mode (or a small viewer over `traces.txt`) rendering the tree form below, so a reviewer can read one ticket top to bottom without the UI:

  ```text
  Ticket #123
  Parser     ├── input: conversation JSON   └── output: TicketState
  Safety     ├── pii_detected=False         └── injection_detected=False
  Classifier ├── product=Claude  request=billing  confidence=0.91
  Retriever  ├── query="refund policy"
             │     - refund_policy.md  score 0.87
             │     - billing.md        score 0.71
             └── recall_hit=True
  Generator  ├── tokens=350  └── response generated
  Verifier   └── grounded=True
  ```

### 0E. Evaluation hookup & privacy

- [ ] **0.11** Register a LangSmith Dataset from the golden ticket set (bridges to Phase 3); define evaluators for product F1, Recall@5, grounding %, escalation precision/recall, PII-leakage (must be 0); run experiments so metric deltas are visible per change/commit
- [ ] **0.12** Never send raw PII, credentials, or full card numbers to LangSmith — sanitize before span inputs are recorded (or disable input logging on the safety node's raw text); confirm sanitized text, not original, is what gets traced downstream of Safety

**Exit criteria:** Every ticket produces one parent LangSmith run with a child span per node; each trace answers *why answer / why escalate / which chunk / which node failed*; token cost and per-node latency are recorded; the same trace exists as JSON lines in `traces.txt`; `--trace <ticket_id>` renders the tree view; a golden-set experiment reports the Section 2 metrics; and no raw PII appears in any trace.

**Learning goals:** structured logging, LangGraph state/run inspection, LangSmith datasets & evaluators, building an evaluation pipeline.

---

## Phase 1 — Safety & Correctness (P0)

**Goal:** Close the correctness and safety gaps that make the current prototype unsafe to run against real tickets. No graph restructuring yet — these are targeted fixes to existing nodes.

### 1A. Parser as untrusted-input boundary

- [ ] **1.1** Allow only `user` and `assistant` roles; reject imported `system`, `developer`, `tool`, and unknown roles
- [ ] **1.2** Add limits: max raw payload size, max turns, max size per message
- [ ] **1.3** Preserve original payload separately from normalized conversation
- [ ] **1.4** Distinguish complete parsing (`valid`) from best-effort recovery (`recovered`) from `invalid`
- [ ] **1.5** Validate that at least one meaningful user message exists
- [ ] **1.6** Route completely invalid input directly to a safe terminal response

### 1B. Action safety

- [ ] **1.7** Rename `actions_taken` → `proposed_actions` everywhere (no external system executes these yet)
- [ ] **1.8** Require explicit action intent + complete parameters before proposing any action
- [ ] **1.9** For refunds: require explicit refund intent, supported product, exact transaction ID, valid amount, eligibility, verified identity
- [ ] **1.10** For account locks: require explicit compromise/fraud intent, usable account ID, correct product capability
- [ ] **1.11** Stop inferring destructive/financial actions from an isolated amount or keyword

### 1C. Retrieval index correctness

- [ ] **1.12** Delete chunks belonging to removed files
- [ ] **1.13** Delete old trailing chunks after a file becomes shorter
- [ ] **1.14** Rebuild BM25 from the complete current corpus; remove deleted files from the manifest
- [ ] **1.15** Build indexes atomically before replacing active indexes
- [ ] **1.16** Add embedding model, tokenizer, chunk settings, and schema version to the manifest

### 1D. Failure handling

- [ ] **1.17** Treat empty or failed generation as mandatory escalation — never mark a failed generation as a successful reply
- [ ] **1.18** Add per-ticket exception isolation in batch mode (one bad ticket must not kill the run)
- [ ] **1.19** Add explicit provider timeouts and bounded retries for transient failures only

**Exit criteria:** Untrusted roles rejected; no proposed action described as executed; stale chunks removed on reindex; every generation failure escalates; batch survives a single-ticket exception.

---

## Phase 2 — Structural Redesign (P1)

**Goal:** Make routing explicit in the graph, establish one owner per state field, and split conflated nodes. This is the core of the redesign.

### 2A. Shared state & ownership

- [ ] **2.1** Introduce a single shared state factory used by both batch and chat
- [ ] **2.2** Restructure `TicketState` into nested sections: `input`, `conversation`, `safety`, `triage`, `retrieval`, `decision`, `action_execution`, `generation`, `verification`, `output`, `errors`, `telemetry`
- [ ] **2.3** Assign exactly one owner per section (see ownership table below)
- [ ] **2.4** Nodes return only their updates instead of copying the entire state
- [ ] **2.5** Replace unconstrained strings with enums; store raw/sanitized text and provider-errors/model-uncertainty separately

| State section | Owner |
|---|---|
| `input` | Entry-point adapter |
| `conversation` | Parse |
| `safety` | Safety guard |
| `triage` | Triage |
| `retrieval` | Retrieve |
| `decision` | Policy decision |
| `action_execution` | Action executor |
| `generation` | Template or answer generator |
| `verification` | Response verifier |
| `output` | Finalizer |
| `errors` | Any stage (standard error record) |
| `telemetry` | Graph instrumentation |

### 2B. Explicit graph routing

- [ ] **2.6** Add conditional edges after Parse, Safety, Triage, Retrieval, Policy decision, and Verification
- [ ] **2.7** Add explicit terminal nodes: invalid input, out-of-scope, safety escalation, no KB coverage, provider/internal failure, successful response
- [ ] **2.8** Add a graph-level error path classifying failures (retryable / non-retryable provider, invalid input, internal, unhealthy backend) with a standard error record

### 2C. Turn Classify into Triage

- [ ] **2.9** Expand output to full routing signals: primary/secondary product, intent, `needs_retrieval`, `requested_action`, required/missing entities, language, uncertainty
- [ ] **2.10** Distinguish classifier API failure from legitimate low confidence; handle empty structured responses
- [ ] **2.11** Route invalid and out-of-scope tickets immediately after triage

### 2D. Make Retrieve a pure evidence node

- [ ] **2.12** Remove `should_escalate` / `escalation_reason` / policy outcome from Retrieve
- [ ] **2.13** Emit candidate chunks, stable chunk IDs, per-chunk BM25/vector/fusion/rerank scores, coverage diagnostics, backend health, query variants
- [ ] **2.14** Replace single-max coverage signal with a composite (mean top-3, BM25/vector agreement, distinct sources, entity coverage, backend health)

### 2E. Make Decide the single policy owner

- [ ] **2.15** Decide is the only node that selects the business outcome: `answer | ask_clarification | execute_action | escalate | reject`
- [ ] **2.16** Emit typed decision fields (outcome, reason, priority, department, proposed_actions, missing_information, authorization/evidence requirements)
- [ ] **2.17** Replace pipe-separated tool chains with typed action plans
- [ ] **2.18** Externalize only operational values (refund limit, department map, priority map, product capabilities); keep deterministic policy code

### 2F. Split Generate

- [ ] **2.19** Template responder (no LLM) for out-of-scope, invalid, safety rejection, escalation, failure
- [ ] **2.20** Action executor: validate params → check capability → check authorization → verify identity → confirm → execute → record result
- [ ] **2.21** Keep separate fields: `proposed_actions`, `approved_actions`, `executed_actions`, `action_results`
- [ ] **2.22** Answer generator receives only sanitized request, approved context, selected evidence, real tool results, language, policy constraints; use provider-native structured output

### 2G. Split Validate into Verify + Finalize

- [ ] **2.23** Response verifier (runs before acceptance): non-empty, follows policy, claims supported by cited evidence, no leaked prompt/PII, correct language
- [ ] **2.24** Finalizer only: map enums, validate schema, normalize values, serialize, produce final CSV/API object — no new business decisions

### 2H. Replace weighted confidence with gates

- [ ] **2.25** Require all applicable independent gates to pass before an automated reply (input, safety, classification, retrieval, policy, generation, claims, action, verification)
- [ ] **2.26** Keep aggregate confidence for analytics only — never let it override a failed mandatory gate; record which gate caused escalation

**Exit criteria:** Behavior is readable from the graph definition; each final field has one writer; templates/generation/execution/verification/finalization are separate nodes; a failed gate always blocks an automated reply.

---

## Phase 3 — Evaluation & Quality (P2)

**Goal:** Back every threshold with a versioned golden dataset and measure changes instead of guessing.

- [ ] **3.1** Build a labeled golden ticket dataset (versioned)
- [ ] **3.2** Add per-stage eval: parse (valid/recovery/false-recovery), safety (PII & injection P/R), triage (macro F1, calibration), retrieval (Recall@1/@5, MRR, no-answer), policy (escalation P/R), generation (correctness, language, PII leakage), verification (unsupported-claim P/R)
- [ ] **3.3** Add end-to-end metrics: automated resolution rate, correct resolution rate, escalation rate, unsafe-action rate, latency percentiles, cost per ticket
- [ ] **3.4** Calibrate classification, retrieval, and verification thresholds on labeled data
- [ ] **3.5** Compare deterministic query construction vs. Gemini rewriting; keep rewrite only if Recall@5 / answer accuracy improve enough to justify latency+cost
- [ ] **3.6** Make query rewriting conditional (deterministic first, LLM rewrite only when initial search is weak)
- [ ] **3.7** Add entailment-based response verification (cited evidence must entail, not merely resemble)
- [ ] **3.8** Add one verification-guided regeneration attempt before escalation
- [ ] **3.9** Add unit + integration + regression tests; every mishandled production ticket becomes a permanent golden example

**Exit criteria:** Every threshold is justified by a metric on the golden set; rewriting is conditional; verification uses entailment with one correction attempt.

---

## Phase 4 — Operations & Scale (P3)

**Goal:** Make the agent observable, testable in CI, and reliable at scale.

### 4A. Observability

- [ ] **4.1** Trace every ticket with a stable correlation ID
- [ ] **4.2** Record per node: start/end time, latency, outcome, provider/model, retries, tokens, cost, error category
- [ ] **4.3** Record retrieval, policy/action, and generation/verification detail (see suggested-improvements §Observability)
- [ ] **4.4** Never log secrets, raw credentials, full card numbers, or unnecessary PII

### 4B. Reliability

- [ ] **4.5** Add circuit breaking for repeatedly failing providers
- [ ] **4.6** Add health checks for OpenAI, Gemini, embedding model, Chroma, BM25, and action integrations

### 4C. Batch & chat as interface adapters

- [ ] **4.7** Require/derive a stable ticket ID; persist original ID in output; resume by completed ticket IDs
- [ ] **4.8** Avoid all filesystem writes during dry run; add explicit overwrite/append/resume modes; validate input columns before init; write atomically
- [ ] **4.9** Add bounded batch concurrency (after rate limits are handled)
- [ ] **4.10** Encapsulate each chat session in a session object; store pending clarification questions explicitly and consume the next reply as that answer
- [ ] **4.11** Store product hints as trusted structured state, not synthetic system messages; move startup checks/index init out of module import
- [ ] **4.12** Make batch and chat thin adapters over the same core service + state factory

### 4D. Project hygiene

- [ ] **4.13** Add CI for tests, linting, and type checking
- [ ] **4.14** Package the project properly instead of modifying `sys.path`
- [ ] **4.15** Add deployment configuration

**Exit criteria:** Every ticket is traceable with cost; providers fail safe under circuit breaking; batch and chat share one core service; CI enforces tests/lint/types.

---

## Sequencing

```
Phase 0 (observability) ──► Phase 1 (P0 fixes) ──► Phase 2 (structural redesign)
                                                          │
                                                          ├──► Phase 3 (evaluation & quality)
                                                          │
                                                          └──► Phase 4 (operations & scale)
```

Phase 0 comes first so every subsequent change is measurable. Phase 1 lands on the current node structure. Phase 2 restructures the graph and is the prerequisite for the clean separation that Phases 3 and 4 depend on. Phases 3 and 4 can proceed in parallel once Phase 2 is stable.

---

## Priority Summary

| Priority | Theme | Phase |
|---|---|---|
| Do first | LangSmith tracing per ticket + node, cost/latency capture, JSON + tree trace views, golden-set evaluators, PII-safe traces | 0 |
| P0 | Block untrusted roles, stop calling proposed actions "executed", require intent+auth for actions, fix stale index, escalate generation failures, isolate per-ticket failures | 1 |
| P1 | Conditional routing, single escalation owner, split generation/execution, response verification, separate finalization, nested state + error records | 2 |
| P2 | Evaluation harness, threshold calibration, conditional rewriting, better reranking/answerability, verification-guided regeneration | 3 |
| P3 | Tracing/metrics/cost, CI/packaging/types, batch resume + concurrency, health checks, deployment | 4 |
