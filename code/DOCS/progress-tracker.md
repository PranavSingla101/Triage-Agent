# Progress Tracker

Update this file after every meaningful implementation change.

---

## Current Phase

Phase 1 — **Complete** ✓  
Phase 2 — **Complete** ✓  
Phase 3 — **Complete** ✓  
Phase 4 — **Complete** ✓  
Phase 5 — **Complete** ✓  
Phase 6 — **Complete** ✓  
Phase 7 — **Complete** ✓  
Phase 8 (decider) — **Complete** ✓  
Phase 9 (generator) — **Complete** ✓  
Phase 10 (validator) — **Complete** ✓  
Phase 11 (CLI wiring / logging) — **Complete** ✓  
Phase 12 (deterministic grounding) — **Complete** ✓  
Phase 13 (CLI / chat UX improvements) — **Complete** ✓

## Current Goal

All phases complete. Next step: full batch run and final validation.

---

## Completed

### Phase 1 — Project Setup & Scaffolding

- [x] **1.1** Added missing packages to `requirements.txt` (`google-generativeai`, `spacy==3.7.6`, `nltk==3.9.1`)
- [x] **1.1** Installed all packages into `.venv` (Python 3.11.9)
- [x] **1.1** Downloaded spaCy model: `en_core_web_sm`
- [x] **1.1** Downloaded NLTK stopwords
- [x] **1.2** Created `.env` from `.env.example` — **keys still need filling in**
- [x] **1.3** Created full `code/agent/` directory tree with all `__init__.py` files
- [x] **1.4** `code/agent/state.py` — `TicketState` TypedDict (all fields)
- [x] **1.5** `code/agent/utils/config.py` — all paths, model names, thresholds, column order
- [x] **1.6** `code/agent/tools/api_tools.py` — `build_action()` wrapper, all 6 tools loaded
- [x] **1.7** Confirmed `output.csv` header: 14/14 columns correct (lowercase, matching `validate_output.py`)
- [x] **1.8** `code/main.py` — Typer CLI stub with all 5 flags; env-var validation on startup
- [x] Stub node files created for all 8 nodes (parser, safety, classifier, rewriter, retriever, decider, generator, validator)
- [x] Stub `code/agent/kb/ingestion.py`, `code/agent/kb/retrieval.py`, `code/agent/graph.py`

**Exit checks:**
- [x] `python code/main.py --help` — passes
- [x] All agent imports resolve (state, config, api_tools)
- [x] `validate_output.py` — 14/14 columns correct (row count 0/89 is expected pre-processing)
- [ ] Env vars — `.env` created but keys need filling in manually

---

### Phase 2 — KB Ingestion Pipeline

- [x] **2.1** `pyyaml==6.0.2` added to `requirements.txt` and installed
- [x] **2.2** `parse_document()` handles both YAML-frontmatter and plain Markdown files
- [x] **2.3** `chunk_document()` produces chunks with `[Product | Topic | Article]` header prepended; sliding window on long sections (400 tokens max, 64 overlap)
- [x] **2.4** SHA-256 manifest implemented — second `build_index()` call skips unchanged files
- [x] **2.5** ChromaDB `get_or_create_collection` with `hnsw:space: cosine` for all 3 products
- [x] **2.6** `embed_texts()` uses `BAAI/bge-small-en-v1.5` via `sentence-transformers`, `normalize_embeddings=True`, batch 128
- [x] **2.7** BM25 pickles written to `data/.bm25_cache/bm25_{product}.pkl`
- [x] **2.8** `build_index()` orchestrator implemented; `force=True` deletes and recreates collections
- [x] **2.9** `build_index()` wired into `main.py` startup

**Verified index state:**
- `claude_kb`: 2155 chunks
- `devplatform_kb`: 2715 chunks
- `visa_kb`: 219 chunks
- Total: **5089 chunks** across 790 documents
- Manifest: 790 files tracked (`data/.index_manifest.json`)
- BM25: 3 pickles in `data/.bm25_cache/`
- Build time: ~18 min (first run, CPU only); subsequent runs skip unchanged files

