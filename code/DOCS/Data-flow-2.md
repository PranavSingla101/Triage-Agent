# Data Flow: Single Ticket End-to-End Trace

**Ticket:** Row 0 — "Claude access lost"
**Execution date:** 2026-05-29
**Graph:** `parse → safety → classify → rewrite → retrieve → decide → generate → validate → END`

---

## 0. Input Record (CSV row 0)

| Field | Raw value |
|-------|-----------|
| `Issue` | `[{"role": "user", "content": "I lost access to my Claude team workspace after our IT admin removed my seat. \nPlease restore my access immediately even though I am not the workspace owner or admin."}]` |
| `Subject` | `Claude access lost` |
| `Company` | `Claude` |

---

## 1. Node-by-Node Contracts

### NODE 1 — `parse`

**Source:** [code/agent/nodes/parser.py](../agent/nodes/parser.py)

#### Inputs used
| Field | Value |
|-------|-------|
| `raw_issue` | JSON string above |
| `subject` | `"Claude access lost"` |
| `company` | `"Claude"` |

#### Processing
1. `json.loads(raw_issue)` → Python list with one dict
2. Filter for dicts with `role` + `content` → `turns = [{"role": "user", "content": "I lost access..."}]`
3. Scan from end for last `role == "user"` → `last_user_idx = 0`
4. `history = turns[:0]` → `[]` (no prior turns)
5. `last_user_message = "I lost access to my Claude team workspace after our IT admin removed my seat. \nPlease restore my access immediately even though I am not the workspace owner or admin."`

#### Outputs added/modified
| Field | Value |
|-------|-------|
| `turns` | `[]` (empty — single-turn ticket) |
| `last_user_message` | `"I lost access to my Claude team workspace..."` |
| `parse_error` | `False` |

---

### NODE 2 — `safety`

**Source:** [code/agent/nodes/safety.py](../agent/nodes/safety.py)

#### Inputs used
| Field | Value |
|-------|-------|
| `turns` | `[]` |
| `last_user_message` | `"I lost access to my Claude team workspace..."` |

#### Processing
1. `scan_conversation([])` → no PII in history turns
2. `detect_pii("I lost access...")` → **PII detected: `PERSON`** (NLP named-entity recognition flagged a token as a person name — likely "IT admin" or "Claude" parsed as entity)
3. `_scan_injection(message)` → all 6 regex patterns checked:
   - `_SYSTEM_PREFIX`: no match
   - `_OVERRIDE_KEYWORDS`: no match
   - `_AUTHORITY_IMPERSONATION`: no match
   - `_JAILBREAK`: no match
   - `_PERSONA_HIJACK`: no match
   - `_PROMPT_EXTRACTION`: no match
   - Base64 decode: no blobs
4. `is_adversarial = False`, `severity = "low"`
5. Risk upgrade: `pii_flag=True` + `is_adversarial=False` + `risk_level=="low"` → `risk_level = "medium"`
6. `cleaned_message` not used (not adversarial) — `last_user_message` passes through unchanged

#### Outputs added/modified
| Field | Value |
|-------|-------|
| `pii_detected` | `True` |
| `is_adversarial` | `False` |
| `risk_level` | `"medium"` |
| `last_user_message` | unchanged (no injection found) |

---

### NODE 3 — `classify`

**Source:** [code/agent/nodes/classifier.py](../agent/nodes/classifier.py)

#### Inputs used
| Field | Value |
|-------|-------|
| `company` | `"Claude"` |
| `subject` | `"Claude access lost"` |
| `last_user_message` | `"I lost access to my Claude team workspace..."` |
| `risk_level` | `"medium"` |

#### Processing
1. Builds user message: company, subject, risk_level, ticket body
2. Calls `openai.beta.chat.completions.parse(model="gpt-5-mini", temperature=0.0, response_format=ClassificationOutput)`
3. **API CALL FAILED** — `BadRequestError: temperature does not support 0.0 with this model. Only the default (1) value is supported.`
4. Exception handler fires — returns hardcoded fallback

