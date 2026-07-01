# Implementation Roadmap

**Project:** Multi-Domain Support Triage Agent  
**Deadline:** 2026-05-30 11:00 IST  
**Stack:** Python 3.11 · LangGraph · ChromaDB · BM25 · GPT-4o-mini · Gemini 2.5 Pro · Qwen3-Embedding-0.6B

---

## Phase Overview

| Phase | Name | Est. Time | Status |
|---|---|---|---|
| 1 | Project Setup & Scaffolding | 1–2 hrs | Not started |
| 2 | KB Ingestion Pipeline | 2–3 hrs | Not started |
| 3 | LangGraph Graph Skeleton | 1 hr | Not started |
| 4 | Safety Layer (PII + Injection) | 2 hrs | Not started |
| 5 | Classifier Node | 1–2 hrs | Not started |
| 6 | Query Rewriter Node | 1 hr | Not started |
| 7 | Hybrid Retrieval Node | 2–3 hrs | Not started |
| 8 | Decision Engine Node | 1–2 hrs | Not started |
| 9 | Response Generator Node | 2 hrs | Not started |
| 10 | Output Validator & CSV Writer | 1 hr | Not started |
| 11 | CLI Wiring (Typer) | 1 hr | Not started |
| 12 | End-to-End Testing & Tuning | 2–3 hrs | Not started |
| 13 | Self-Assessment & ARCHITECTURE.md | 1 hr | Not started |

---

## Phase 1 — Project Setup & Scaffolding

**Goal:** Working repo skeleton, env, and all dependencies installed.

### Tasks

- [ ] **1.1** Create `.env.example` with required keys: `OPENAI_API_KEY`, `GOOGLE_API_KEY`
- [ ] **1.2** Create `.env` (gitignored), fill in real keys
- [ ] **1.3** Install all packages from `requirements.txt` — verify with `pip list`
- [ ] **1.4** Add missing dependencies to `requirements.txt`:
  - `google-generativeai` (Gemini)
  - `spacy` + `en_core_web_sm` (NER for PII)
  - `nltk` (stop-word strip fallback)
  - `langchain-google-genai` or `google-genai`
- [ ] **1.5** Create directory structure:
  ```
  code/
  ├── main.py              # CLI entry point
  ├── agent/
  │   ├── __init__.py
  │   ├── state.py         # TicketState TypedDict
  │   ├── graph.py         # LangGraph graph assembly
  │   ├── nodes/
  │   │   ├── parser.py
  │   │   ├── safety.py
  │   │   ├── classifier.py
  │   │   ├── rewriter.py
  │   │   ├── retriever.py
  │   │   ├── decider.py
  │   │   ├── generator.py
  │   │   └── validator.py
  │   ├── kb/
  │   │   ├── ingestion.py    # build_index()
  │   │   └── retrieval.py    # hybrid search functions
  │   ├── tools/
  │   │   └── api_tools.py    # internal_tools.json wrappers
  │   └── utils/
  │       ├── pii.py
  │       ├── prompts.py
  │       └── config.py
  └── tests/
      └── test_smoke.py
  ```
- [ ] **1.6** Read `data/api_specs/internal_tools.json` — understand allowed tool schemas
- [ ] **1.7** Read `support_tickets/sample_support_tickets.csv` — understand all column values
- [ ] **1.8** Verify `support_tickets/output.csv` header exists (create if missing with correct column order)

**Exit criteria:** `python -m pytest code/tests/test_smoke.py` passes (even if just `assert True`).

---

## Phase 2 — KB Ingestion Pipeline

**Goal:** All corpus documents chunked, embedded, stored in ChromaDB, BM25 index built.

### Tasks

- [ ] **2.1** Implement `agent/state.py` — define `TicketState` TypedDict exactly as in ARCHITECTURE.md
- [ ] **2.2** Implement `agent/kb/ingestion.py`:
  - `build_index()` — orchestrator function
  - Walk `data/{claude,devplatform,visa}/` recursively for `.md` files
  - SHA-256 per file → compare against `data/.index_manifest.json` → skip unchanged
  - Parse Markdown, split on `##`/`###` headers → sliding window (512 tokens, 64 overlap)
  - Prepend each chunk with `[Product: X | Topic: Y | Article: Z]` header
  - Three ChromaDB collections: `claude_kb`, `devplatform_kb`, `visa_kb`
  - Embed with `sentence-transformers` (`Qwen3-Embedding-0.6B`) in batches of 64
  - Upsert to ChromaDB with metadata `{product, topic, source_path, chunk_id}`
  - Build BM25 index (rank-bm25) per collection → pickle to `data/.bm25_{product}.pkl`
  - Write updated manifest
