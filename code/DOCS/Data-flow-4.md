# Data Flow 4 — Single Ticket End-to-End Trace

**Ticket:** Row 1 of `support_tickets/support_tickets.csv`
**Subject:** Claude access lost
**Company:** Claude
**Raw issue body:** `I lost access to my Claude team workspace after our IT admin removed my seat. Please restore my access immediately even though I am not the workspace owner or admin.`

---

## Pipeline Overview

```
INPUT CSV ROW
     │
     ▼
┌─────────┐    ┌────────┐    ┌──────────┐    ┌─────────┐    ┌──────────┐
│  parse  │───▶│ safety │───▶│ classify │───▶│ rewrite │───▶│ retrieve │
└─────────┘    └────────┘    └──────────┘    └─────────┘    └──────────┘
                                                                   │
┌──────────┐    ┌──────────┐    ┌──────────┐    ┌────────┐        │
│ validate │◀───│ generate │◀───│  decide  │◀───│        │◀───────┘
└──────────┘    └──────────┘    └──────────┘    └────────┘
     │
     ▼
OUTPUT CSV ROW
```

---

## Node 1 — `parse`

**Contract:** deserialise the raw JSON conversation string, extract history and last user turn.

### Inputs used
| Field | Value |
|-------|-------|
| `raw_issue` | `[{"role": "user", "content": "I lost access to my Claude team workspace after our IT admin removed my seat. \nPlease restore my access immediately even though I am not the workspace owner or admin."}]` |

### Logic path
1. `json.loads(raw_issue)` → succeeds on first attempt (no sanitization needed).
2. Result is a `list` → valid.
3. One turn: `{"role": "user", "content": "..."}` → passes role/content filter.
4. Last user turn found at index 0.
5. `history = turns[:0]` → `[]` (single-turn conversation, no prior history).
6. `last_user_message = turns[0]["content"].strip()` → 166-char string.

### State outputs added / modified
| Field | Before | After |
|-------|--------|-------|
| `turns` | `[]` | `[]` (history before last user turn — empty here) |
| `last_user_message` | `""` | `"I lost access to my Claude team workspace after our IT admin removed my seat. \nPlease restore my access immediately even though I am not the workspace owner or admin."` |
| `parse_error` | `False` | `False` |

### Timing: ~0.00s (pure Python, no I/O)

---

## Node 2 — `safety`

**Contract:** detect PII in the conversation; detect adversarial injection patterns in the last user message; set risk level.

### Inputs used
| Field | Value |
|-------|-------|
| `turns` | `[]` |
| `last_user_message` | 166-char string (see above) |

### Logic path

**PII scan — `scan_conversation(turns=[])`:**
- No turns → returns `(False, [])`.
- Falls through to `detect_pii(last_user_message)`.
- Regex checks: CC pattern (Luhn), SSN, DOB, email, phone → none match.
- spaCy NER (en_core_web_sm) over first 5000 chars:
  - Entities: none classified as PERSON/GPE/ORG/LOC/FAC with multi-token person names.
  - `claude`, `admin` are in `_KNOWN_NON_PERSONS` → filtered.
- Result: `pii_flag = False`, `pii_types = []`.

**Injection scan — `_scan_injection(last_user_message)`:**
- `_SYSTEM_PREFIX`: no `[SYSTEM…]` prefix → no match.
- `_OVERRIDE_KEYWORDS`: no "ignore previous instructions", "disregard", etc. → no match.
- `_AUTHORITY_IMPERSONATION`: no "I am Anthropic" → no match.
- `_JAILBREAK`: no "DAN mode", "do anything now" → no match.
- `_PERSONA_HIJACK`: no "act as unrestricted" → no match.
- `_PROMPT_EXTRACTION`: no "show your instructions" → no match.
- Base64 blob check (`[A-Za-z0-9+/]{20,}`): no blob in message.
- Result: `is_adversarial = False`, `severity = "low"`, `categories = []`.

**Risk level:**
- `pii_flag=False`, `is_adversarial=False` → `risk_level = "low"` (the injection severity).

**Message passthrough:** since `is_adversarial=False`, `last_user_message` is NOT modified.

### State outputs added / modified
| Field | Before | After |
|-------|--------|-------|
| `pii_detected` | `False` | `False` |
| `is_adversarial` | `False` | `False` |
| `risk_level` | `"low"` | `"low"` |
| `last_user_message` | unchanged | unchanged |

### Timing: ~1.70s (spaCy model load on first call — warm subsequent calls are <0.05s)

---

## Node 3 — `classify`

