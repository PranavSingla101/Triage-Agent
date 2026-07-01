# Bug Tracker — MLE Hiring Challenge

Issues extracted from `Notes.md` evaluation. Sorted by severity.

Legend: `[ ]` open · `[x]` fixed · `[~]` partially mitigated

---

## Critical


---

### BUG-02 — `out_of_scope` emitted as `request_type` in output CSV — schema violation *(FIXED)*
- **Severity:** Critical
- **Impact:** `validate_output.py` only accepts `{"product_issue", "feature_request", "bug", "invalid"}`. Any `out_of_scope` row throws a validation error → `-30%` on relevant dimensions.
- **File(s):** `code/agent/nodes/classifier.py:65`, `code/agent/nodes/validator.py:29`, `code/tests/test_out_of_scope.py`
- **Fix applied:** `REQUEST_TYPE_MAP["out_of_scope"]` changed from `"out_of_scope"` → `"invalid"`. `OutputRow.request_type` Literal narrowed to 4-value spec enum. Four tests updated to assert new mapping. Internal routing in retriever/decider/generator continues to use `"out_of_scope"` in state — only the final output conversion changed.
- **Status:** `[x]`

---

## High


---

### BUG-04 — 4 LLM calls per ticket — latency breach
- **Severity:** High
- **Impact:** ~5 s/ticket × 80 tickets = ~400 s = 6.7 min → exceeds 3-min SLA → `-5% per additional minute`, up to `-50%` for the 150-ticket hidden set.
- **File(s):** `code/agent/nodes/generator.py` (`_score_grounding` call at line 263)
- **Root cause:** The grounding score fires a full OpenAI round-trip per non-escalated, non-out_of_scope ticket. The Gemini rewrite adds a fourth call.
- **Fix options:**
  1. Make grounding score opt-in via a `--score-grounding` flag; default to a heuristic (e.g. `retrieval_score * 0.7 + 0.3`) instead.
  2. Run grounding score only when `retrieval_score < 0.65` (uncertain cases).
  3. Replace grounding LLM call with a lightweight BM25-overlap score between response tokens and context chunks.
- **Status:** `[ ]`

---

### BUG-05 — Tool actions emit `"UNKNOWN"` when parameter extraction fails
- **Severity:** High
- **Impact:** Evaluator checks schema conformance and state management. `verify_identity` with `target: "UNKNOWN"` and `issue_refund` with `transaction_id: "UNKNOWN"`, `amount: 0.0` are well-formed JSON but semantically invalid — likely penalised under "Must strictly match the schemas."
- **File(s):** `code/agent/nodes/generator.py:137` (`_extract_tool_params`), `generator.py:113` (`_extract_email`), `generator.py:118` (`_extract_transaction_id`)
- **Specific cases:**
  - `verify_identity.target = "UNKNOWN"` when no email/phone found
  - `issue_refund.transaction_id = "UNKNOWN"` when no `txn_*` pattern found
  - `issue_refund.amount = 0.0` when no dollar amount found
  - `modify_subscription.target_plan = "UNKNOWN"` (not in spec enum: `"free"`, `"pro"`, `"team"`, `"enterprise"`)
- **Fix:** If a required parameter cannot be extracted with confidence, skip the tool action and escalate with reason `"missing_required_info"`, or emit only `verify_identity` and defer the destructive action to the human agent.
- **Status:** `[ ]`

---

### BUG-06 — Low grounding score not auto-escalated
- **Severity:** High
- **Impact:** A hallucinated response can reach `status=replied` if retrieval and classification confidence are high enough to keep the weighted confidence above 0.50.
- **File(s):** `code/agent/nodes/generator.py:365`
- **Current behaviour:** `grounding_score < 0.60` logs `WARNING` but continues with the response.
- **Fix:** Add an explicit escalation path in `generate()`: if `grounding_score < 0.40`, set `should_escalate=True` with reason `"low_grounding"` and replace the response with the escalation template before returning state.
- **Status:** `[ ]`

---

## Medium

### BUG-07 — spaCy model not installed by requirements.txt
- **Severity:** Medium
- **Impact:** `import spacy; spacy.load("en_core_web_sm")` throws `OSError` on a fresh environment. Evaluator's machine will crash on the PII path.
- **File(s):** `code/requirements.txt`, `code/README.md`, `code/agent/utils/pii.py:19`
- **Fix:** Add a post-install note to `README.md`:
  ```bash
  python -m spacy download en_core_web_sm
  ```
  Optionally add a `setup.py` or `Makefile` target that runs the download automatically.
- **Status:** `[ ]`

---

### BUG-08 — `google-generativeai` not version-pinned
- **Severity:** Medium
- **Impact:** `>=0.8.0` allows any future major version to be installed. Breaking API changes in `google-generativeai` 1.x could silently fail on the evaluator's machine.
- **File(s):** `code/requirements.txt:43`
- **Fix:** Pin to a specific version, e.g. `google-generativeai==0.8.3` (or whatever is currently installed and tested).
- **Status:** `[ ]`