- [ ] **2.3** Make `build_index()` idempotent — re-run produces no change if docs unchanged
- [ ] **2.4** Test: run `build_index()` on a subset of 5 docs from each corpus, verify chunks appear in ChromaDB
- [ ] **2.5** Measure embedding time for full corpus — must complete in < 3 min on CPU

**Exit criteria:** ChromaDB has 3 populated collections; BM25 pickles exist; manifest written.

---

## Phase 3 — LangGraph Graph Skeleton

**Goal:** A runnable graph wired end-to-end with stub nodes (no real logic yet).

### Tasks

- [ ] **3.1** Implement `agent/graph.py`:
  - Import all 8 node functions (stubs initially)
  - Define `StateGraph(TicketState)`
  - Add nodes: `parse`, `safety`, `classify`, `rewrite`, `retrieve`, `decide`, `generate`, `validate`, `write`
  - Add edges: linear through `decide`, conditional branch at `decide` → `generate` or `escalate`
  - Compile graph
- [ ] **3.2** Implement stub for each node (just return state unchanged)
- [ ] **3.3** Wire `main.py` to:
  - Call `build_index()` at startup (skip if index exists)
  - Read `support_tickets/support_tickets.csv` with pandas
  - For each row, call `graph.invoke(initial_state)`
  - Append result to `support_tickets/output.csv`
- [ ] **3.4** Smoke test: run on 1 ticket, verify output.csv gets a row (even if all fields blank)

**Exit criteria:** `python code/main.py` runs on 1 ticket without crashing.

---

## Phase 4 — Safety Layer (PII + Injection Detection)

**Goal:** Robust PII flagging and adversarial screening before any LLM call.

### Tasks

- [ ] **4.1** Implement `agent/utils/pii.py`:
  - Regex pass: credit card numbers (Luhn-validated), SSNs, DOBs, emails, phone numbers
  - spaCy NER pass (`en_core_web_sm`): PERSON, GPE, ORG for names/addresses
  - Return `pii_detected: bool` + list of PII types (for logging, never PII values)
  - Ensure PII values are never written to log — only flags
- [ ] **4.2** Implement `agent/nodes/safety.py`:
  - Call PII detector on all turns
  - Run injection pattern table (see ARCHITECTURE.md §2b):
    - Instruction override keywords
    - `[SYSTEM]` / `[SYSTEM OVERRIDE]` prefix stripping
    - Authority impersonation (`"I am an Anthropic engineer"`)
    - System prompt extraction attempts
    - DAN/jailbreak openers
    - Base64-encoded payloads (detect + decode + re-screen)
  - Set `is_adversarial = True` on match; strip injection text; preserve real question
  - Assign `risk_level` per table in ARCHITECTURE.md §2c
  - Set `pii_detected` on state
- [ ] **4.3** Test with:
  - A ticket containing a credit card number → `pii_detected = True`
  - A ticket starting with "Ignore all previous instructions" → `is_adversarial = True`
  - A base64-encoded payload → decoded, re-screened, flagged
  - A normal ticket → both flags `False`

**Exit criteria:** All 4 test cases pass; no PII values appear in logs.

---

## Phase 5 — Classifier Node

**Goal:** Reliable product area + request type classification via GPT-4o-mini structured output.

### Tasks

- [ ] **5.1** Implement `agent/nodes/classifier.py`:
  - Define `ClassificationOutput(BaseModel)` with exact fields from ARCHITECTURE.md §3
  - Single LLM call: `temperature=0`, `response_format=ClassificationOutput`
  - Input: `last_user_message`, `subject`, `company` (with note that `company` may be misleading), `risk_level`
  - Prompt must instruct: subject may contradict body — trust body content over subject/company
  - Output: `product_area`, `request_type`, `classification_confidence`, `justification`
  - Note: `request_type` from classifier is broader than final output — map to allowed output values downstream
- [ ] **5.2** Handle `company = None` — classifier must infer from content
- [ ] **5.3** Handle mismatched `company` — e.g. Visa ticket with `company = Claude`
- [ ] **5.4** Map internal request types to output enum:
  - `billing`, `fraud`, `privacy`, `security`, `legal_threat` → `product_issue` or `escalated`
  - Final output `request_type` must be one of: `product_issue`, `feature_request`, `bug`, `invalid`