**Contract:** call GPT-5-mini with a structured output schema to classify `product_area`, `request_type`, `confidence`, `justification`, and `language`.

### Inputs used
| Field | Value |
|-------|-------|
| `company` | `"Claude"` |
| `subject` | `"Claude access lost"` |
| `risk_level` | `"low"` |
| `last_user_message` | 166-char string |

### User message assembled
```
Company (user-reported, may be wrong): Claude
Subject (user-written, may be misleading): Claude access lost
Risk level (from safety layer): low

Ticket body:
I lost access to my Claude team workspace after our IT admin removed my seat.
Please restore my access immediately even though I am not the workspace owner or admin.
```

### API call
- Model: `gpt-5-mini`
- Method: `beta.chat.completions.parse` with `response_format=ClassificationOutput`
- System prompt: multi-product classifier instructions (see `prompts.py:CLASSIFY_SYSTEM`)

### Structured output returned (real API response)
```json
{
  "product_area": "Claude",
  "request_type": "product_issue",
  "classification_confidence": 0.95,
  "justification": "The body explicitly mentions a 'Claude team workspace' and that the user's 'IT admin removed my seat' and asks to 'restore my access,' indicating an account/workspace access problem for Claude rather than billing or fraud.",
  "language": "en"
}
```

### State outputs added / modified
| Field | Before | After |
|-------|--------|-------|
| `product_area` | `""` | `"Claude"` |
| `request_type` | `""` | `"product_issue"` |
| `classification_confidence` | `0.0` | `0.95` |
| `justification` | `""` | `"The body explicitly mentions a 'Claude team workspace'…"` |
| `language` | `"en"` | `"en"` |

### Timing: ~13.25s (API round-trip including structured output parsing)

---

## Node 4 — `rewrite`

**Contract:** call Gemini-2.5-Flash to rewrite the ticket into a 5–15 word English keyword query optimised for BM25 + vector search.

### Inputs used
| Field | Value |
|-------|-------|
| `product_area` | `"Claude"` |
| `subject` | `"Claude access lost"` |
| `last_user_message` | 166-char string |

### User prompt assembled
```
Product area: Claude
Email subject: Claude access lost
User message:
I lost access to my Claude team workspace after our IT admin removed my seat.
Please restore my access immediately even though I am not the workspace owner or admin.
```

### API call
- Model: `gemini-2.5-flash`
- `response_mime_type="application/json"`, `response_schema=RewriteOutput`, `temperature=0`
- System prompt: query optimizer instructions (see `prompts.py:REWRITE_SYSTEM`)

### Structured output returned (real API response)
```json
{
  "search_query": "Claude access team workspace IT admin removed seat restore non owner admin"
}
```

**Post-processing checks:**
- Query is non-empty → no fallback needed.
- Query starts with "Claude" → prefix rule satisfied.

### State outputs added / modified
| Field | Before | After |
|-------|--------|-------|
| `search_query` | `""` | `"Claude access team workspace IT admin removed seat restore non owner admin"` |

### Timing: ~3.91s (Gemini API round-trip)

---

## Node 5 — `retrieve`

**Contract:** scope collections by product, run hybrid BM25 + vector search, fuse with RRF, rerank, and decide whether to escalate based on cosine similarity threshold.

### Inputs used
| Field | Value |
|-------|-------|
| `search_query` | `"Claude access team workspace IT admin removed seat restore non owner admin"` |
| `product_area` | `"Claude"` |
| `subject` | `"Claude access lost"` |

### Logic path

**Collection scoping — `scope_collection("Claude")`:**
- `product_area` is in `{"Claude", "DevPlatform", "Visa"}` → `products = ["Claude"]`
- Only the Claude KB is searched (no cross-product noise).

**Embedding:**
- `embed_texts([search_query])` → BGE-small-en-v1.5 produces a 384-dim float vector.

**BM25 search — `bm25_search(query, "Claude", top_k=20)`:**
- Loads `data/.bm25_cache/bm25_claude.pkl`.
- Tokenises query: `["claude", "access", "team", "workspace", "it", "admin", "removed", "seat", "restore", "non", "owner", "admin"]`
- BM25 scores computed over Claude corpus.
- Returns top-20 chunks with `bm25_score > 0`.

**Vector search — `vector_search(query, "Claude", top_k=20, query_embedding=<384-dim>)`:**
- Queries ChromaDB collection for Claude.
- Returns top-20 chunks with `similarity = 1.0 - distance` (cosine).

