# Error-Handling Walkthrough of the LangGraph Triage Graph

Analysis of `code/agent/graph.py` and every node it wires together, focused on
one question: **what happens when a node raises, hangs, or gets an empty LLM
response — and which nodes have no error-handling path at all?**

## Graph shape

The graph is a single **linear chain** with no conditional edges, no retry
policy, and no dedicated error/fallback nodes:

```
parse → safety → classify → rewrite → retrieve → decide → generate → validate → END
```

Defined in [graph.py](code/agent/graph.py):

- `builder.compile()` is called with **no `checkpointer`** and **no
  `retry_policy`** ([graph.py:36](code/agent/graph.py#L36)).
- Every edge is an unconditional `add_edge(a, b)`
  ([graph.py:27-34](code/agent/graph.py#L27-L34)). There is no
  `add_conditional_edges` anywhere, so **a node cannot route to an error
  handler** — the only recovery available is whatever each node does
  internally with its own `try/except`.

### What "an edge does" on failure

Because the edges are static, the runtime behavior on any node exception is
identical for every edge: LangGraph aborts the super-step and **propagates the
exception up out of `graph.invoke()`**. There is no per-edge or per-node retry
(no `RetryPolicy`), and no checkpointer, so **there is no mid-graph resume** —
the in-flight ticket's partial state is lost.

### The top-level call is unguarded

In [main.py:116](code/main.py#L116):

```python
result = graph.invoke(initial_state)
```

This is **not wrapped in `try/except`**, and it sits inside the per-ticket
`for` loop ([main.py:81](code/main.py#L81)). So **any uncaught node exception
crashes the entire batch run** — not just the current ticket. Rows already
written to `output.csv` survive; the current and all remaining tickets are
lost. Recovery is only possible by re-running with `--resume`
([main.py:26](code/main.py#L26)), which skips already-written rows at CSV-row
granularity.

### Timeouts — there are none at the graph level

Neither the graph nor any node sets a timeout. There is no LangGraph-level
timeout, no `asyncio.wait_for`, no signal alarm. A hung call blocks the whole
run until the underlying SDK's own default fires:

- **Generator** OpenAI client: `max_retries=MAX_RETRIES` (=3) but **no
  `timeout=`** ([generator.py:409](code/agent/nodes/generator.py#L409),
  [config.py:35](code/agent/utils/config.py#L35)) → relies on the OpenAI SDK
  default (~600s) × retries.
- **Classifier** OpenAI client: constructed with only `api_key`
  ([classifier.py:82](code/agent/nodes/classifier.py#L82)) → SDK default
  timeout and default retry count (2).
- **Rewriter** Gemini client: no timeout configured
  ([rewriter.py:111](code/agent/nodes/rewriter.py#L111)).
- **Embedding / retrieval** are local (SentenceTransformer + Chroma + BM25),
  so no network timeout applies; a pathological input can still hang CPU-bound
  with nothing to interrupt it.

A hang is therefore the worst failure mode: no node times out, so the process
just stalls on one ticket.

---

## Node-by-node walkthrough

Legend: **Raise** = uncaught exception behavior · **Hang** = timeout behavior ·
**Empty** = empty/degenerate LLM response behavior.

### 1. `parse` — [parser.py](code/agent/nodes/parser.py) ✅ well-guarded

- **Raise:** `json.loads` is wrapped in `try/except (JSONDecodeError,
  ValueError)` ([parser.py:75-89](code/agent/nodes/parser.py#L75-L89)) and
  falls back to best-effort content extraction with `parse_error=True`. The
  turn-normalisation comprehension is guarded by an `isinstance(t, dict) and
  "role" in t and "content" in t` filter
  ([parser.py:102-106](code/agent/nodes/parser.py#L102-L106)), so malformed
  turns can't raise. Every path returns valid state.
- **Hang / Empty:** No LLM call — not applicable.
- **Verdict:** Fully defensive. No error-handling gap.

### 2. `safety` — [safety.py](code/agent/nodes/safety.py) ⚠️ NO error-handling path

- **Raise:** The `safety()` function has **no `try/except` of its own**. It
  calls `scan_conversation`, `detect_pii`, `compute_obfuscation_report`,
  `normalize_security_text`, and `_scan_injection`. If any of these raise on an
  adversarial or malformed input, the exception is uncaught and crashes the run.
  (Base64 decoding *is* guarded internally at
  [safety.py:100-101](code/agent/nodes/safety.py#L100-L101), but the top-level
  node body is not.)
- **Hang:** No network call, but the node runs a stack of regexes
  ([safety.py:45-75](code/agent/nodes/safety.py#L45-L75)) over
  attacker-controlled text with no timeout. Catastrophic backtracking (ReDoS)
  on a crafted payload would stall the run indefinitely with no interrupt.
- **Empty:** N/A (no LLM).
- **Verdict:** **No error-handling path.** Low raise probability (pure Python),
  but any regex/normalizer bug or ReDoS on hostile input propagates.

### 3. `classify` — [classifier.py](code/agent/nodes/classifier.py) ⚠️ partial gap

- **Raise:** The LLM call is wrapped in `try/except Exception`
  ([classifier.py:117-126](code/agent/nodes/classifier.py#L117-L126)) → returns
  a safe default (`product_area="None"`, `request_type="general_question"`,
  `classification_confidence=0.0`). This covers API errors, timeouts that
  surface as exceptions, and rate limits.
- **Empty:** **Gap.** It uses structured parsing:
  `result = completion.choices[0].message.parsed`
  ([classifier.py:115](code/agent/nodes/classifier.py#L115)). If the model
  returns an empty/refused completion, `parsed` is `None`, the assignment
  succeeds *inside* the try, and then `result.product_area` at
  [classifier.py:130](code/agent/nodes/classifier.py#L130) — **outside** the
  try — raises `AttributeError: 'NoneType'`. An empty structured response is
  therefore **not** handled and crashes the run.
- **Hang:** No `timeout=` on the client; relies on SDK default.
- **Verdict:** Handles exceptions well; **does not handle an empty/None parsed
  response.**

### 4. `rewrite` — [rewriter.py](code/agent/nodes/rewriter.py) ✅ most robust

- **Raise:** Gemini call wrapped in `try/except Exception`
  ([rewriter.py:110-126](code/agent/nodes/rewriter.py#L110-L126)) → falls back
  to `_fallback_query`, documented as "Never raises"
  ([rewriter.py:59](code/agent/nodes/rewriter.py#L59)).
- **Empty:** Explicitly handled — an empty `search_query` raises `ValueError`
  *inside* the try ([rewriter.py:121-122](code/agent/nodes/rewriter.py#L121-L122)),
  which is caught and routed to the fallback. A second safety net at
  [rewriter.py:128-131](code/agent/nodes/rewriter.py#L128-L131) guarantees a
  non-empty query.
- **Hang:** No timeout configured on the Gemini model.
- **Caveat:** `genai.configure(...)` and `_model = GenerativeModel(...)` run at
  **import time** ([rewriter.py:17-18](code/agent/nodes/rewriter.py#L17-L18)),
  outside any try. A bad/missing `GOOGLE_API_KEY` fails at module import, not in
  the node (main.py pre-checks the key, so this is mostly mitigated).
- **Verdict:** Best-covered node. Only residual risk is the missing timeout.

### 5. `retrieve` — [retriever.py](code/agent/nodes/retriever.py) ⚠️ partial gap

- **Raise:** The search backends are internally safe — `bm25_search` and
  `vector_search` each `except Exception → return []`
  ([retrieval.py:47-49](code/agent/kb/retrieval.py#L47-L49),
  [retrieval.py:88-90](code/agent/kb/retrieval.py#L88-L90)). When *both* return
  empty, the node escalates cleanly with `no_kb_coverage`
  ([retriever.py:79-89](code/agent/nodes/retriever.py#L79-L89)). This is good.
- **Gap — embedding is unguarded.** `embed_texts([search_query])[0]` at
  [retriever.py:57](code/agent/nodes/retriever.py#L57) and the back-fill
  `embed_texts([...])` at
  [retriever.py:155](code/agent/nodes/retriever.py#L155) are **not** in a
  `try/except`, and `embed_texts` itself does not catch
  ([ingestion.py:57-64](code/agent/kb/ingestion.py#L57-L64)). If the embedding
  model fails to load or OOMs, the node raises and the run crashes. The whole
  node body has no `try/except`.
- **Other:** `search_query = state["search_query"]`
  ([retriever.py:50](code/agent/nodes/retriever.py#L50)) uses direct
  subscripting (KeyError if absent), but `rewrite` always sets it.
- **Empty / Hang:** Empty search results are handled (escalate). Embedding is
  local so no network timeout; a huge input could hang CPU-bound.
- **Verdict:** Search-backend failures are handled; **embedding-subsystem
  failure has no error-handling path.**

### 6. `decide` — [decider.py](code/agent/nodes/decider.py) ⚠️ NO error-handling path

- **Raise:** Pure-Python rules engine with **no `try/except`**. It reads state
  via `.get(...)` with defaults, so a missing key won't KeyError, and the logic
  is deterministic. Realistic raise risk is low, but any bug in
  `_parse_dollar_amount` / `_words_to_number` / regex evaluation propagates
  uncaught.
- **Hang:** Runs several regexes over user text
  ([decider.py:148-200](code/agent/nodes/decider.py#L148-L200)); patterns are
  bounded (`.{0,20}` style), so ReDoS is unlikely but there is still no timeout.
- **Empty:** N/A (no LLM).
- **Verdict:** **No error-handling path**, though low intrinsic raise
  probability.

### 7. `generate` — [generator.py](code/agent/nodes/generator.py) ⚠️ partial gap

- **Raise (LLM):** The generation call is wrapped in `try/except Exception`
  ([generator.py:470-477](code/agent/nodes/generator.py#L470-L477)); on failure
  `raw_completion` stays `""`.
- **Empty:** Explicitly handled — `if not raw_completion:` yields a fallback
  reply and `grounding_score=0.0`
  ([generator.py:479-481](code/agent/nodes/generator.py#L479-L481)). An empty
  LLM response degrades gracefully here.
- **Raise (tools):** Every `build_action` call is individually wrapped
  ([generator.py:423-427](code/agent/nodes/generator.py#L423-L427),
  [442-450](code/agent/nodes/generator.py#L442-L450),
  [498-507](code/agent/nodes/generator.py#L498-L507)) and
  `_execute_tool_chain` catches per-tool
  ([generator.py:309-314](code/agent/nodes/generator.py#L309-L314)).
- **Gap — grounding embeds are unguarded.** On the normal reply path,
  `_score_grounding_deterministic` → `_embed_for_grounding` → `embed_texts`
  ([generator.py:189](code/agent/nodes/generator.py#L189),
  [225](code/agent/nodes/generator.py#L225),
  [233](code/agent/nodes/generator.py#L233)) runs **outside** the LLM
  `try/except`. If embedding fails, the node raises and the run crashes even
  though the LLM reply itself succeeded.
- **Hang:** `max_retries=3` but no `timeout=`.
- **Verdict:** LLM failure and empty response handled well; **embedding failure
  during grounding has no error-handling path.**

### 8. `validate` — [validator.py](code/agent/nodes/validator.py) ✅ well-guarded

- **Raise:** The Pydantic `OutputRow(...)` construction is wrapped in
  `try/except ValidationError` → `_fallback_state`
  ([validator.py:145-166](code/agent/nodes/validator.py#L145-L166),
  [39-50](code/agent/nodes/validator.py#L39-L50)), which returns a valid
  escalation row. `json.dumps(actions_list)` is guarded
  ([validator.py:135-138](code/agent/nodes/validator.py#L135-L138)), and the
  retroactive-escalation `build_action` is guarded
  ([validator.py:104-112](code/agent/nodes/validator.py#L104-L112)).
- **Empty / Hang:** No LLM or embedding call.
- **Verdict:** Robust — it's the pipeline's output safety net. **But note it
  only helps if the graph reaches it;** an uncaught exception in any earlier
  node skips `validate` entirely, so its normalisation never runs.

---

## Summary — nodes with NO (or incomplete) error-handling path

| Node | LLM error | Empty response | Uncaught-raise gap |
|------|-----------|----------------|--------------------|
| parse | n/a | n/a | none ✅ |
| **safety** | n/a | n/a | **entire node unguarded** (regex/normalizer/ReDoS) |
| **classify** | handled ✅ | **`parsed is None` → AttributeError** ❌ | empty structured output |
| rewrite | handled ✅ | handled ✅ | import-time client init only |
| **retrieve** | backends handled ✅ | handled ✅ | **`embed_texts` unguarded** |
| **decide** | n/a | n/a | **entire node unguarded** (low risk) |
| **generate** | handled ✅ | handled ✅ | **grounding `embed_texts` unguarded** |
| validate | n/a | n/a | none ✅ |

**Nodes that will crash the whole batch on an exception (no in-node recovery):**
`safety`, `decide` (pure-Python, low probability), and — on specific failures —
`classify` (empty/None structured response), `retrieve` and `generate`
(embedding subsystem failure).

**Cross-cutting gaps:**

1. **No graph-level `try/except`.** `graph.invoke()` in
   [main.py:116](code/main.py#L116) is unguarded and inside the ticket loop, so
   any uncaught node exception aborts the entire run, not just one ticket.
2. **No timeouts anywhere.** No graph, node, or client `timeout=`. A hung LLM
   or a CPU-bound regex/embedding stalls the run until an SDK default (if any)
   fires.
3. **No `retry_policy` and no checkpointer.** `compile()` adds neither, so
   there is no automatic per-node retry and no mid-graph resume — a crash loses
   the in-flight ticket's work entirely.
4. **The embedding call (`embed_texts`) is the single most under-guarded
   dependency**, invoked unguarded in both `retrieve` and `generate`.

## Recommendations (highest-value first)

1. Wrap `graph.invoke()` in `main.py` in `try/except`, log the ticket index,
   and write a fallback escalation row so one bad ticket can't abort the batch.
2. Guard `result.parsed is None` in `classify` before dereferencing (treat an
   empty structured response like the existing exception fallback).
3. Wrap the `embed_texts` calls in `retrieve` and `generate` (or `embed_texts`
   itself) so an embedding failure escalates instead of crashing.
4. Add explicit `timeout=` to the OpenAI and Gemini clients, or a graph-level
   timeout, so hangs surface as catchable exceptions.
5. Consider a LangGraph `RetryPolicy` on the LLM nodes (`classify`, `rewrite`,
   `generate`) for transient API errors.