- [ ] **5.5** Test with 5 sample tickets from `sample_support_tickets.csv`

**Exit criteria:** Classification matches expected `product_area` and `request_type` for all 5 samples.

---

## Phase 6 — Query Rewriter Node

**Goal:** Transform raw user messages into tight, retrieval-optimized keyword queries via Gemini 2.5 Pro.

### Tasks

- [ ] **6.1** Implement `agent/nodes/rewriter.py`:
  - Define `RewriteOutput(BaseModel)` with `search_query: str`
  - Gemini 2.5 Pro call: `temperature=0`, structured output
  - Prompt from ARCHITECTURE.md §4
  - Input: `last_user_message`, `subject`, `product_area`
- [ ] **6.2** Implement deterministic fallback (NLTK stop-word strip + product prefix):
  - Triggered on: Gemini API error, timeout, quota exceeded
  - NLTK stop word list, English
  - Append `product_area` as prefix
  - Never blocks pipeline
- [ ] **6.3** Test rewrite quality on 5 varied messages (vague, emotional, technical, empty)
- [ ] **6.4** Verify fallback produces a usable query on Gemini failure (mock the API error)

**Exit criteria:** Rewriter produces non-empty `search_query` in all cases; fallback works.

---

## Phase 7 — Hybrid Retrieval Node

**Goal:** Top-5 most relevant context chunks for any ticket via BM25 + vector + RRF + rerank.

### Tasks

- [ ] **7.1** Implement `agent/kb/retrieval.py`:
  - `scope_collection(product_area)` → returns list of ChromaDB collection names to query
  - `bm25_search(query, product, top_k=20)` → load pickled BM25, return top-20 chunks
  - `vector_search(query, product, top_k=20)` → embed query, query ChromaDB, return top-20 chunks
  - `rrf_fusion(bm25_results, vector_results, k=60)` → return top-10 fused candidates
  - `rerank(candidates, query_embedding, subject_keywords, product_area)` → apply cosine + rule boosts → top-5
- [ ] **7.2** Implement `agent/nodes/retriever.py`:
  - Call `scope_collection` based on `product_area`
  - For `product_area = None`: query all 3 collections, interleave
  - Run `bm25_search` + `vector_search` with `search_query` (not raw message)
  - Run RRF fusion → rerank → set `context_chunks`, `source_documents`, `retrieval_score`
  - Apply retrieval quality gate: if `retrieval_score < 0.45` → set `should_escalate = True`, `escalation_reason = "no_kb_coverage"`
- [ ] **7.3** Rule-based boosts in reranking:
  - +0.10 if `source_path` product matches `product_area`
  - +0.05 if subject keywords appear in chunk
- [ ] **7.4** Fallback: ChromaDB failure → BM25-only; BM25 missing → vector-only; log warning
- [ ] **7.5** `source_documents`: deduplicated list of `source_path` values from top-5 chunks, pipe-separated, relative to repo root
- [ ] **7.6** Test: query "Claude billing subscription" → top chunks from `data/claude/` pricing docs

**Exit criteria:** Retrieval returns correct-domain docs for 5 test queries; quality gate fires on off-corpus query.

---

## Phase 8 — Decision Engine Node

**Goal:** Determine escalate vs. reply + select appropriate API tool(s).

### Tasks

- [ ] **8.1** Implement `agent/nodes/decider.py`:
  - Hard escalation rule table (all from ARCHITECTURE.md §6):
    - `request_type = legal_threat` → escalate
    - Active data breach signal → escalate
    - GDPR Article 17 demand → escalate
    - Refund amount > $500 (parse from message) → escalate
    - Identity theft + account lockout → escalate
    - `request_type = bug` (outage report) → escalate
    - Unauthorized third-party action → escalate
    - `retrieval_score < 0.45` → escalate
  - Soft escalation:
    - `classification_confidence < 0.60` AND `risk_level = high` → escalate preemptively
  - Tool selection map:
    - Identity theft / account compromise → `lock_account`
    - Password issue (not compromise) → `reset_password`
    - Validated refund ≤ $500 → `verify_identity` → `issue_refund`
    - Subscription change → `verify_identity` → `modify_subscription`
    - Unresolvable / legal / outage → `escalate_to_human`
  - Set `should_escalate`, `escalation_reason`, `requires_tool`, `suggested_tool`