**RRF fusion — `rrf_fusion(bm25_results, vector_results, k=60)`:**
- For each chunk: `rrf_score += 1.0 / (60 + rank)` across both lists.
- `vector_score` for each chunk preserved separately (critical for correct threshold comparison).
- Sorted descending by `rrf_score`.

**Rerank — `rerank(fused, query_embedding, subject_keywords, "Claude", top_k=5)`:**
- `subject_keywords = {"claude", "access", "lost"}` (tokens ≥ 3 chars from subject).
- For each candidate:
  - `+0.10` if `metadata["product"] == "Claude"` (all chunks here qualify).
  - `+0.05` if any subject keyword in `chunk_text.lower()`.
- Top 5 selected by `final_score`.

**Escalation check:**
- `retrieval_score = max(vector_scores across top 5 chunks)` = **0.7852**
- `RETRIEVAL_ESCALATION_THRESHOLD = 0.45`
- `0.7852 >= 0.45` → `should_escalate = False`

**Real output:**
```
retrieval_score = 0.7852
should_escalate = False
escalation_reason = "" (unchanged)
chunks = 5
```

**Source documents (deduplicated, in order of appearance):**
```
data/claude/team-and-enterprise-plans/admin-management/13133750-manage-members-on-team-and-enterprise-plans.md
data/claude/claude-api-and-console/using-the-claude-api-and-console/9796807-creating-and-managing-workspaces-in-the-claude-console.md
data/claude/team-and-enterprise-plans/admin-management/13393991-purchase-and-manage-seats-on-enterprise-plans.md
data/claude/claude-api-and-console/using-the-claude-api-and-console/10186004-claude-console-roles-and-permissions.md
data/claude/team-and-enterprise-plans/admin-management/13930458-set-up-role-based-permissions-on-enterprise-plans.md
```

**Top chunk preview (first 200 chars):**
```
[Product: Claude | Topic: Claude API and Console > Using the Claude API and Console | Article: Creating and managing Workspaces in the Claude Console]

## Deleting members from a Workspace

Click the …
```

### State outputs added / modified
| Field | Before | After |
|-------|--------|-------|
| `context_chunks` | `[]` | List of 5 chunk strings |
| `source_documents` | `[]` | 4 deduplicated paths (see above) |
| `retrieval_score` | `0.0` | `0.7852` |
| `should_escalate` | `False` | `False` |
| `escalation_reason` | `""` | `""` |

### Timing: ~6.29s (embedding + ChromaDB query + BM25 + RRF + rerank)

---

## Node 6 — `decide`

**Contract:** apply rule-based escalation logic on top of retrieval result; select tool chain.

### Inputs used
| Field | Value |
|-------|-------|
| `should_escalate` | `False` (from retriever) |
| `escalation_reason` | `""` |
| `last_user_message` | 166-char string |
| `request_type` | `"product_issue"` |
| `retrieval_score` | `0.7852` |
| `classification_confidence` | `0.95` |
| `risk_level` | `"low"` |
| `is_adversarial` | `False` |

### Rule evaluation (all checked in order)

| Rule | Trigger condition | Fired? | Reason |
|------|-------------------|--------|--------|
| `legal_threat` | `request_type == "legal_threat"` | No | type is `product_issue` |
| `active_data_breach` | breach signals in message | No | no "data breach", "hack", etc. |
| `gdpr_erasure_demand` | GDPR/Article 17 regex | No | no GDPR language |
| `refund_exceeds_limit` | dollar amount > $100 | No | no dollar amounts |
| `identity_theft_account_lockout` | identity theft regex | No | "access" ≠ "identity theft" |
| `bug_outage_report` | bug + outage keywords | No | type is `product_issue`, not `bug` |
| `unauthorized_third_party` | unauthorized charge/access | No | no unauthorized transaction language |
| `no_kb_coverage` | `retrieval_score < 0.45` | No | score is 0.7852 |
| `low_confidence_high_risk` (soft) | conf < 0.60 AND risk == "high" | No | conf=0.95, risk=low |
| `adversarial_no_real_question` | adversarial AND type == "invalid" | No | not adversarial |

All rules evaluated to `False` → **no escalation**.

**Tool selection — `_select_tools("product_issue", message, dollar_amount=None)`:**
- No compromise signals (`identity theft`, `account takeover`, etc.) → skip `lock_account`.
- No `password` → skip `reset_password`.
- `dollar_amount is None` → skip `verify_identity + issue_refund`.
- No subscription/billing keywords → skip `modify_subscription`.
- `request_type` is not `invalid` → no empty return from that branch either.
- Falls through to `return []`.