---

### BUG-09 — Safety scan only covers `last_user_message`, not full conversation history
- **Severity:** Medium
- **Impact:** An attacker can embed injection payload in an earlier turn (e.g. as a forged "assistant" message), which bypasses the regex scan entirely.
- **File(s):** `code/agent/nodes/safety.py:185`
- **Current behaviour:** `raw_message = state.get("last_user_message", "")` — only the last turn is scanned.
- **Fix:** Concatenate all turns and scan the joined text. Or iterate over each turn and take the highest severity found:
  ```python
  all_text = " ".join(t.get("content", "") for t in state.get("turns", []))
  all_text += " " + state.get("last_user_message", "")
  normalized = normalize_security_text(all_text)
  is_adversarial, severity, categories, _ = _scan_injection(normalized, raw_text=all_text)
  ```
- **Status:** `[ ]`

---

### BUG-10 — Escalation reason not surfaced in `justification` output column
- **Severity:** Medium
- **Impact:** Evaluator checks for "appropriate escalation justification — the agent should explain *why* it escalated." The `justification` field is set by the classifier; when the decider forces escalation (legal threat, data breach, etc.), the justification still reads the classifier's reasoning, not the escalation reason.
- **File(s):** `code/agent/nodes/validator.py` (step 8 write-back), `code/agent/nodes/decider.py`
- **Fix:** In `validator.py`, after determining `status == "escalated"`, append the escalation reason to the justification field:
  ```python
  if status == "escalated" and escalation_reason:
      justification = f"{justification} [Escalated: {escalation_reason}]".strip()
  ```
- **Status:** `[ ]`

---

### BUG-11 — `classification_confidence` from LLM may be over-confident
- **Severity:** Medium
- **Impact:** Brier score evaluation penalises over-confident wrong answers. LLMs reliably report 0.9+ confidence even on borderline cases, skewing the calibration score.
- **File(s):** `code/agent/nodes/classifier.py:32`, `code/agent/nodes/validator.py:57`
- **Fix options:**
  1. Apply a confidence shrinkage/temperature scaling: `adjusted = 0.7 * raw_confidence + 0.15` to pull extreme values toward the centre.
  2. Add explicit calibration instructions to `CLASSIFY_SYSTEM`: "If fewer than 3 specific product/type signals are present, your confidence should be below 0.70."
- **Status:** `[ ]`

---

## Low

### BUG-12 — README states `temperature=0.0` but code uses `LLM_TEMPERATURE = 1`
- **Severity:** Low
- **Impact:** Misleads evaluators about determinism. The discrepancy is explainable (GPT-5 doesn't expose temperature), but the README should reflect reality.
- **File(s):** `code/README.md` (Determinism section), `code/agent/utils/config.py:33`
- **Fix:** Update README determinism section to accurately describe the approach: determinism is achieved through constrained structured output schemas and fixed routing heuristics; the GPT-5 model family does not expose a temperature parameter.
- **Status:** `[ ]`

---

### BUG-13 — BM25 index does not detect corpus file deletions between runs
- **Severity:** Low
- **Impact:** If a corpus file is deleted after the index was built, the BM25 pickle still contains its chunks. The disk-existence check in `retriever.py:119` filters these out at query time, so citations are safe — but the BM25 scores will still include the deleted document's contribution to IDF.
- **File(s):** `code/agent/kb/ingestion.py:244` (`build_index`), `code/agent/kb/retrieval.py:20` (`bm25_search`)
- **Fix:** On `--rebuild-index`, also clear the BM25 pickle. The current `force=True` path already deletes ChromaDB collections but doesn't explicitly re-trigger BM25 unless `changed_products` is non-empty.
- **Status:** `[ ]`

---

## Summary

| ID | Title | Severity | Status |
|---|---|---|---|
| BUG-01 | Missing `code/ARCHITECTURE.md` | Critical | `[ ]` |
| BUG-02 | `out_of_scope` emitted as request_type — schema violation | Critical | `[x]` |
| BUG-03 | README stale (wrong keys, flags, structure) | High | `[ ]` |
| BUG-04 | 4 LLM calls/ticket — latency breach | High | `[ ]` |
| BUG-05 | Tool actions emit "UNKNOWN" when extraction fails | High | `[ ]` |
| BUG-06 | Low grounding score not auto-escalated | High | `[ ]` |
| BUG-07 | spaCy model not in setup instructions | Medium | `[ ]` |
| BUG-08 | `google-generativeai` not version-pinned | Medium | `[ ]` |
| BUG-09 | Safety scan misses multi-turn injection | Medium | `[ ]` |
| BUG-10 | Escalation reason not in `justification` column | Medium | `[ ]` |
| BUG-11 | LLM classification_confidence may be over-confident | Medium | `[ ]` |
| BUG-12 | README claims `temperature=0.0` but code uses `1` | Low | `[ ]` |
| BUG-13 | BM25 index doesn't detect deleted corpus files | Low | `[ ]` |