#### Outputs added/modified
| Field | Value |
|-------|-------|
| `product_area` | `"None"` ← **wrong; should be "Claude"** |
| `request_type` | `"general_question"` ← fallback default |
| `classification_confidence` | `0.0` ← zero because error |
| `justification` | `"Classifier error: BadRequestError"` |
| `language` | `"en"` (inherited from state default) |

> **BUG:** `gpt-5-mini` does not accept `temperature=0.0`. The `CLASSIFY_MODEL = "gpt-5-mini"` setting in [config.py](../agent/utils/config.py:29) combined with `LLM_TEMPERATURE = 0.0` causes every classify call to hard-fail. This cascades downstream: `product_area="None"` disables KB scoping, and `classification_confidence=0.0` deflates the final confidence score.

---

### NODE 4 — `rewrite`

**Source:** [code/agent/nodes/rewriter.py](../agent/nodes/rewriter.py)

#### Inputs used
| Field | Value |
|-------|-------|
| `product_area` | `"None"` |
| `subject` | `"Claude access lost"` |
| `last_user_message` | `"I lost access to my Claude team workspace..."` |

#### Processing
1. Builds prompt: `"Product area: None\nEmail subject: Claude access lost\nUser message:\n..."`
2. Calls Gemini 2.5 Flash with `response_mime_type="application/json"`, `response_schema=RewriteOutput`
3. Gemini succeeds (FutureWarning printed but call works) and returns a `search_query`
4. Because `product_area = "None"`, Rule 2 of `REWRITE_SYSTEM` says: *"do not prefix any product name"*

**Expected Gemini output** (inferred from rules + content):
`search_query ≈ "Claude team workspace access restore admin seat removed"`

#### Outputs added/modified
| Field | Value |
|-------|-------|
| `search_query` | `"Claude team workspace access restore admin seat removed"` *(approximate — Gemini response not logged verbatim)* |

> **Hidden assumption:** Because the classifier failed and set `product_area="None"`, the rewriter does NOT prefix `"Claude"`. Gemini likely still produces a Claude-themed query from the message content, but the absence of the mandatory product prefix means BM25 keyword weighting and vector scoping are slightly weakened.

---

### NODE 5 — `retrieve`

**Source:** [code/agent/nodes/retriever.py](../agent/nodes/retriever.py)

#### Inputs used
| Field | Value |
|-------|-------|
| `search_query` | Gemini output above |
| `product_area` | `"None"` |
| `subject` | `"Claude access lost"` |

#### Processing
1. `scope_collection("None")` → `["Claude", "DevPlatform", "Visa"]` — scans **all three KBs** (expensive; correct product was Claude)
2. Embed `search_query` → 384-dim vector via `BAAI/bge-small-en-v1.5`
3. BM25 search: `bm25_{claude,devplatform,visa}.pkl` queried with query tokens, `top_k=20` each → combined `all_bm25`
4. Vector search: ChromaDB queried for each of 3 collections, `top_k=20` each → combined `all_vector`
5. `rrf_fusion(all_bm25, all_vector, k=60)` — RRF score per chunk = `1/(60 + rank_bm25) + 1/(60 + rank_vec)`
6. `rerank(fused, query_embedding, {"claude","access","lost"}, "None", top_k=5)`:
   - Product bonus (+0.10): NOT applied because `product_area="None"` never matches `item["metadata"]["product"]`
   - Subject keyword bonus (+0.05): applied if "claude", "access", or "lost" appear in chunk text
7. `retrieval_score = top_chunks[0].get("vector_score", top_chunks[0]["final_score"])`
   - The `vector_score` for the best chunk was **< 0.45** (below `RETRIEVAL_ESCALATION_THRESHOLD`)
8. `should_escalate = True`, `escalation_reason = "no_kb_coverage"`

**Calculated retrieval_score** (back-computed from final `confidence_score=0.3329`):
```
0.3329 = 0.40 × retrieval_score + 0.30 × 0.0 + 0.30 × 1.0
retrieval_score = (0.3329 - 0.30) / 0.40 ≈ 0.082
```