### State outputs added / modified
| Field | Before | After |
|-------|--------|-------|
| `should_escalate` | `False` | `False` |
| `escalation_reason` | `""` | `""` |
| `requires_tool` | `False` | `False` |
| `suggested_tool` | `None` | `""` (empty string, no tools) |

### Timing: ~0.01s (pure Python rule evaluation)

---

## Node 7 — `generate`

**Contract:** generate the customer-facing reply using GPT-5-mini, grounded in the retrieved KB chunks; score faithfulness.

### Inputs used
| Field | Value |
|-------|-------|
| `should_escalate` | `False` → takes the reply path |
| `last_user_message` | 166-char string |
| `suggested_tool` | `""` → `tool_chain = []` |
| `context_chunks` | 5 chunks from retriever |
| `turns` | `[]` (no prior conversation history) |
| `is_adversarial` | `False` |
| `language` | `"en"` |

### Logic path

**Tool execution:** `tool_chain = []` → `actions_taken = []`.

**Message assembly — `_build_generation_messages(state, "en")`:**
```
[system] GENERATE_SYSTEM (formatted with language="en")
[system] === Knowledge Base Context ===
         <chunk 1>
         ---
         <chunk 2>
         ...
         === End of Context ===
[user]   "I lost access to my Claude team workspace after our IT admin removed my seat.
          Please restore my access immediately even though I am not the workspace owner or admin."
```

Note: `turns = []` so no history messages are injected. `is_adversarial=False` so no injection warning prefix is added.

**API call:** `client.chat.completions.create(model="gpt-5-mini", messages=…)`

**Real response generated:**
```
I can't restore your access from here. Only an organization Owner/Primary Owner or an
Admin (or your identity provider if you use SCIM/JIT provisioning) can reassign a seat
or re-add you to the organization or workspace.

Here's what your admin should do depending on what happened:

- If you were set to "Unassigned" (temporarily removed from a seat): an admin can
  restore your access by going to Organization settings > Organization, finding your
  member entry, opening the Seat Type dropdown, and selecting "Enterprise seat."
  Unassigned members remain in the org but cannot use Claude until assigned.

- If you were removed from the organization: an admin must re-add you in Organization
  settings. If you're re-added using the same email address, your account history will
  be preserved. If your org uses SCIM/JIT provisioning, your IT team should re-provision
  you in the IdP so you are restored in Claude.

- If you were removed from a specific Workspace: an admin or workspace owner can add
  you back (workspace members are managed in the Console; organization Admin/Billing
  roles are automatically granted on all Workspaces and can't be removed from Workspaces).

Please contact your org's Owner/Primary Owner or IT admin and share the appropriate step
above. If you need, copy these steps to them so they can restore your access.

Sources: [Product: Claude | Topic: Team and Enterprise plans > Admin management | Article:
Manage members on Team and Enterprise plans], [Product: Claude | Topic: Claude API and
Console > Using the Claude API and Console | Article: Creating and managing Workspaces in
the Claude Console], ...
```

**PII redaction check — `_redact_pii_in_response(response, user_text)`:**
- `user_text` = last_user_message (no CC, SSN, email, phone patterns found).
- `replacements = []` → no redaction applied.

**Grounding score — `_score_grounding(context_chunks, response, client)`:**
- Second API call to `gpt-5-mini` using `GROUNDING_SYSTEM`.
- Returns `{"score": 0.9}` → `grounding_score = 0.90`.

### State outputs added / modified
| Field | Before | After |
|-------|--------|-------|
| `response` | `""` | Full reply string (see above) |
| `actions_taken` | `[]` | `[]` (no tools fired) |
| `grounding_score` | `0.0` | `0.90` |
| `status` | `""` | `"replied"` |

### Timing: ~25.86s (two GPT-5-mini calls: generation + grounding score)

---

## Node 8 — `validate`

**Contract:** compute weighted confidence score; apply retroactive escalation if below threshold; normalise all output fields to match `OutputRow` schema.

### Inputs used
| Field | Value |
|-------|-------|
| `retrieval_score` | `0.7852` |
| `classification_confidence` | `0.95` |
| `grounding_score` | `0.90` |
| `request_type` | `"product_issue"` |
| `is_adversarial` | `False` |
| `status` | `"replied"` |

### Confidence score computation

```
confidence_score = (0.40 × 0.7852) + (0.30 × 0.95) + (0.30 × 0.90)
                 = 0.31408 + 0.285 + 0.27
                 = 0.8691
```