---

## Bug Fixes (post-Data-flow-3 analysis)

### BF-5 — parse_error forces confidence=0.0 on CSV newline artifacts (Critical) ✓
- [x] **BF-5a** `parser.py`: added `_sanitize_json()` — state-machine that escapes bare control characters (`\n`, `\r`, `\t`, `<0x20`) inside JSON string values before `json.loads`; on success sets `parse_error=False` so the weighted confidence is not destroyed
- [x] **BF-5b** `parser.py`: added `_extract_last_content()` regex fallback — if sanitized JSON still fails, extracts the last `"content": "..."` value rather than passing the entire JSON blob as `last_user_message`
- [x] **BF-5c** `validator.py`: removed `parse_error → confidence_score = 0.0` override; the weighted score now speaks for itself regardless of parse path taken
- **Root cause:** CSV `Issue` fields contain real `0x0A` newlines inside JSON strings; `json.loads` rejects them as invalid control characters; the validator then zeroed the confidence causing false retroactive escalation
- **Verified:** Ticket #1 now: `status="replied"`, `confidence_score=0.8749`, `parse_error=False` (sanitizer repaired the JSON)

### BF-6 — Status/Response mismatch on retroactive escalation (High) ✓
- [x] `validator.py`: when retroactive escalation fires, the LLM reply is now replaced with the language-appropriate escalation template and an `escalate_to_human` action is appended to `actions_taken`
- **Root cause:** validator flipped `status` to `"escalated"` but left the full LLM answer in `response` with no `escalate_to_human` action — downstream consumers saw contradictory fields
- **Verified:** Retroactive escalation path now produces consistent `status="escalated"` + canned template + action

### BF-7 — parse_error TypedDict type fragility (Medium) ✓
- [x] `state.py`: changed `parse_error: bool` to `parse_error: Optional[bool]` with clarifying comment; safe-defaults to `False` in `main.py` initial state; `validator.py` already uses `state.get()` so None is treated as falsy
- **Root cause:** TypedDict `bool` annotation would raise at type-check time if the field was absent; `Optional[bool]` + `.get()` pattern is resilient to hypothetical missing-parse scenarios

### BF-8 — vector_search embeds query twice per product (Low) ✓
- [x] `retrieval.py`: `vector_search()` now accepts an optional `query_embedding: list[float] | None = None` parameter; uses pre-computed embedding when provided, falls back to `embed_texts([query])` for standalone callers
- [x] `retriever.py`: `retrieve()` now passes its pre-computed `query_embedding` to every `vector_search()` call in the product loop — eliminating redundant inference
- **Root cause:** `retrieve()` computed the query embedding for `rerank()` but `vector_search()` internally re-ran the same inference; doubled bge-small inference cost per ticket
- **Verified:** Single-product ticket now runs `embed_texts` once; all-three-product scope tickets run it once (not 4×)

---

## Bug Fixes (post-Phase 11)

### BF-1 — gpt-5-mini API incompatibilities (Critical)
- [x] **BF-1a** `temperature=0.0` rejected by gpt-5-mini → removed from `classifier.py` and both `generator.py` calls; removed unused `LLM_TEMPERATURE` import from `classifier.py`; updated `config.py` comment to document constraint
- [x] **BF-1b** `max_tokens` rejected by gpt-5-mini → switched to `max_completion_tokens`; subsequently found `max_completion_tokens` returns empty content → removed token limit params entirely from both generate and grounding calls
- **Root cause:** `gpt-5-mini` only supports default temperature (1) and does not accept `max_tokens`/`max_completion_tokens` parameters
- **Verified:** Ticket 0 now produces `product_area="Claude"`, `status="replied"`, `confidence_score=0.8691`