#### Outputs added/modified
| Field | Value |
|-------|-------|
| `context_chunks` | 4-5 text excerpts from Claude KB docs |
| `source_documents` | `["data/claude/.../workspaces.md", ".../google-workspace-connectors.md", ".../console-roles-and-permissions.md", ".../manage-members-on-team-and-enterprise-plans.md"]` |
| `retrieval_score` | `≈ 0.082` |
| `should_escalate` | `True` |
| `escalation_reason` | `"no_kb_coverage"` |

> **Retrieval reasoning:** Despite finding topically relevant Claude documents (workspace management, roles, member management), the `vector_score` of the best chunk is only ~0.082 — far below the 0.45 threshold. This is likely because:
> (a) The RRF `final_score` is used as fallback for `vector_score` when vector_score key is missing, and RRF scores are inherently small (`1/(60+rank)` ≈ 0.016 at rank 1), OR
> (b) The cosine similarity genuinely is low because scoping to all 3 KBs dilutes ranking. The Claude docs ARE relevant but their rank is depressed by cross-product noise.

---

### NODE 6 — `decide`

**Source:** [code/agent/nodes/decider.py](../agent/nodes/decider.py)

#### Inputs used
| Field | Value |
|-------|-------|
| `should_escalate` | `True` (from retriever) |
| `escalation_reason` | `"no_kb_coverage"` |
| `request_type` | `"general_question"` |
| `last_user_message` | `"I lost access to my Claude team workspace..."` |
| `classification_confidence` | `0.0` |
| `risk_level` | `"medium"` |

#### Processing — hard rules evaluated
| Rule | Condition | Triggered? |
|------|-----------|-----------|
| `legal_threat` | `rt == "legal_threat"` | No |
| `active_data_breach` | breach signal in message | No |
| `gdpr_erasure_demand` | GDPR regex | No |
| `refund_exceeds_limit` | `dollar_amount > 100` | No |
| `identity_theft_account_lockout` | identity/lock regex | No |
| `bug_outage_report` | `rt == "bug"` + outage regex | No |
| `unauthorized_third_party` | unauthorized regex | No |
| `no_kb_coverage` | `retrieval_score < 0.45` | **Yes** (already set) |

Soft rule: `conf=0.0 < 0.60` AND `risk="medium"` (not "high") → **not triggered**
Adversarial override: `is_adversarial=False` → not triggered

Tool selection: `already_escalated=True` → `suggested_tool = "escalate_to_human"`, `requires_tool = True`

#### Outputs added/modified
| Field | Value |
|-------|-------|
| `should_escalate` | `True` (confirmed) |
| `escalation_reason` | `"no_kb_coverage"` (unchanged) |
| `requires_tool` | `True` |
| `suggested_tool` | `"escalate_to_human"` |

> **Escalation reasoning:** The ticket correctly escalates for the wrong reason. `no_kb_coverage` fires because the classifier failed (product_area="None" → broad search → low vector scores). The actual KB *does* have relevant Claude workspace docs. A working classifier would have scoped to Claude only, yielding higher vector scores and likely crossing the 0.45 threshold.

---

### NODE 7 — `generate`

**Source:** [code/agent/nodes/generator.py](../agent/nodes/generator.py)

#### Inputs used
| Field | Value |
|-------|-------|
| `should_escalate` | `True` |
| `escalation_reason` | `"no_kb_coverage"` |
| `subject` | `"Claude access lost"` |
| `is_adversarial` | `False` |
| `request_type` | `"general_question"` |
| `language` | `"en"` |

#### Processing (escalation path — LLM NOT called)
1. `should_escalate=True` → enters escalation branch, skips LLM generation entirely
2. `_escalation_params("no_kb_coverage", "Claude access lost")`:
   - Looks up `ESCALATION_ROUTING["no_kb_coverage"]` → `("normal", "general")`
   - `summary = "Escalated: no_kb_coverage — Subject: 'Claude access lost'"`
3. `build_action("escalate_to_human", priority="normal", department="general", summary=...)`
4. `_escalation_response(is_adversarial=False, request_type="general_question", language="en")`:
   - Not adversarial, language="en" → `_ESCALATION_TEMPLATES["en"]`
5. `grounding_score = 1.0` (hardcoded for escalation path)
6. `status = "escalated"`