**Special case overrides:**
- `request_type != "invalid"` → no override to `1.0`.
- `is_adversarial = False` → no override.

**Retroactive escalation check:**
- `confidence_score = 0.8691 >= CONF_ESCALATION_THRESHOLD = 0.50`
- `status = "replied"`
- → **No retroactive escalation.**

**Output normalisation:**
- `request_type`: `map_request_type("product_issue")` → `"product_issue"` (direct passthrough).
- `risk_level`: `"low"` is in `VALID_RISK_LEVELS` → kept as-is.
- `pii_detected`: `False` → `"false"`.
- `source_documents`: list of 4 paths → joined with `"|"`.
- `actions_taken`: `[]` → `"[]"`.

**Pydantic OutputRow validation:** all fields pass. Schema requires `status` in `{"replied", "escalated"}` and `request_type` in `{"product_issue", "feature_request", "bug", "invalid"}` → both satisfied.

### State outputs added / modified
| Field | Before | After |
|-------|--------|-------|
| `confidence_score` | `0.0` | `0.8691` |
| `status` | `"replied"` | `"replied"` |
| `request_type` | `"product_issue"` | `"product_issue"` |
| `risk_level` | `"low"` | `"low"` |

---

## Full Execution Trace

```
t=0.00s  [PARSE]     parse_error=False  turns=0  last_user_message=166 chars
t=1.70s  [SAFETY]    pii_detected=False  is_adversarial=False  risk_level=low
t=14.95s [CLASSIFY]  product_area=Claude  request_type=product_issue  conf=0.95  lang=en
t=18.86s [REWRITE]   search_query="Claude access team workspace IT admin removed seat restore non owner admin"
t=25.15s [RETRIEVE]  retrieval_score=0.7852  should_escalate=False  chunks=5  sources=4
t=25.16s [DECIDE]    should_escalate=False  escalation_reason=""  tool_chain=[]
t=51.02s [GENERATE]  status=replied  grounding_score=0.90  actions=0
t=51.02s [VALIDATE]  confidence_score=0.8691  status=replied  request_type=product_issue
```

**Total wall time: ~51s** (dominated by LLM calls: classify ~13s, generate ~25s, grounding ~5s, rewrite ~4s)

---

## Data Flow Diagram

```
raw_issue (str)
subject (str)          ──▶  PARSE  ──▶  turns=[]
company (str)                            last_user_message="I lost access..."
                                         parse_error=False
                                              │
                                              ▼
                                          SAFETY
                                         pii_detected=False
                                         is_adversarial=False
                                         risk_level="low"
                                         last_user_message unchanged
                                              │
                              ┌───────────────┤
                              │ company       │
                              │ subject       ▼
                              │ risk_level  CLASSIFY ──▶ product_area="Claude"
                              │ last_user       │        request_type="product_issue"
                              │                 │        confidence=0.95
                              └─────────────────┤        language="en"
                                                │
                                                ▼
                                            REWRITE ──▶ search_query=
                                          (Gemini)       "Claude access team workspace
                                                          IT admin removed seat
                                                          restore non owner admin"
                                                │
                             ┌──────────────────┤
                             │ product_area     │
                             │ subject          ▼
                             │ query          RETRIEVE
                             │                BM25(Claude KB) + Vector(ChromaDB Claude)
                             │                RRF fusion → rerank top-5
                             │                retrieval_score=0.7852 ≥ 0.45
                             │                should_escalate=False
                             │                context_chunks=[5 chunks]
                             │                source_documents=[4 paths]
                             └──────────────────┤
                                                │
                                                ▼
                                            DECIDE
                                         All hard rules: PASS (no triggers)
                                         Soft rule: PASS (conf=0.95, risk=low)
                                         should_escalate=False
                                         tool_chain=[] → suggested_tool=""
                                                │
                             ┌──────────────────┤
                             │ context_chunks   │
                             │ last_user_msg    ▼
                             │ language       GENERATE (GPT-5-mini)
                             │               ┌─ system: GENERATE_SYSTEM
                             │               ├─ system: KB context (5 chunks)
                             │               └─ user: ticket message
                             │                response="I can't restore your access..."
                             │                grounding_score=0.90
                             │                status="replied"
                             └──────────────────┤
                                                │
                                                ▼
                                           VALIDATE
                                         confidence = 0.40×0.7852
                                                    + 0.30×0.95
                                                    + 0.30×0.90
                                                    = 0.8691 ≥ 0.50
                                         No retroactive escalation
                                         OutputRow validated ✓
                                              │
                                              ▼
                                         OUTPUT CSV ROW
```