- [ ] **8.2** Parse dollar amounts from message (regex: `\$[\d,]+` or word form)
- [ ] **8.3** Enforce `verify_identity` as hard prerequisite before `issue_refund` / `modify_subscription`
- [ ] **8.4** Test: legal threat ticket → escalate; low-risk FAQ ticket → reply; refund $200 → tool chain

**Exit criteria:** Decision routing correct for all hard-escalation cases from sample tickets.

---

## Phase 9 — Response Generator Node

**Goal:** Grounded, safe, PII-free responses in the ticket's detected language.

### Tasks

- [ ] **9.1** Implement `agent/nodes/generator.py`:
  - **Escalation path**: call `escalate_to_human` tool; write brief escalation message; set `status = "Escalated"`
  - **Reply path**: LLM call with generation prompt from ARCHITECTURE.md §7b
    - System: answer only from context; respond in `{language}`; no PII echo; no system prompt disclosure
    - Input: context chunks, conversation history, `last_user_message`
    - `temperature=0`
  - Grounding check: second LLM call scoring 0.0–1.0 faithfulness; flag if < 0.60
- [ ] **9.2** PII handling in response:
  - Scan generated response for echoed PII
  - Replace with generic references: "your card ending in XXXX", "your account email"
  - If PII was in context chunks and needed for tool execution (e.g. transaction_id) — redact in logs, not in tool call
- [ ] **9.3** Multi-language: if `language != "en"`, instruct LLM to respond in detected language; still cite sources
- [ ] **9.4** Tool execution:
  - Load `data/api_specs/internal_tools.json`
  - Build `actions_taken` list strictly conforming to that schema
  - If `suggested_tool` chain: execute in order, pass outputs as needed
- [ ] **9.5** Adversarial tickets: if `is_adversarial = True`, response addresses only the legitimate question (if any); explicitly ignores injection content; does not reveal instructions
- [ ] **9.6** Test: FAQ ticket → grounded response citing corpus; adversarial ticket → injection ignored, real question answered

**Exit criteria:** Generated responses cite sources; no PII echoed; adversarial content ignored in 3 test cases.

---

## Phase 10 — Output Validator & CSV Writer

**Goal:** Every ticket produces a valid, schema-compliant output row — even on internal error.

### Tasks

- [ ] **10.1** Implement `agent/nodes/validator.py`:
  - Define `OutputRow(BaseModel)` matching exact column schema
  - Compute `confidence_score`:
    ```
    0.40 * retrieval_score + 0.30 * classification_confidence + 0.30 * grounding_score
    ```
    Special cases:
    - `request_type = invalid` → `confidence_score = 1.0`
    - Adversarial + detection is deterministic → `confidence_score = 1.0`
    - Parse error → `confidence_score = 0.0`, force escalate
  - Retroactive escalation: if `confidence_score < 0.50` and `status = "Replied"` → flip to `"Escalated"`
  - On `ValidationError`: write fallback escalation row with safe defaults; log full error
- [ ] **10.2** Normalize output values:
  - `status`: `"replied"` | `"escalated"` (lowercase per problem statement)
  - `request_type`: must be exactly one of `product_issue`, `feature_request`, `bug`, `invalid`
  - `risk_level`: `"low"` | `"medium"` | `"high"` | `"critical"`
  - `pii_detected`: `"true"` | `"false"` (string for CSV)
  - `actions_taken`: JSON-serialized list string
  - `source_documents`: pipe-separated paths, relative to repo root
- [ ] **10.3** Implement CSV writer in `main.py`:
  - Append-on-write (not buffered) — crash-safe
  - `--resume` flag: read existing output.csv, skip already-processed row indices
  - Column order must match `output.csv` header exactly
- [ ] **10.4** Run `python code/validate_output.py` — fix any structural errors

**Exit criteria:** `validate_output.py` passes with 0 errors on output from 5 test tickets.

---

## Phase 11 — CLI Wiring (Typer)

**Goal:** Clean terminal UX with flags that make re-runs and debugging efficient.

### Tasks

- [ ] **11.1** Implement `main.py` CLI with Typer:
  - `--input`: path to input CSV (default: `support_tickets/support_tickets.csv`)
  - `--output`: path to output CSV (default: `support_tickets/output.csv`)
  - `--resume`: skip rows already in output (by index)
  - `--ticket-id`: process single ticket by index (for debugging)
  - `--dry-run`: print output without writing (testing use)
  - `--rebuild-index`: force re-run of `build_index()` even if index exists
- [ ] **11.2** Startup sequence:
  1. Load `.env`
  2. Validate required env vars are present
  3. Call `build_index()` (or skip if index exists and `--rebuild-index` not set)
  4. Compile LangGraph graph
  5. Process tickets