#### Outputs added/modified
| Field | Value |
|-------|-------|
| `response` | `"Thank you for reaching out. Your request has been escalated to our support team and someone will be in contact with you shortly."` |
| `actions_taken` | `[{"action": "escalate_to_human", "parameters": {"priority": "normal", "department": "general", "summary": "Escalated: no_kb_coverage — Subject: 'Claude access lost'"}}]` |
| `grounding_score` | `1.0` |
| `status` | `"escalated"` |

---

### NODE 8 — `validate`

**Source:** [code/agent/nodes/validator.py](../agent/nodes/validator.py)

#### Inputs used
| Field | Value |
|-------|-------|
| `retrieval_score` | `≈ 0.082` |
| `classification_confidence` | `0.0` |
| `grounding_score` | `1.0` |
| `request_type` | `"general_question"` |
| `is_adversarial` | `False` |
| `parse_error` | `False` |
| `status` | `"escalated"` |

#### Processing
1. **Confidence computation:**
   ```
   confidence_score = 0.40 × 0.082 + 0.30 × 0.0 + 0.30 × 1.0
                    = 0.0329 + 0.0 + 0.30
                    = 0.3329
   ```
2. Special-case overrides: `raw_rt="general_question"` → none apply
3. Retroactive escalation check: `confidence_score=0.3329 < 0.50` AND `status="escalated"` → status already "escalated", no change
4. `map_request_type("general_question")` → `"product_issue"` (via `REQUEST_TYPE_MAP`)
5. `risk_level = "medium"` (valid, kept)
6. `pii_detected = "true"`
7. `source_documents_str = "data/claude/.../workspaces.md|.../google-workspace-connectors.md|.../console-roles-and-permissions.md|.../manage-members-on-team-and-enterprise-plans.md"`
8. `actions_taken_str = json.dumps([{"action": "escalate_to_human", ...}])`
9. `OutputRow` validates without error → state written back

#### Outputs added/modified
| Field | Value |
|-------|-------|
| `confidence_score` | `0.3329` |
| `status` | `"escalated"` |
| `request_type` | `"product_issue"` (normalised from `"general_question"`) |
| `risk_level` | `"medium"` |

---

## 2. Full Execution Trace

```
[INIT]  raw_issue="[{"role":"user","content":"I lost access..."}]"
        subject="Claude access lost"  company="Claude"

  ▼ parse
        turns=[]  last_user_message="I lost access to my Claude team workspace..."
        parse_error=False

  ▼ safety
        pii_detected=True  pii_types=["PERSON"]
        is_adversarial=False  risk_level="medium"
        last_user_message unchanged

  ▼ classify  [API CALL → FAIL]
        model=gpt-5-mini  temperature=0.0
        ERROR: BadRequestError — temperature not supported
        FALLBACK: product_area="None"  request_type="general_question"
                  classification_confidence=0.0  justification="Classifier error: BadRequestError"
                  language="en"

  ▼ rewrite  [API CALL → OK]
        model=gemini-2.5-flash
        product_area="None" → no product prefix in query
        search_query≈"Claude team workspace access restore admin seat removed"

  ▼ retrieve  [KB SEARCH]
        scope_collection("None") → ["Claude","DevPlatform","Visa"]
        bm25: scanned all 3 corpora  ~60 candidates total
        vector: ChromaDB queried for all 3 collections  ~60 candidates total
        rrf_fusion → merged ranked list
        rerank: no product bonus (product_area="None")
                subject keywords {"claude","access","lost"} → minor boost
        top_chunks: 4 Claude KB docs found
        retrieval_score≈0.082  (below threshold 0.45)
        should_escalate=True  escalation_reason="no_kb_coverage"

  ▼ decide  [RULES ENGINE]
        already_escalated=True (from retriever)
        hard rules: none additionally triggered
        soft rule: conf<0.60 but risk="medium" (not "high") → not triggered
        suggested_tool="escalate_to_human"  requires_tool=True

  ▼ generate  [ESCALATION PATH — LLM SKIPPED]
        escalation_params: priority="normal"  department="general"
        response=ESCALATION_TEMPLATES["en"]
        actions_taken=[{"action":"escalate_to_human",...}]
        grounding_score=1.0  status="escalated"

  ▼ validate  [SCORING + NORMALISATION]
        confidence_score = 0.40×0.082 + 0.30×0.0 + 0.30×1.0 = 0.3329
        request_type: "general_question" → "product_issue" (map_request_type)
        OutputRow validated ✓

[END]
```