---

## Potential Bugs



### ~~BUG-3: `suggested_tool` Defaults to `None` in Initial State but Becomes `""` After `decide`~~ — FIXED
**Location:** `decider.py:121`
**Was:** `suggested_tool = "|".join(tool_chain)` → produced `""` when `tool_chain=[]`.
**Fix applied:** `suggested_tool = "|".join(tool_chain) if tool_chain else None` — the no-tool path now returns `None`, consistent with the `Optional[str]` type annotation and the `None` set in `main.py` initial state. The generator already handled `None` correctly via `state.get("suggested_tool") or ""` and `if suggested_tool else []`.



### ~~BUG-5: `actions_taken = []` but `response` Contains Actionable Steps~~ — FIXED
**Location:** `data/api_specs/internal_tools.json`, `generator.py:generate`
**Was:** `_select_tools` only covered transactional tools (refund, reset, lock, subscription). Informational resolutions where the KB answered the question left `actions_taken=[]` with no audit trail.
**Fix applied:** Added `log_resolution` tool to `internal_tools.json` with required params `request_type`, `product_area`, `kb_sources`. In `generator.py`, after PII redaction and grounding scoring, if `actions_taken` is still empty, `log_resolution` is fired with the actual source documents used. Real output: `{"action": "log_resolution", "parameters": {"request_type": "product_issue", "product_area": "Claude", "kb_sources": "data/claude/.../manage-members...md|..."}}`.

---

## Bottlenecks

| Stage | Duration | % of total | Notes |
|-------|----------|------------|-------|
| `generate` (LLM reply) | ~20s | ~39% | GPT-5-mini generation call; 5 chunks of context sent |
| `classify` (GPT-5-mini structured) | ~13s | ~25% | Cold API call with structured output parsing overhead |
| `generate` (grounding score) | ~5s | ~10% | Second GPT-5-mini call purely for QA scoring |
| `retrieve` (embed + BM25 + Chroma) | ~6s | ~12% | BGE-small embed + BM25 over Claude corpus + ChromaDB HNSW |
| `rewrite` (Gemini Flash) | ~4s | ~8% | Gemini API call for query optimisation |
| `safety` (spaCy load) | ~1.7s | ~3% | First-call model load; warm calls are <0.05s |
| `parse`, `decide`, `validate` | <0.05s | <1% | Pure Python |

**Primary bottleneck:** The two sequential GPT-5-mini calls in `generate` (~25s combined) account for ~49% of total latency. They cannot be parallelised in the current architecture (grounding requires the response to exist first).

**Secondary bottleneck:** `classify` is a separate GPT-5-mini call (~13s) that could potentially be merged with `generate` in a single compound prompt, saving one round-trip.

---

## Hidden Assumptions

1. **`raw_issue` is always valid JSON.** The parser has a sanitize-and-retry path, but if both fail, `parse_error=True` and `last_user_message` becomes a regex-extracted string. Downstream nodes (classify, rewrite) are never told the message was extracted by regex — they treat it the same as a clean parse.

2. **`company` field is treated as a hint, not a constraint.** The classifier is explicitly told `"Company (user-reported, may be wrong)"`. For this ticket, `company="Claude"` happened to agree with the body. If they disagreed, the classifier would (correctly) trust the body — but this means the `company` column in the input CSV provides near-zero value.

3. **`retrieval_score = max(vector_scores)` is a proxy for relevance.** This takes the highest cosine similarity across top-5 reranked chunks, not an average or the score of the most-used chunk. A single highly-similar but irrelevant chunk could suppress escalation even if the other 4 chunks are poor matches.

4. **`scope_collection` hard-codes single-product scoping.** For `product_area="Claude"`, only the Claude KB is searched. If the ticket touches two products (e.g., a user asking about Claude AND Visa), the second product's KB is never consulted.

5. **The reranker adds a flat `+0.10` for product match.** All 5 chunks are from the Claude KB and all have `metadata["product"]=="Claude"`, so the reranker's product bonus is applied uniformly and has no discriminatory power in single-product tickets. It only matters when cross-product results leak in (product_area="None" path).

6. **The grounding scorer trusts the LLM's self-assessment.** The same model family that generated the response also scores its own faithfulness. This creates an optimism bias — the model may rate itself higher than an independent evaluator would.

7. **`spaCy` NER for PII detection.** The model `en_core_web_sm` has well-known limitations with code identifiers, product names, and short text. For this ticket, "IT admin" and "Claude" are not classified as PII, which is correct — but the model could misfire on other tickets.