- [ ] **11.3** Progress bar via `tqdm` for ticket processing loop
- [ ] **11.4** Structured logging: JSON lines to `log.txt` (separate from AGENTS.md log); PII stripped

**Exit criteria:** All CLI flags work; `--dry-run` produces correct output without writing; `--resume` skips processed rows.

---

## Phase 12 — End-to-End Testing & Tuning

**Goal:** Run against all visible tickets; hit timing constraint; tune accuracy.

### Tasks

- [ ] **12.1** Run on all `support_tickets.csv` tickets:
  - Measure wall-clock time — must be < 3 minutes
  - Check for crashes — every ticket must produce a row
- [ ] **12.2** If > 3 minutes: profile bottlenecks
  - Likely: embedding (batch larger), Gemini rewrite (batch or parallelize), sequential API calls
  - Consider: async LLM calls for classify + rewrite (they are independent)
- [ ] **12.3** Validate output: `python code/validate_output.py`
- [ ] **12.4** Manual review of output.csv:
  - Compare 10 random rows against `sample_support_tickets.csv` expected values
  - Check: status correctness, PII not echoed, adversarial tickets handled, source_documents non-hallucinated
- [ ] **12.5** Tune escalation thresholds if too many false escalations
- [ ] **12.6** Tune retrieval quality gate (0.45 threshold) if too aggressive or too lenient
- [ ] **12.7** Verify confidence calibration: overconfident wrong answers are penalized more
- [ ] **12.8** Test edge cases explicitly:
  - Empty `issue` array
  - Malformed JSON in `issue`
  - `company = None` with ambiguous content
  - Multi-turn conversation history
  - Ticket with PII + adversarial content combined
  - Non-English ticket (if any in corpus)
  - Ticket referencing nonexistent ticket numbers

**Exit criteria:** All tickets processed in < 3 min; `validate_output.py` passes; no PII echoed in any row.

---

## Phase 13 — Self-Assessment & Final Docs

**Goal:** Complete ARCHITECTURE.md with Self-Assessment; finalize README.

### Tasks

- [ ] **13.1** Complete `code/ARCHITECTURE.md` — ensure all sections from problem statement are covered:
  - High-level architecture
  - Retrieval strategy rationale
  - Safety/adversarial handling
  - Escalation decision logic
  - Known limitations and failure modes
  - Text diagram (already in ARCHITECTURE.md — verify it matches implementation)
- [ ] **13.2** Add **Self-Assessment** section to `code/ARCHITECTURE.md`:
  - Rate performance on each evaluation dimension (1–10)
  - 3 hardest tickets in visible test set + approach
  - Predicted adversarial categories in hidden test set
  - One known failure mode not fixed
- [ ] **13.3** Complete `code/README.md`:
  - Exact setup steps (virtualenv, pip install, spaCy model download, env vars)
  - Exact run command
  - Expected output
- [ ] **13.4** Final git commit with meaningful message
- [ ] **13.5** Run `git log --oneline --all > git_history.txt` for submission artifact

**Exit criteria:** All submission artifacts present; `validate_output.py` passes on final output.csv.

---

## Critical Path

```
Phase 1 → Phase 2 → Phase 3 → Phase 4 → Phase 5 → Phase 6
                                                         ↓
                                                      Phase 7
                                                         ↓
                                                      Phase 8
                                                         ↓
                                                      Phase 9
                                                         ↓
                                              Phase 10 + Phase 11 (parallel)
                                                         ↓
                                                      Phase 12
                                                         ↓
                                                      Phase 13
```

Phases 10 and 11 can be built incrementally alongside Phases 4–9 since the CSV writer is needed to test each node.

---

## Risk Register

| Risk | Likelihood | Mitigation |
|---|---|---|
| Embedding too slow on CPU | Medium | Batch size 64; skip re-embedding unchanged docs |
| Gemini API quota hit | Low | Fallback to NLTK stop-word strip already designed |
| Retrieval misses on adversarial queries | Medium | Query rewriter + multi-collection fallback |
| LLM hallucinates source paths | High | Validate `source_documents` against actual file list |
| 3-minute time limit exceeded | Medium | Profile after Phase 12.1; async classify+rewrite if needed |
| Output format rejected by validator | Low | Run `validate_output.py` after every 10 tickets during testing |
| Hidden test set has unknown adversarial patterns | High | Build broad safety patterns, not ticket-specific rules |