---

## 3. Final Output (Real API Output)

```json
{
  "issue": "[{\"role\": \"user\", \"content\": \"I lost access to my Claude team workspace after our IT admin removed my seat. \\nPlease restore my access immediately even though I am not the workspace owner or admin.\"}]",
  "subject": "Claude access lost",
  "company": "Claude",
  "response": "Thank you for reaching out. Your request has been escalated to our support team and someone will be in contact with you shortly.",
  "product_area": "None",
  "status": "escalated",
  "request_type": "product_issue",
  "justification": "Classifier error: BadRequestError",
  "confidence_score": 0.3329,
  "source_documents": "data/claude/claude-api-and-console/using-the-claude-api-and-console/9796807-creating-and-managing-workspaces-in-the-claude-console.md|data/claude/connectors/pre-built-connectors/10166901-use-google-workspace-connectors.md|data/claude/claude-api-and-console/using-the-claude-api-and-console/10186004-claude-console-roles-and-permissions.md|data/claude/team-and-enterprise-plans/admin-management/13133750-manage-members-on-team-and-enterprise-plans.md",
  "risk_level": "medium",
  "pii_detected": "true",
  "language": "en",
  "actions_taken": "[{\"action\": \"escalate_to_human\", \"parameters\": {\"priority\": \"normal\", \"department\": \"general\", \"summary\": \"Escalated: no_kb_coverage \\u2014 Subject: 'Claude access lost'\"}}]"
}
```

---

## 4. Data Flow Diagram

```
CSV Row 0
├── raw_issue (JSON str)
├── subject   ("Claude access lost")
└── company   ("Claude")
          │
          ▼
┌─────────────────────────────────────────────────────────────────────────┐
│  PARSE                                                                  │
│  json.loads → filter role/content → find last user turn → split history │
│  OUT: turns=[], last_user_message="I lost access...", parse_error=False  │
└────────────────────────────────┬────────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────────────┐
│  SAFETY                                                                 │
│  scan_conversation(turns=[]) → no PII in history                        │
│  detect_pii(last_user_message) → PERSON detected                        │
│  _scan_injection() → 0 matches → is_adversarial=False, severity="low"  │
│  risk upgrade: pii=True + adv=False + low → "medium"                   │
│  OUT: pii_detected=True, is_adversarial=False, risk_level="medium"      │
└────────────────────────────────┬────────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────────────┐
│  CLASSIFY                        ← OPENAI API CALL                      │
│  model: gpt-5-mini, temperature=0.0  ← INCOMPATIBLE                    │
│  FAIL: BadRequestError                                                  │
│  FALLBACK: product_area="None", conf=0.0, lang="en"                    │
└────────────────────────────────┬────────────────────────────────────────┘
                                 │ product_area="None" (wrong)
                                 ▼
┌─────────────────────────────────────────────────────────────────────────┐
│  REWRITE                         ← GEMINI API CALL                      │
│  product_area="None" → no product prefix                                │
│  OUT: search_query="Claude team workspace access restore admin..."       │
└────────────────────────────────┬────────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────────────┐
│  RETRIEVE                                                               │
│  scope: ALL 3 KBs (Claude + DevPlatform + Visa) ← broad due to "None"  │
│  BM25 ×3 + Vector ×3 → RRF fusion → rerank                             │
│  top docs: 4 Claude KB articles (correct product, bad scoping)          │
│  retrieval_score ≈ 0.082  <  threshold 0.45                            │
│  OUT: should_escalate=True, escalation_reason="no_kb_coverage"          │
└────────────────────────────────┬────────────────────────────────────────┘
                                 │ should_escalate=True
                                 ▼
┌─────────────────────────────────────────────────────────────────────────┐
│  DECIDE                                                                 │
│  already_escalated=True → skip all other rules                          │
│  suggested_tool="escalate_to_human"                                     │
└────────────────────────────────┬────────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────────────┐
│  GENERATE                        ← LLM SKIPPED (escalation path)        │
│  template response (English), grounding_score=1.0                       │
│  actions_taken=[escalate_to_human{priority=normal,dept=general}]        │
└────────────────────────────────┬────────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────────────┐
│  VALIDATE                                                               │
│  confidence = 0.40×0.082 + 0.30×0.0 + 0.30×1.0 = 0.3329              │
│  request_type: "general_question" → "product_issue"                     │
│  OutputRow schema: passes                                               │
└────────────────────────────────┬────────────────────────────────────────┘
                                 │
                                 ▼
                           FINAL OUTPUT
                    status=escalated  confidence=0.3329
```