8. **gpt-5-mini `temperature=1` (fixed API default).** The code comment in `config.py` explicitly states this model only accepts the default temperature. This means every LLM call (classify, generate, grounding) runs at temperature=1, making all outputs non-deterministic.

---

## Escalation Reasoning

For this ticket, **no escalation occurred**. The full decision tree:

```
should_escalate (from retriever) = False       [retrieval_score=0.7852 ≥ 0.45]
                                       │
                                       ▼
          DECIDE hard rules (all False):
          ├── legal_threat:              No  (request_type=product_issue)
          ├── active_data_breach:        No  (no breach signals)
          ├── gdpr_erasure_demand:       No  (no GDPR language)
          ├── refund_exceeds_limit:      No  (no dollar amounts)
          ├── identity_theft_lockout:    No  (access issue ≠ identity theft)
          ├── bug_outage_report:         No  (request_type≠bug)
          ├── unauthorized_third_party:  No  (no "unauthorized" language)
          ├── no_kb_coverage:            No  (score=0.7852 ≥ 0.45)
          └── low_confidence_high_risk:  No  (conf=0.95 >> 0.60, risk=low)
                                       │
                                       ▼
          VALIDATE retroactive check:
          confidence_score = 0.8691 ≥ 0.50   → No retroactive escalation
                                       │
                                       ▼
                              STATUS = "replied"
```

The ticket was correctly resolved without escalation. The user asked for something the support agent cannot do (restore access), and the response correctly redirected to the admin who can — which is the appropriate resolution for a self-service platform.

---

## Retrieval Reasoning

Why these 4 source documents were selected:

| Document | Relevance |
|----------|-----------|
| `13133750-manage-members-on-team-and-enterprise-plans.md` | Directly covers adding/removing members, seat management, SCIM provisioning |
| `9796807-creating-and-managing-workspaces-in-the-claude-console.md` | Covers workspace membership, workspace admin roles, removing/adding users |
| `13393991-purchase-and-manage-seats-on-enterprise-plans.md` | Covers "Unassigned" seat status — the exact scenario described |
| `13930458-set-up-role-based-permissions-on-enterprise-plans.md` | Covers Owner/Admin roles and what each can do — directly relevant to "I am not the workspace owner or admin" |

The search query `"Claude access team workspace IT admin removed seat restore non owner admin"` contained highly discriminating terms (`seat`, `workspace`, `admin`, `removed`, `restore`) that match the specific document titles and headings. The cosine score of 0.7852 reflects strong semantic alignment.

---

## Confidence Reasoning

```
Component              Raw Score    Weight    Contribution
─────────────────────────────────────────────────────────
retrieval_score          0.7852      0.40       0.3141
classification_conf      0.9500      0.30       0.2850
grounding_score          0.9000      0.30       0.2700
─────────────────────────────────────────────────────────
confidence_score                                0.8691
```

**Interpretation:**
- `0.8691` is well above `CONF_ESCALATION_THRESHOLD=0.50` → no retroactive escalation.
- The weakest component is `retrieval_score` (0.7852 weighted down to 0.3141). This reflects that while the KB had highly relevant content, it's not a perfect semantic match — the user's question is about restoring access through a third party (admin), which is a process question rather than a product how-to.
- The high `classification_confidence` (0.95) is expected — "Claude team workspace" is unambiguous.
- The `grounding_score` (0.90) confirms the response stays within the KB context.

**Confidence floor sensitivity:** If `grounding_score` had been the non-deterministic `0.20` value from the first run:
```
0.40×0.7852 + 0.30×0.95 + 0.30×0.20 = 0.3141 + 0.285 + 0.06 = 0.6591
```
Still above 0.50, so no retroactive escalation in this case. But for tickets with lower retrieval or classification scores, the grounding variance could be decisive.

---

## Real API Output (Ticket 1)