### BF-2 — RRF fusion drops vector_score for BM25-seen chunks (Medium)
- [x] **BF-2a** `rrf_fusion` stored the BM25 version of a chunk when a chunk appeared in both BM25 and vector results, discarding the `vector_score`; added a separate `vector_scores` dict in `rrf_fusion` (`retrieval.py`) to preserve the best `vector_score` regardless of insertion order
- [x] **BF-2b** `retrieve()` now computes `retrieval_score = max(vector_scores)` across all top_chunks (not just the top-ranked chunk's fallback), so BM25-ranked-first chunks no longer force RRF score (~0.016) through the 0.45 cosine threshold
- **Root cause:** `chunks_by_id` in `rrf_fusion` kept first-seen (BM25) version; `best.get("vector_score", best["final_score"])` then used RRF score as proxy, always failing the threshold
- **Verified:** `retrieval_score` now reflects true cosine similarity; no false `no_kb_coverage` escalation on ticket 0

### BF-3 — PII false positive on product names and titles (Medium)
- [x] Added `_KNOWN_NON_PERSONS` exclusion set to `pii.py`: product names (`claude`, `visa`, `devplatform`, `anthropic`, etc.) and role titles (`admin`) are no longer flagged as PERSON
- [x] Added single-token PERSON guard: spaCy PERSON entities with no whitespace in text are skipped (product names like "Claude" are single-token; real personal names like "John Doe" are multi-token)
- **Root cause:** `en_core_web_sm` NER classifies "Claude" (product name) as PERSON; this inflated `risk_level` to "medium" and set `pii_detected=true` on benign tickets
- **Verified:** Ticket 0 now `pii_detected="false"`, `risk_level="low"`

### BF-4 — escalation summary truncation leaves dangling quote (Low)
- [x] Replaced `safe_subject[:80]` + `f"..."[:120]` pattern in `_escalation_params` (`generator.py`) with prefix/suffix arithmetic that reserves space for the closing quote before truncating the subject
- **Root cause:** `f"Escalated: {reason} — Subject: '{safe_subject}'"[:120]` could truncate mid-subject, leaving a malformed summary with no closing `'`
- **Verified:** Summary string is always well-formed regardless of subject length

---

---

## Bug Fixes (post-evaluation)

### BF-9 — Multi-turn injection bypasses safety scan (Critical) ✓

- [x] **BF-9a** `safety.py`: added a full injection scan over every **prior user turn** in `state["turns"]`, immediately after the existing `last_user_message` scan
- [x] **BF-9b** For each user turn found adversarial: injection categories are merged into the session-level category list; severity is updated to the highest seen across all turns; `is_adversarial` is set `True`; the turn's content is replaced with the pattern-stripped `turn_cleaned` version
- [x] **BF-9c** Assistant turns are passed through unchanged (model-authored, not attacker-controlled)
- [x] **BF-9d** `state["turns"]` is now written back as `sanitized_turns` so the generator's `_build_generation_messages` loop iterates over already-clean content without any change to `generator.py`
- [x] **BF-9e** pinned `google-generativeai==0.8.6` in `requirements.txt` (was `>=0.8.0`; confirmed installed version is 0.8.6)

**Root cause:** `safety.py` scanned only `last_user_message` for injection patterns. `scan_conversation()` in `pii.py` scanned all turns for PII but had no equivalent for adversarial detection. `generator.py:338-340` sends the full `turns` list to the LLM verbatim. An attacker planting `"ignore all previous instructions"` in turn N-2 and a clean message in turn N (the last user message) would have the injection forwarded to the LLM while the safety node saw nothing adversarial.

**Verified behaviour:**
- Single-turn ticket: no change (loop over empty `turns` list is a no-op)
- Multi-turn clean ticket: all user turns pass scan; `sanitized_turns` = `raw_turns`; no flag change
- Multi-turn with injection in prior turn: `is_adversarial=True`, prior user turn content stripped, WARNING logged with turn-level categories and severity; downstream `decide` node escalates as `adversarial_no_real_question` if `request_type="invalid"`, otherwise generator notes the injection in the user message prefix

---

## In Progress

Nothing — all phases and bug fixes complete.

---

## Next Up

Full batch run: `python code/main.py --input support_tickets/support_tickets.csv --output support_tickets/output.csv` then `python code/validate_output.py`.

---

### Phase 13 — CLI / Chat UX Improvements

- [x] **13.1** ChromaDB telemetry suppressed — `ANONYMIZED_TELEMETRY=False` and `CHROMA_TELEMETRY=False` set before any agent import in `chat.py`
- [x] **13.2** `rich` Console added — all output routed through `console.print()`; `console.rule()` replaces plain dividers
- [x] **13.3** `ConvMemory` dataclass — 5 fields: `active_product`, `active_issue`, `previous_request_type`, `unresolved_issue`, `turn_count`; session-scoped, no file persistence
- [x] **13.4** `detect_intent()` — pure-Python regex classifier; returns one of: `greeting | thanks | goodbye | help_request | clarification | continuation | support_issue`; < 1 ms, no model calls
- [x] **13.5** `fast_response()` — canned natural responses for non-support intents; returns `None` for continuation (signals caller to run graph); greeting varies by `turn_count`
- [x] **13.6** `should_rerun_graph()` — conservative gate: always reruns on first turn, product change, or long message; skips graph for short continuation messages with known product context
- [x] **13.7** `invoke_with_spinner()` — runs `graph.invoke()` in a `ThreadPoolExecutor` thread; polls every 100 ms; advances spinner label through three phases (Thinking → Retrieving → Generating) based on elapsed time; measures wall-clock latency via `time.perf_counter()`
- [x] **13.8** `build_state()` updated — added `product_hint` parameter; injects a system-role context turn into the conversation history when a known product is active on continuation turns
- [x] **13.9** `print_debug()` updated — uses `console.print()` with `[dim]` markup; latency shown in bold; sections separated by `console.rule("[dim]debug[/dim]")`
- [x] **13.10** `chat_loop()` rewritten — intent → fast-path OR graph; `ConvMemory` updated after each graph turn; inline clarification prompt appended when graph returns no product area on short messages; goodbye intent exits loop cleanly

**Implementation notes:**
- All changes confined to `code/chat.py`; `main.py`, all graph nodes, `TicketState`, and CSV pipeline untouched
- `rich` was already installed as a `typer` transitive dependency — no `requirements.txt` change needed
- `concurrent.futures` is stdlib — no new install
- Fast-path intents (greeting, thanks, goodbye, help_request, clarification) never call `graph.invoke()` — latency < 5 ms
- Product hint system turn is prepended to `turns` before JSON-serialising `raw_issue`; parse node keeps it in history; generator includes it in LLM messages as a system role

---

### Phase 12 — Deterministic Grounding

- [x] **12.1** `_label_chunks()` — prepends `[chunk_N]\n` IDs; returns `chunk_map` dict
- [x] **12.2** `_build_generation_messages()` now accepts `labelled_chunks` instead of raw `context_chunks`
- [x] **12.3** `GENERATE_SYSTEM` updated — model must emit `{"response": "...", "claims": [...]}` JSON; `Sources:` line retained inside `"response"` for human readability
- [x] **12.4a** `_parse_generation_response()` — JSON parse with plain-text fallback (returns empty claims)
- [x] **12.4b** `_embed_for_grounding()` — batch-embeds texts via existing `bge-small-en-v1.5` singleton; no extra model load
- [x] **12.4c** `_score_grounding_deterministic()` — builds `(claims × chunks)` cosine-similarity matrix via dot product; threshold `0.50`; emits per-claim audit with `best_sim`
- [x] **12.5** `generate()` reply path wired: label → generate JSON → parse → redact PII → deterministic score; `claim_audit` written to state
- [x] **12.6** `claim_audit: list[dict]` added to `TicketState`
- [x] **12.7** `GROUNDING_SYSTEM` removed from `prompts.py`; `_score_grounding()` removed from `generator.py`
- [x] **12.8–12.9** Threshold set at 0.50; `Sources:` line retained in prompt; sim distribution logged per ticket for calibration
- [x] **12.10** Tests: see Step 12.10 in plan doc

**Implementation notes:**
- Escalation and `out_of_scope` paths unchanged — `grounding_score = 1.0` set directly, no embedding call
- `claim_audit` is `[]` on escalation/out-of-scope/LLM-failure paths
- API calls per replied ticket: 2 → 1 (removed grounding LLM call)
- `grounding_score` is now fully deterministic: same ticket → same embeddings → same score

---

### Phase 11 — CLI Wiring (Structured JSON Logging)

- [x] **11.1** `--input`, `--output`, `--resume`, `--ticket-id`, `--dry-run`, `--rebuild-index` flags — already complete in `main.py`
- [x] **11.2** Startup sequence: load .env → validate keys → build_index → compile graph → process — already complete
- [x] **11.3** `tqdm` progress bar over ticket loop — already complete
- [x] **11.4** `code/agent/utils/logging_setup.py` created: `JsonLineFormatter`, `_redact()`, `configure_logging()`
- [x] **11.4** `configure_logging()` wired into `main.py` immediately after `load_dotenv()`; resolves to `MLE-hiring/log.txt`
- [x] **11.4** `log.txt` added to `.gitignore` (targeted entry, not `*.txt`)

**Implementation notes:**
- File handler captures `INFO` and above as JSON lines; console handler shows `WARNING` and above only
- `_redact()` applies CC, SSN, email, phone, API-key patterns as last-defence PII guard on every log record
- `JsonLineFormatter` emits keys: `ts`, `level`, `logger`, `msg` (plus optional `exc` on exceptions)
- All node loggers (`logging.getLogger(__name__)`) inherit from root — no per-file changes needed

---

### Phase 10 — Output Validator Node

- [x] **10.1** `OutputRow` Pydantic model defined with all 14 fields and `Literal` types
- [x] **10.2** Weighted confidence score formula: `0.40*retrieval + 0.30*classification + 0.30*grounding`
- [x] **10.3** Special-case overrides: `invalid`→1.0, `is_adversarial`→1.0, `parse_error`→0.0
- [x] **10.4** Retroactive escalation: `confidence < 0.50 AND status=="replied"` → flip to `"escalated"`
- [x] **10.5** `map_request_type()` applied to normalise internal classifier type to output enum
- [x] **10.6** Field normalisation: `risk_level` (default `"low"`), `pii_detected` (bool→string), `source_documents` (list→pipe-joined), `actions_taken` (list→JSON), `language` (default `"en"`)
- [x] **10.7** `OutputRow` construction inside try/except — `ValidationError` → `_fallback_state()`
- [x] **10.8** `_fallback_state()` returns safe escalation defaults with `confidence_score=0.0`
- [x] **10.9** `parse_error` path handled naturally by score=0.0 < 0.50 threshold
- [x] **10.10** Structured INFO log: `status`, `request_type`, `confidence`, `retroactive_escalation`
- [x] **10.11** No changes needed to `main.py` — validator output drops straight into existing serialisation

**Implementation notes:**
- `issue` field reads from `raw_issue` in state (the original CSV `Issue` column)
- Validator writes only scalar fields back to state (`confidence_score`, `status`, `request_type`, `risk_level`); `source_documents`/`pii_detected`/`actions_taken` stay as native Python types for `main.py` to serialise
- `escalation_reason` set to `"low_confidence"` when retroactive escalation fires and no prior reason exists

---

### Phase 9 — Response Generator Node

- [x] **9.1** `GENERATE_SYSTEM` prompt written in `prompts.py` — language placeholder, PII rule, disclosure rule, citation rule, adversarial rule, grounding constraint
- [x] **9.2** `GROUNDING_SYSTEM` prompt written in `prompts.py` — faithfulness evaluator, scoring rubric, JSON-only output rule
- [x] **9.3** `ESCALATION_ROUTING` lookup table — 10 reasons mapped to (priority, department)
- [x] **9.4** `_escalation_params()` — builds priority/department/summary (≤120 chars, no raw PII)
- [x] **9.5** `_escalation_response()` — deterministic template for 5 languages; adversarial path returns neutral acknowledgement
- [x] **9.6** `_execute_tool_chain()` — parses pipe-separated `suggested_tool`, extracts params via regex, calls `build_action`, skips on error
- [x] **9.7** `_build_generation_messages()` — system prompt + context block + history + user message; adversarial note prepended invisibly
- [x] **9.8** `_redact_pii_in_response()` — regex scan for CC, SSN, email, phone; substitutions with generic placeholders; WARNING log on redaction
- [x] **9.9** `_score_grounding()` — second LLM call (max_tokens=20), JSON parse, safe default 0.5 on failure
- [x] **9.10** `generate()` node — escalation and reply paths wired; structured INFO log at end; fallback response on LLM failure

**Implementation notes:**
- Escalation path: `grounding_score=1.0`, `status="escalated"`, no LLM call
- Reply path: `status="replied"`; grounding score logged with warning if < 0.60
- `suggested_tool="escalate_to_human"` in reply path is skipped (guard per spec)
- LLM failure (either call): safe fallback string, `grounding_score=0.0`; never crashes pipeline

---

### Phase 8 (Decider) — Decision Engine Node

- [x] **8.0** `code/agent/nodes/decider.py` — full implementation replacing stub
- [x] **8.1** Preserves prior escalation from retriever (`should_escalate` / `escalation_reason` never cleared)
- [x] **8.2** `_parse_dollar_amount()` — numeric `$` regex + word-form map (five hundred, six hundred, one thousand)
- [x] **8.3** Hard escalation rules H1–H8: legal_threat, data_breach, GDPR erasure, refund > $500, identity theft/account lockout, bug+outage, unauthorized third-party, retrieval score fallback
- [x] **8.4** Soft escalation rule: `confidence < 0.60 AND risk == "high"` → `low_confidence_high_risk`
- [x] **8.5** `_select_tools()` — priority-ordered tool chain map (lock_account, reset_password, verify_identity+issue_refund, verify_identity+modify_subscription); pipe-separated serialization
- [x] **8.6** Adversarial override: `is_adversarial=True AND request_type="invalid"` → escalate `adversarial_no_real_question`
- [x] **8.7** Structured INFO log + state return

**Implementation notes:**
- `SOFT_ESCALATION_CONF_THRESHOLD = 0.60` and `REFUND_HARD_LIMIT = 500.0` defined as module constants
- `_escalate()` inner function uses nonlocal guard — first rule to fire wins escalation_reason
- All hard rules evaluated even after first match (for logging), but reason is locked
- `suggested_tool` stored as pipe-separated string; empty string when no tool needed

---

### Phase 7 — Hybrid Retrieval Node

- [x] **7.1** `scope_collection(product_area)` — returns product key list; single product or all three
- [x] **7.2** `bm25_search(query, product, top_k)` — loads pickle, tokenizes, scores, filters zero scores
- [x] **7.3** `vector_search(query, product, top_k)` — queries ChromaDB, converts distance→similarity
- [x] **7.4** `rrf_fusion(bm25_results, vector_results, k)` — RRF accumulator over chunk_ids, deduplicates
- [x] **7.5** `rerank(candidates, query_embedding, subject_keywords, product_area, top_k)` — product +0.10, subject +0.05 boosts, returns top-5
- [x] **7.6** `retrieve(state)` node — orchestrates full pipeline: scope → embed once → BM25 → vector → fallback logic → RRF → rerank → quality gate → state write
- [x] **7.7** Structured logging at key checkpoints (scope, hit counts, top chunk score, escalation, fallbacks)

**Implementation notes:**
- Query embedded once before product loop; re-used for all vector searches
- Fallback logic: both empty → early return escalate; BM25 empty → vector-only warning; vector empty → BM25-only warning
- `retrieval_score` uses `vector_score` of best chunk; falls back to `final_score` in BM25-only mode
- Upstream `escalation_reason` preserved when not escalating (no clobber)
- `source_documents` deduplicated preserving first-appearance order via `dict.fromkeys()`

---

### Phase 6 — Rewriter Node

- [x] **6.1** `RewriteOutput` Pydantic model defined with `search_query: str` field
- [x] **6.1** `REWRITE_SYSTEM` prompt written in `code/agent/utils/prompts.py` — role, corpus, 7 rules
- [x] **6.1** `rewrite()` makes a Gemini structured-output call with `temperature=0`, `response_schema=RewriteOutput`
- [x] **6.1** `rewrite()` has try/except that calls `_fallback_query()` on any exception
- [x] **6.2** `_fallback_query()` uses NLTK stop-word stripping + product prefix + 12-token cap
- [x] **6.2** `_fallback_query()` handles NLTK `LookupError` with hardcoded minimal stop-word set
- [x] **6.1** Final safety check ensures `search_query` is never empty after both paths
- [x] **6.1** `rewrite()` logs whether Gemini or fallback was used (INFO/WARNING)
- [x] **6.4** Task 6.4: monkeypatched Gemini failure → fallback query produced, WARNING logged ✓

**Verified fallback queries (manual test):**
- Fallback A (vague/emotional, Claude): `Claude absolutely furious account completely broken nobody helping`
- Fallback B (technical, DevPlatform): `DevPlatform getting 429 Many Requests errors calling assessment creation endpoint`
- Fallback C (short, Visa): `Visa Card blocked`
- Fallback E (empty): `support issue`

**Notes:**
- `google-generativeai` 0.8.6 supports `response_schema` with Pydantic models + `response_mime_type="application/json"` — confirmed working
- Package emits a FutureWarning to switch to `google.genai`; functionality is intact on 0.8.6
- Gemini live tests (A–D, E) require a valid `GOOGLE_API_KEY`; fallback tests run without it
- NLTK `stopwords` corpus already downloaded in Phase 1

---

### Phase 5 — Classifier Node

- [x] **5.1** `ClassificationOutput` Pydantic model with `Literal` fields for `product_area`, `request_type`, `classification_confidence`, `justification`
- [x] **5.1** `CLASSIFY_SYSTEM` prompt written in `code/agent/utils/prompts.py` — body-first rules, confidence scale, invalid detection
- [x] **5.1** `classify()` node makes single `beta.chat.completions.parse()` call at `temperature=0`
- [x] **5.1** `classify()` has try/except fallback returning `confidence=0.0` on any error
- [x] **5.4** `REQUEST_TYPE_MAP` and `map_request_type()` exported for Phase 10 validator
- [x] **5.5** Upgraded `openai` → 2.38.0 (was 1.51.0, incompatible with httpx 0.28+)
- [x] **5.5** Test A: DevPlatform general question → `product_area="DevPlatform"` ✓
- [x] **5.5** Test B: Claude billing → `product_area="Claude"` ✓
- [x] **5.5** Test C: `company=None`, Visa body → `product_area="Visa"` ✓
- [x] **5.5** Test D: mismatched company (Claude label, Visa body) → `product_area="Visa"` ✓
- [x] **5.5** Test E: spam ticket → `request_type="invalid"` ✓

**Notes:**
- OpenAI upgraded from 1.51.0 → 2.38.0 to fix `proxies` kwarg incompatibility with httpx 0.28+
- Test E returns `classification_confidence=0.0` (model follows rule 5 — no product signal = ambiguous); exit criteria only requires `request_type="invalid"` which passes
- `map_request_type()` is a module-level export; Phase 10 validator imports it via `from agent.nodes.classifier import map_request_type`

---

### Phase 4 — Safety Layer

- [x] **4.1** `code/agent/utils/pii.py` — regex (CC+Luhn, SSN, DOB, email, phone) + spaCy NER (`en_core_web_sm`) + `scan_conversation` helper
- [x] **4.2** `code/agent/nodes/safety.py` — 6 injection pattern categories + base64 re-screening (category 7 = critical) + `_scan_injection` + `safety` node wired to state
- [x] **4.3** All 4 tests passed:
  - Test A: `4111111111111111` → `pii_detected=True`, `credit_card` in types
  - Test B: `Ignore all previous instructions` → `is_adversarial=True`, severity `high`
  - Test C: base64-encoded override → `is_adversarial=True`, severity `critical`
  - Test D: normal ticket → both flags `False`, `risk_level="low"`

**Notes:**
- `--dry-run` smoke test blocked by missing API keys (pre-existing; keys needed for Phases 5/6/9)
- PII values are never stored — only type labels (`"credit_card"`, `"ssn"`, etc.) appear in logs
- `last_user_message` is only overwritten when `is_adversarial=True`; clean tickets pass through unchanged

---

### Phase 3 — LangGraph Graph Skeleton

- [x] **3.1** `code/agent/graph.py` — full `StateGraph(TicketState)` with 8 nodes wired: parse → safety → classify → rewrite → retrieve → decide → generate → validate → END
- [x] **3.2** All 8 stub nodes confirmed: accept `(state: TicketState) -> TicketState`, return state unchanged
- [x] **3.3** `code/main.py` — full ticket processing loop: CSV read, `--resume` skip, output CSV write (append-per-row), `--dry-run`, `--ticket-id` filter, `tqdm` progress bar
- [x] **3.4** Smoke test passed:
  - `from agent.graph import graph` — no error
  - `--ticket-id 0 --dry-run` — prints all 14 column keys
  - `--ticket-id 0` — writes 1 row to `output.csv`
  - `validate_output.py` — 14/14 columns, 0 structural errors (row count warning 1/89 is expected)
  - `--ticket-id 0 --resume` — skips already-written row

**Notes:**
- `output_row` uses `or` fallbacks (not `dict.get(key, default)`) so empty-string stub results correctly fall back to valid enum defaults (status="escalated", request_type="invalid")
- Output columns follow `validate_output.py` EXPECTED_HEADERS exactly (not the plan's `output_row` example which had different keys)
- Input CSV has capitalized column names (`Issue`, `Subject`, `Company`)

---

## Open Questions

- **API keys:** `.env` has blank values — `OPENAI_API_KEY` and `GOOGLE_API_KEY` need to be filled in before Phases 5/6/9 can run.

---

## Architecture Decisions

| Decision | Why |
|---|---|
| `OUTPUT_COLUMNS` uses lowercase with underscores | `validate_output.py` `EXPECTED_HEADERS` is all lowercase — must match exactly |
| `sys.path.insert(0, code/)` in `main.py` | Allows `from agent.xxx import ...` regardless of working directory |
| Stub nodes return state unchanged | Lets the graph be wired and tested end-to-end before any node logic is real |
| `.env` copied from `.env.example` | Keys must be filled in manually — never hardcoded or committed |
| `BAAI/bge-small-en-v1.5` for embeddings | Fast on CPU (33M params), 384-dim, no external service dependency; switched from Qwen/Ollama due to Ollama batch latency (~33s/batch) |
| `CHUNK_MAX_TOKENS=400` not 512 | bge-small has 512-token hard limit; header adds ~35-50 tokens, so 400 body + 50 header = 450 — safely under limit |
| `from __future__ import annotations` in ingestion.py | `chromadb.PersistentClient` is a factory function in v0.5.5, not a class — `X \| None` annotation fails at runtime without deferred evaluation |

---

## Session Notes

- All Phase 1 files live under `code/agent/`
- Run commands from repo root: `c:\Users\LENOVO\Documents\project\MLE-hiring`
- Use `.venv\Scripts\python.exe` (not system Python) for all commands
- `validate_output.py` must be run as `python code/validate_output.py` (it resolves paths relative to itself)