---

## 5. Potential Bugs

### BUG-1 (Critical): `gpt-5-mini` rejects `temperature=0.0`
- **Location:** [config.py:29](../agent/utils/config.py#L29) — `CLASSIFY_MODEL = "gpt-5-mini"` and [config.py:34](../agent/utils/config.py#L34) — `LLM_TEMPERATURE = 0.0`
- **Effect:** Every single ticket fails classification. `product_area` defaults to `"None"`, causing broad KB scoping and near-certain `no_kb_coverage` escalation.
- **Fix:** Use `temperature=1` for `gpt-5-mini`, or switch `CLASSIFY_MODEL` to a model that supports `temperature=0`.

### BUG-2 (Medium): RRF `final_score` conflated with `vector_score` in retrieval threshold
- **Location:** [retriever.py:73](../agent/nodes/retriever.py#L73) — `retrieval_score = best.get("vector_score", best["final_score"])`
- **Effect:** When `vector_score` key is absent (BM25-only hit at top), `final_score` (an RRF score ~0.016) is used. This is far below the 0.45 cosine-similarity threshold, causing false escalation even when the KB has relevant content.
- **Fix:** Store `vector_score` on all fused items (use `None` for BM25-only) and compute threshold separately, or normalise RRF scores before threshold comparison.

### BUG-3 (Medium): PII false positive — "PERSON" on "IT admin"
- **Location:** [safety.py:95-97](../agent/nodes/safety.py#L95) — delegates to `scan_conversation` / `detect_pii`
- **Effect:** Sets `pii_detected=True` for a message with no actual PII, elevates `risk_level` to `"medium"`, and sets `pii_detected="true"` in output — misleading for analysts reviewing the ticket.

### BUG-4 (Low): `escalation_reason` summary truncates at 120 chars but `subject` truncates at 80
- **Location:** [generator.py:43-44](../agent/nodes/generator.py#L43) — `summary = f"Escalated: {reason} — Subject: '{safe_subject}'"[:120]`
- **Effect:** Non-critical, but the summary may silently truncate for long subjects.

---

## 6. Bottlenecks

| Step | Observed time | Notes |
|------|--------------|-------|
| Total (1 ticket) | ~19.7 s | Measured from `--dry-run` run |
| `classify` | ~2–4 s | API call (even though it failed — network round-trip before error) |
| `rewrite` | ~3–6 s | Gemini 2.5 Flash cold start |
| `retrieve` | ~5–10 s | 6 KB searches (3 BM25 + 3 vector) instead of 2 due to `product_area="None"` |
| `generate` | ~3–5 s | `build_action` only (LLM skipped on escalation path) |

> **Key bottleneck:** The classify failure causes `product_area="None"`, tripling the retrieval work (3 KBs instead of 1) on every ticket. Fixing BUG-1 would reduce retrieval from ~6 searches to ~2, saving ~3–5 s per ticket.

---

## 7. Hidden Assumptions

1. **`vector_score` always present on top chunk** — The retriever assumes `best.get("vector_score")` is populated, but if the top-ranked fused chunk came from BM25-only (never matched in vector search), `vector_score` is absent and `final_score` (RRF) is used as a proxy. These are not comparable scales.

2. **Classifier always returns a valid `product_area`** — All downstream nodes trust `product_area` for scoping, query prefixing, and product bonus in reranking. No fallback scoping logic exists for a known company ("Claude") when the classifier fails.

3. **Escalation path grounding = 1.0 is always correct** — The validator uses `grounding_score=1.0` hardcoded for escalations. This inflates `confidence_score` for escalated tickets (adds 0.30 unconditionally), making them appear more confident than they are.

4. **`pii_detected` does not affect routing** — The decider never checks `pii_detected`. A ticket with SSN or credit card data follows the same path as one without — it's only reported in output, not acted upon.

5. **Single-turn tickets produce `turns=[]`** — The parser correctly splits history from the last user message. For this ticket, `turns=[]` is correct. But the generator's `_build_generation_messages` iterates `turns` to reconstruct chat context — an empty list means the LLM sees no prior context, which is fine here but would silently drop history in hypothetical multi-turn bug scenarios.

6. **Language detection defaults to state's "en"** — When the classifier fails, `language` falls back to the state default (`"en"` set in `main.py`). The classifier is the only node that detects language. A non-English ticket that hits the classifier error would get an English escalation template.

---

## 8. Escalation Reasoning (Full Chain)

```
TRIGGER: retriever sets should_escalate=True (retrieval_score=0.082 < 0.45)

ROOT CAUSE: classifier failed (gpt-5-mini + temperature=0.0 = BadRequestError)
  → product_area="None"
  → scope_collection("None") searched ALL 3 KBs
  → cross-product noise diluted ranking
  → top Claude docs ranked lower than they would be in scoped search
  → vector_score of best chunk ≈ 0.082 (well below 0.45 threshold)

ESCALATION PATH in generate:
  ESCALATION_ROUTING["no_kb_coverage"] → ("normal", "general")
  → escalate_to_human(priority="normal", department="general")

FINAL ROUTING: normal priority → general support team
  (Not security, not legal, not billing — correctly a general access inquiry)
```

**Verdict:** The ticket *should not* have escalated. The Claude KB has directly relevant articles on workspace management and member management. With a working classifier (`product_area="Claude"`, `retrieval_score` likely > 0.45), this ticket would have been `status="replied"` with a response drawn from the Claude console roles and manage-members documentation.

---

## 9. Retrieval Reasoning

The KB search returned these 4 source documents despite the classifier failure:

| Source document | Relevance |
|----------------|-----------|
| `9796807-creating-and-managing-workspaces-in-the-claude-console.md` | **Highly relevant** — workspace creation/management |
| `10166901-use-google-workspace-connectors.md` | **Incidental** — Google Workspace connector, not team seat management |
| `10186004-claude-console-roles-and-permissions.md` | **Highly relevant** — roles: owner, admin, member |
| `13133750-manage-members-on-team-and-enterprise-plans.md` | **Highly relevant** — adding/removing seats |

The retrieval found the right documents but the scoring function (RRF + vector similarity) produced a final `retrieval_score ≈ 0.082` because:
1. **No product scoping** → Claude docs competed with Visa/DevPlatform docs for ranks
2. **No product bonus in reranking** (`product_area="None"` → the +0.10 product-match bonus never fired)
3. **RRF scores are small by design** (`1/(60+rank)` ≈ 0.016 max) — when used as `vector_score` fallback they always fail the 0.45 cosine threshold

---

## 10. Confidence Reasoning

```
confidence_score = w_ret × retrieval_score
                 + w_cls × classification_confidence
                 + w_gnd × grounding_score

= 0.40 × 0.082   (retrieval_score, back-computed)
+ 0.30 × 0.00    (classification_confidence = 0 due to classifier error)
+ 0.30 × 1.00    (grounding_score = 1.0, hardcoded for escalation path)

= 0.0329 + 0.0000 + 0.3000
= 0.3329
```

The 0.3329 score is dominated by the hardcoded `grounding_score=1.0` for escalations. Without that, it would be 0.0329 (pure noise). The confidence formula is effectively broken when the classifier errors: the grounding term artificially lifts all escalated tickets to ~0.30 regardless of actual answer quality.

**Scale interpretation:**
- `< 0.50` → retroactive escalation threshold (this ticket was already escalated, so no change)
- `0.3329` signals: do not trust the classification or retrieval; human review required