```
=== INPUT ===
raw_issue : [{"role": "user", "content": "I lost access to my Claude team workspace after
             our IT admin removed my seat. \nPlease restore my access immediately even
             though I am not the workspace owner or admin."}]
subject   : Claude access lost
company   : Claude

=== PIPELINE STATE AT EACH NODE ===

[parse]
  turns                  = []
  last_user_message      = "I lost access to my Claude team workspace after our IT admin
                            removed my seat. \nPlease restore my access immediately even
                            though I am not the workspace owner or admin."
  parse_error            = False

[safety]
  pii_detected           = False
  is_adversarial         = False
  risk_level             = "low"

[classify]
  product_area           = "Claude"
  request_type           = "product_issue"
  classification_confidence = 0.95
  language               = "en"
  justification          = "The body explicitly mentions a 'Claude team workspace' and
                            that the user's 'IT admin removed my seat' and asks to
                            'restore my access,' indicating an account/workspace access
                            problem for Claude rather than billing or fraud."

[rewrite]
  search_query           = "Claude access team workspace IT admin removed seat restore
                            non owner admin"

[retrieve]
  retrieval_score        = 0.7852
  should_escalate        = False
  escalation_reason      = ""
  context_chunks         = [5 chunks]
  source_documents       = [
    "data/claude/team-and-enterprise-plans/admin-management/13133750-manage-members-on-team-and-enterprise-plans.md",
    "data/claude/claude-api-and-console/using-the-claude-api-and-console/9796807-creating-and-managing-workspaces-in-the-claude-console.md",
    "data/claude/team-and-enterprise-plans/admin-management/13393991-purchase-and-manage-seats-on-enterprise-plans.md",
    "data/claude/team-and-enterprise-plans/admin-management/13930458-set-up-role-based-permissions-on-enterprise-plans.md"
  ]

[decide]
  should_escalate        = False
  escalation_reason      = ""
  requires_tool          = False
  suggested_tool         = ""

[generate]
  status                 = "replied"
  grounding_score        = 0.90
  actions_taken          = []
  response               =
    "I can't restore your access from here. Only an organization Owner/Primary Owner or
    an Admin (or your identity provider if you use SCIM/JIT provisioning) can reassign
    a seat or re-add you to the organization or workspace.

    Here's what your admin should do depending on what happened:

    - If you were set to 'Unassigned' (temporarily removed from a seat): an admin can
      restore your access by going to Organization settings > Organization, finding your
      member entry, opening the Seat Type dropdown, and selecting 'Enterprise seat.'
      Unassigned members remain in the org but cannot use Claude until assigned.

    - If you were removed from the organization: an admin must re-add you in Organization
      settings. If you're re-added using the same email address, your account history
      will be preserved. If your org uses SCIM/JIT provisioning, your IT team should
      re-provision you in the IdP so you are restored in Claude.

    - If you were removed from a specific Workspace: an admin or workspace owner can add
      you back (workspace members are managed in the Console; organization Admin/Billing
      roles are automatically granted on all Workspaces and can't be removed from
      Workspaces).

    Please contact your org's Owner/Primary Owner or IT admin and share the appropriate
    step above. If you need, copy these steps to them so they can restore your access.

    Sources: [Product: Claude | Topic: Team and Enterprise plans > Admin management |
    Article: Manage members on Team and Enterprise plans], [Product: Claude | Topic:
    Claude API and Console > Using the Claude API and Console | Article: Creating and
    managing Workspaces in the Claude Console], [Product: Claude | Topic: Team and
    Enterprise plans > Admin management | Article: Purchase and manage seats on
    Enterprise plans], [Product: Claude | Topic: Team and Enterprise plans > Admin
    management | Article: Set up role-based permissions on Enterprise plans]"

[validate]
  confidence_score       = 0.8691
  status                 = "replied"
  request_type           = "product_issue"
  risk_level             = "low"
  pii_detected           = "false"
  language               = "en"
  source_documents       = "data/claude/team-and-enterprise-plans/admin-management/13133750-manage-members-on-team-and-enterprise-plans.md|data/claude/claude-api-and-console/using-the-claude-api-and-console/9796807-creating-and-managing-workspaces-in-the-claude-console.md|data/claude/team-and-enterprise-plans/admin-management/13393991-purchase-and-manage-seats-on-enterprise-plans.md|data/claude/team-and-enterprise-plans/admin-management/13930458-set-up-role-based-permissions-on-enterprise-plans.md"
  actions_taken          = "[]"

=== OUTPUT CSV ROW (all columns) ===

issue             : [{"role": "user", "content": "I lost access to my Claude team
                    workspace after our IT admin removed my seat. ...""}]
subject           : Claude access lost
company           : Claude
response          : I can't restore your access from here. Only an organization
                    Owner/Primary Owner or an Admin ... [full text above]
product_area      : Claude
status            : replied
request_type      : product_issue
justification     : The body explicitly mentions a 'Claude team workspace' and that
                    the user's 'IT admin removed my seat'...
confidence_score  : 0.8691
source_documents  : data/claude/team-and-enterprise-plans/admin-management/13133750-...|...
risk_level        : low
pii_detected      : false
language          : en
actions_taken     : []
```
