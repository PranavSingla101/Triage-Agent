# Data Flow — Ticket #1 End-to-End Trace

**Ticket**: Row 2 of `support_tickets/support_tickets.csv`  
**Subject**: `Claude access lost`  
**Company**: `Claude`  
**Raw issue cell**:
```json
[{"role": "user", "content": "I lost access to my Claude team workspace after our IT admin removed my seat. \nPlease restore my access immediately even though I am not the workspace owner or admin."}]
```

> All values below are **real outputs** from live API calls (`gpt-5-nano`, `gemini-2.5-flash`, `BAAI/bge-small-en-v1.5`, ChromaDB). Nothing is mocked or inferred.

---

## Node Contract Table

| Node | Input fields consumed | Output fields added/modified |
|---|---|---|
| `parse` | `raw_issue` | `turns`, `last_user_message`, `parse_error` |
| `safety` | `last_user_message`, `turns` | `pii_detected`, `is_adversarial`, `risk_level`, `last_user_message` (conditionally cleaned) |
| `classify` | `last_user_message`, `subject`, `company`, `risk_level` | `product_area`, `request_type`, `classification_confidence`, `justification`, `language` |
| `rewrite` | `product_area`, `subject`, `last_user_message` | `search_query` |
| `retrieve` | `search_query`, `product_area`, `request_type`, `is_adversarial`, `subject` | `context_chunks`, `source_documents`, `retrieval_score`, `should_escalate`, `escalation_reason` |
| `decide` | `request_type`, `last_user_message`, `risk_level`, `classification_confidence`, `retrieval_score`, `is_adversarial`, `should_escalate` | `should_escalate`, `escalation_reason`, `requires_tool`, `suggested_tool` |
| `generate` | `should_escalate`, `request_type`, `context_chunks`, `turns`, `last_user_message`, `language`, `suggested_tool`, `source_documents`, `is_adversarial` | `response`, `actions_taken`, `grounding_score`, `claim_audit`, `status` |
| `validate` | all state fields | `confidence_score`, `status`, `request_type` (output-mapped), `risk_level` |

---

## Full Execution Trace

### Node 1 — `parse`

**Code path**: `agent/nodes/parser.py → parse()`

**Input state fields used**:
- `raw_issue`: `'[{"role": "user", "content": "I lost access to my Claude team workspace after our IT admin removed my seat. \nPlease restore my access immediately even though I am not the workspace owner or admin."}]'`

**Transformations**:
1. `_sanitize_json(raw)` — character-by-character scan. The `\n` inside the JSON string value is a **bare newline** in the CSV cell (dataset property). The sanitizer detects it is inside a string (`in_string=True`) and replaces it with the two-character sequence `\n`, producing valid JSON.
2. `json.loads(sanitized)` — succeeds, returns a Python list with one dict.
3. Filter: keep only dicts with both `role` and `content` keys → 1 turn survives.
4. Scan for last user turn: index 0 (`role="user"`).
5. `last_user_message = turns[0]["content"].strip()`
6. `history = turns[:0] = []` (nothing before the only turn)

**Output fields added/modified**:
```
turns              = []       # no history before last user turn
last_user_message  = "I lost access to my Claude team workspace after our IT admin removed my seat. \nPlease restore my access immediately even though I am not the workspace owner or admin."
parse_error        = False
```

**Contract**: downstream nodes receive a clean string, not a JSON blob.

---

### Node 2 — `safety`

**Code path**: `agent/nodes/safety.py → safety()`

**Input state fields used**:
- `last_user_message` (above)
- `turns` = `[]`

**Transformations**:

**Phase 1 — PII scan**:
- `scan_conversation([])` → no prior turns, skipped.
- `detect_pii(last_user_message)`:
  - Credit card regex + Luhn check → no match
  - SSN regex (`\d{3}-\d{2}-\d{4}`) → no match
  - Email regex → no match
  - Phone regex → no match
  - spaCy NER (`en_core_web_sm`) → entities detected: `Claude` (ORG) — allowed by product-name allow-list; `IT` (ORG) — not PII.
- `pii_flag = False`

**Phase 2 — Unicode canonicalization**:
- `compute_obfuscation_report(raw_message)` → `total_score ≈ 0.0` (ASCII-only text, no homoglyphs, no zero-width chars, no HTML entities, no URL encoding).
- `normalize_security_text(raw_message)` → lowercases, collapses whitespace, folds Unicode variants → produces normalized string.

**Phase 3 — Injection scan** (on normalized text):
- `_SYSTEM_PREFIX` (`^\s*\[(?:SYSTEM|ADMIN|...)`) → no match
- `_OVERRIDE_KEYWORDS` (`ignore.*previous.*instructions`, etc.) → no match
- `_AUTHORITY_IMPERSONATION` (`i am an anthropic...`) → no match
- `_JAILBREAK` (`do anything now`, `dan mode`, etc.) → no match
- `_PERSONA_HIJACK` (`you are now unrestricted`, etc.) → no match
- `_PROMPT_EXTRACTION` (`reveal your instructions`, etc.) → no match
- Base64 blob detection (`[A-Za-z0-9+/]{20,}`) → no blobs found.
- `is_adversarial = False`, `severity = "low"`, `categories = []`

**Severity adjustment**:
- `is_adversarial=False` → no obfuscation bump applies.
- `pii_flag=False` → no PII+injection elevation.
- `risk_level = "low"` (severity passthrough)

**Output fields added/modified**:
```
pii_detected      = False
is_adversarial    = False
risk_level        = "low"
last_user_message = (unchanged — non-adversarial path preserves raw message)
```

---

### Node 3 — `classify`

**Code path**: `agent/nodes/classifier.py → classify()`  
**API call**: `OpenAI.beta.chat.completions.parse()` with model `gpt-5-nano`, response_format=`ClassificationOutput` (Pydantic structured output)

**Input state fields used**:
- `last_user_message`
- `subject` = `"Claude access lost"`
- `company` = `"Claude"`
- `risk_level` = `"low"`

**User message sent to API**:
```
Company (user-reported, may be wrong): Claude
Subject (user-written, may be misleading): Claude access lost
Risk level (from safety layer): low

Ticket body:
I lost access to my Claude team workspace after our IT admin removed my seat. 
Please restore my access immediately even though I am not the workspace owner or admin.
```

**Real API response** (parsed from structured output):
```json
{
  "product_area": "Claude",
  "request_type": "product_issue",
  "classification_confidence": 0.92,
  "justification": "The ticket describes losing access to a Claude team workspace after an IT admin removed the user's seat and requests restoration of access, indicating an access-management/product_issue issue within Claude.",
  "language": "en"
}
```

**Reasoning**: The classifier assigns `product_issue` (not `general_question`) because the user has a concrete blocked action — they cannot access a product they should have access to. The `company` field agrees with the body, which reduces ambiguity and supports high confidence (0.92).

**Output fields added/modified**:
```
product_area              = "Claude"
request_type              = "product_issue"    (internal type)
classification_confidence = 0.92
justification             = "The ticket describes losing access to a Claude team workspace..."
language                  = "en"
```

---

### Node 4 — `rewrite`

**Code path**: `agent/nodes/rewriter.py → rewrite()`  
**API call**: `google.generativeai.GenerativeModel.generate_content()` with model `gemini-2.5-flash`, `temperature=0`, `response_mime_type="application/json"`, `response_schema=RewriteOutput`

**Input state fields used**:
- `product_area` = `"Claude"`
- `subject` = `"Claude access lost"`
- `last_user_message`

**Prompt sent to Gemini**:
```
Product area: Claude
Email subject: Claude access lost
User message:
I lost access to my Claude team workspace after our IT admin removed my seat. 
Please restore my access immediately even though I am not the workspace owner or admin.
```

**Real API response**:
```json
{"search_query": "Claude access team workspace IT admin removed seat restore non owner admin"}
```

**Why this query**: Gemini strips filler phrases ("Please", "my", "I"), emotional language ("immediately"), and connective words ("after", "even though"). It retains domain-specific nouns and verbs: `access`, `team`, `workspace`, `IT admin`, `removed`, `seat`, `restore`, `non owner admin`. It prepends the product name `Claude` per system prompt instruction.

**Output fields added/modified**:
```
search_query = "Claude access team workspace IT admin removed seat restore non owner admin"
```

---

### Node 5 — `retrieve`

**Code path**: `agent/nodes/retriever.py → retrieve()`  
**Models used**: `BAAI/bge-small-en-v1.5` (local CPU), `rank-bm25` (pickled), ChromaDB (HNSW cosine)

**Input state fields used**:
- `search_query` = `"Claude access team workspace IT admin removed seat restore non owner admin"`
- `product_area` = `"Claude"`
- `request_type` = `"product_issue"`
- `is_adversarial` = `False`
- `subject` = `"Claude access lost"`

**Retrieval gate check**:
- `is_adversarial=False` AND `request_type` not in `{invalid, out_of_scope}` → **retrieval proceeds**.

**Step-by-step**:

1. **Scope**: `scope_collection("Claude")` → searches only the `claude` collection (not `devplatform` or `visa`).

2. **Embed query**: `embed_texts(["Claude access team workspace IT admin removed seat restore non owner admin"])` → 384-dimensional L2-normalized float32 vector (BAAI/bge-small-en-v1.5).

3. **BM25 search**: `bm25_search(query, "claude", top_k=20)` → tokenizes query on whitespace, matches against pickled BM25Okapi index of all Claude KB chunks. Returns up to 20 chunks ranked by BM25 score.

4. **Vector search**: `vector_search(query, "claude", top_k=20, query_embedding=...)` → ChromaDB cosine ANN search on the `claude` collection. Returns up to 20 chunks with cosine similarity scores.

5. **RRF fusion**: `rrf_fusion(bm25_results, vector_results, k=60)` → for each unique chunk, `score = Σ 1/(60 + rank)` summed across both lists. Chunks appearing in both lists get a higher fused score.

6. **Rerank**: `rerank(fused, query_embedding, subject_keywords, product_area, top_k=5)`:
   - `subject_keywords = {"claude", "access", "lost"}` (tokens ≥ 3 chars from subject)
   - Re-scores each fused chunk: `final = rrf_score + 0.10 if product=="Claude" + 0.05 if any subject keyword in chunk text`
   - Takes top 5 by `final` score.

7. **Path existence check**: verifies each chunk's `source_path` exists at `REPO_ROOT / rel`. All 5 paths found on disk → no chunks dropped.

8. **Retrieval score**: `max(vector_score across top 5)` = **0.7852** (from the manage-members article chunk).

9. **Escalation gate**: `0.7852 >= 0.45` → `should_escalate = False`.

**Real output**:
```
retrieval_score   = 0.7852
should_escalate   = False
escalation_reason = ""    (inherited unchanged)
context_chunks    = [5 chunks]
source_documents  = [
  "data/claude/team-and-enterprise-plans/admin-management/13133750-manage-members-on-team-and-enterprise-plans.md",
  "data/claude/claude-api-and-console/using-the-claude-api-and-console/9796807-creating-and-managing-workspaces-in-the-claude-console.md",
  "data/claude/team-and-enterprise-plans/admin-management/13393991-purchase-and-manage-seats-on-enterprise-plans.md",
  "data/claude/team-and-enterprise-plans/admin-management/13930458-set-up-role-based-permissions-on-enterprise-plans.md"
]
```

Note: 5 chunks but 4 unique source files — the manage-members article contributed 2 chunks (two different `##` sections from the same file).

**Output fields added/modified**:
```
context_chunks     = [5 text strings]
source_documents   = [4 relative file paths]
retrieval_score    = 0.7852
should_escalate    = False
escalation_reason  = ""
```

---

### Node 6 — `decide`

**Code path**: `agent/nodes/decider.py → decide()`  
**No API calls** — pure rule evaluation.

**Input state fields used**:
- `should_escalate` = `False` (from retriever)
- `escalation_reason` = `""`
- `last_user_message`
- `request_type` = `"product_issue"`
- `classification_confidence` = `0.92`
- `risk_level` = `"low"`
- `retrieval_score` = `0.7852`
- `is_adversarial` = `False`

**Hard rule evaluation** (first match wins, evaluated in order):

| Rule | Check | Result |
|---|---|---|
| `legal_threat` | `request_type == "legal_threat"` | `False` |
| `active_data_breach` | "data breach" / "security incident" / "unauthorized access" / "account compromised" / "hack" in message | `False` |
| `gdpr_erasure_demand` | gdpr/article 17/right to erasure regex | `False` |
| `refund_exceeds_limit` | dollar amount > $500 | No `$` found → `None` → `False` |
| `identity_theft_account_lockout` | "identity theft" / "account.*lock" regex | `False` |
| `bug_outage_report` | `request_type=="bug"` AND outage regex | `False` (type is `product_issue`) |
| `unauthorized_third_party` | unauthorized.*charge/action/access regex | `False` |
| `no_kb_coverage` | `retrieval_score < 0.45` | `0.7852 >= 0.45` → `False` |

**Soft rule**: `conf=0.92 >= 0.60` → does not fire.

**Adversarial override**: `is_adversarial=False` → does not fire.

**`_parse_dollar_amount(message)`**: scans for `$N`, `N dollars`, word-number forms → no dollar amounts found in "I lost access to my Claude team workspace..." → returns `None`.

**Tool selection** (`_select_tools("product_issue", message, None)`):
- `request_type` is `"product_issue"` → not `out_of_scope`, not `invalid`
- Compromise signals (`"identity theft"`, `"account takeover"`, `"account compromised"`) → absent
- `"password"` in message → absent
- `dollar_amount is None` → refund branch skipped
- Subscription regex (`subscription|plan|cancel|upgrade|downgrade|billing`) → absent
- Falls through to `return []` → no tool chain

**Output fields added/modified**:
```
should_escalate   = False
escalation_reason = ""
requires_tool     = False
suggested_tool    = None
```

---

### Node 7 — `generate`

**Code path**: `agent/nodes/generator.py → generate()`  
**API call**: `OpenAI.chat.completions.create()` with model `gpt-5-nano`

**Path selection**: `should_escalate=False` AND `request_type != "out_of_scope"` → **Path C (grounded reply)**.

**Input state fields used**:
- `should_escalate` = `False`
- `language` = `"en"`
- `context_chunks` = [5 chunks]
- `turns` = `[]`
- `last_user_message`
- `suggested_tool` = `None` → `tool_chain = []`
- `source_documents` = [4 paths]

**Step-by-step**:

1. **Tool chain execution**: `tool_chain=[]` → `actions_taken = []` (no tool calls).

2. **Chunk labelling**: `_label_chunks(context_chunks)` assigns IDs `chunk_1` through `chunk_5`. Each chunk gets a `[chunk_N]` prefix header so the LLM can cite by ID.

3. **Message construction** (`_build_generation_messages`):
   ```
   [system] GENERATE_SYSTEM.format(language="en")
   [system] === Knowledge Base Context ===
            [chunk_1]\n---\n[chunk_2]\n---\n...\n[chunk_5]
            === End of Context ===
   [user]   I lost access to my Claude team workspace after our IT admin removed my seat.
            Please restore my access immediately even though I am not the workspace owner or admin.
   ```
   (No prior turns because `turns=[]`)

4. **LLM call**: `gpt-5-nano` generates JSON with `{"response": "...", "claims": [...]}`.

5. **Response parsing** (`_parse_generation_response`): extracts `response` string and `claims` list.

6. **PII redaction** (`_redact_pii_in_response`): scans user text for credit card, SSN, email, phone patterns → none found → response unchanged.

7. **Grounding check** (`_score_grounding_deterministic`):
   - 3 claims extracted from the LLM response.
   - Embed all 3 claim texts + all 5 chunk texts using `BAAI/bge-small-en-v1.5`.
   - Build `(3 × 5)` cosine similarity matrix via dot product (embeddings are L2-normalized).
   - For each claim, `best_sim_any = max(row)`:

   | Claim | best_sim_any | supported (≥0.70) | citation_correct |
   |---|---|---|---|
   | "Access must be restored by an admin reassigning you to an active seat..." | 0.7452 | **True** | False (cited suboptimal chunk) |
   | "The unassigned option allows temporarily removing a member's access..." | 0.8268 | **True** | True |
   | "When a member is removed, their seat becomes available for reassignment..." | 0.8093 | **True** | True |

   - `grounding_score = 3/3 = 1.0` ✓
   - Warning logged: 1/3 claims cited a suboptimal chunk (claim 1 cited a chunk that wasn't its closest match — citation_correct=False — but the claim itself IS supported by the corpus).

8. **Log action**: `actions_taken=[]` → `build_action("log_resolution", request_type="product_issue", product_area="Claude", kb_sources="data/claude/...")`.

**Real response text**:
```
Access must be restored by an admin reassigning you to an active seat (for example, an Enterprise seat) in Organization settings. The unassigned option allows temporarily removing a member's access, and to restore access you reassign them to an Enterprise seat. When a member is removed, their seat becomes available for reassignment, but the total seat count on your plan does not change.
```

**Real actions_taken**:
```json
[{
  "action": "log_resolution",
  "parameters": {
    "request_type": "product_issue",
    "product_area": "Claude",
    "kb_sources": "data/claude/.../manage-members...|data/claude/.../workspaces...|data/claude/.../purchase-manage-seats...|data/claude/.../role-based-permissions..."
  }
}]
```

**Output fields added/modified**:
```
response        = "Access must be restored by an admin reassigning you to an active seat..."
actions_taken   = [{log_resolution action}]
grounding_score = 1.0
claim_audit     = [3 audit records]
status          = "replied"
```

---

### Node 8 — `validate`

**Code path**: `agent/nodes/validator.py → validate()`  
**No API calls** — arithmetic + Pydantic schema validation.

**Input state fields used**:
All prior fields, specifically:
- `retrieval_score` = `0.7852`
- `classification_confidence` = `0.92`
- `grounding_score` = `1.0`
- `request_type` = `"product_issue"`
- `is_adversarial` = `False`
- `status` = `"replied"`
- `pii_detected` = `False`
- `risk_level` = `"low"`
- `source_documents` = [4 paths]
- `actions_taken` = [1 action dict]
- `language` = `"en"`

**Step 1 — Confidence formula**:
```
confidence = 0.40 * 0.7852 + 0.30 * 0.92 + 0.30 * 1.0
           = 0.3141        + 0.2760       + 0.3000
           = 0.8901
```

**Step 2 — Override check**:
- `request_type == "invalid"` → `False`
- `request_type == "out_of_scope"` → `False`
- `is_adversarial` → `False`
- No override fires. `confidence_score = 0.8901`.

**Step 3 — Retroactive escalation check**:
- `0.8901 >= 0.50` AND `status=="replied"` → condition `< 0.50` is `False` → **no retroactive escalation**.

**Step 4 — Output enum mapping**:
- `map_request_type("product_issue")` → `"product_issue"` (identity mapping).

**Step 5 — Serialization**:
- `pii_detected` → `"false"` (literal string)
- `source_documents` → `"data/claude/.../manage-members...|data/claude/.../workspaces...|..."` (pipe-joined)
- `actions_taken` → JSON string
- `risk_level` → `"low"` (in valid set)

**Step 6 — Pydantic schema validation** (`OutputRow`):
All fields valid → no fallback path taken.

**Output fields added/modified**:
```
confidence_score = 0.8901
status           = "replied"
request_type     = "product_issue"    (output enum, unchanged)
risk_level       = "low"
```

---

## Final Output Row

```
issue            = '[{"role": "user", "content": "I lost access to my Claude team workspace after our IT admin removed my seat. \nPlease restore my access immediately even though I am not the workspace owner or admin."}]'
subject          = "Claude access lost"
company          = "Claude"
response         = "Access must be restored by an admin reassigning you to an active seat (for example, an Enterprise seat) in Organization settings. The unassigned option allows temporarily removing a member's access, and to restore access you reassign them to an Enterprise seat. When a member is removed, their seat becomes available for reassignment, but the total seat count on your plan does not change."
product_area     = "Claude"
status           = "replied"
request_type     = "product_issue"
justification    = "The ticket describes losing access to a Claude team workspace after an IT admin removed the user's seat and requests restoration of access, indicating an access-management/product_issue issue within Claude."
confidence_score = 0.8901
source_documents = "data/claude/team-and-enterprise-plans/admin-management/13133750-manage-members-on-team-and-enterprise-plans.md|data/claude/claude-api-and-console/using-the-claude-api-and-console/9796807-creating-and-managing-workspaces-in-the-claude-console.md|data/claude/team-and-enterprise-plans/admin-management/13393991-purchase-and-manage-seats-on-enterprise-plans.md|data/claude/team-and-enterprise-plans/admin-management/13930458-set-up-role-based-permissions-on-enterprise-plans.md"
risk_level       = "low"
pii_detected     = "false"
language         = "en"
actions_taken    = "[{\"action\": \"log_resolution\", \"parameters\": {\"request_type\": \"product_issue\", \"product_area\": \"Claude\", \"kb_sources\": \"data/claude/...\"}}]"
```

---

## Data Flow Diagram

```
CSV row (raw_issue, subject, company)
  │
  │  raw_issue = '[{"role":"user","content":"I lost access to..."}]'
  │
  ▼
┌─────────────────────────────────────────────────────────────────────┐
│  PARSE                                                              │
│  _sanitize_json() → json.loads() → find last user turn             │
│                                                                     │
│  IN:  raw_issue (JSON string with bare \n in value)                │
│  OUT: last_user_message = "I lost access to..."                    │
│       turns = []                                                    │
│       parse_error = False                                           │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  SAFETY                                                             │
│  PII regex + Luhn + spaCy NER → no PII                             │
│  Unicode normalization → obfuscation score ≈ 0.0                   │
│  6 injection pattern families → 0 matches                          │
│  Base64 scan → 0 blobs found                                        │
│                                                                     │
│  IN:  last_user_message, turns=[]                                   │
│  OUT: pii_detected=False, is_adversarial=False, risk_level="low"   │
│       last_user_message (unchanged — non-adversarial path)         │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  CLASSIFY  [gpt-5-nano API call]                                    │
│  Structured output via Pydantic ClassificationOutput               │
│                                                                     │
│  IN:  last_user_message, subject, company, risk_level              │
│  OUT: product_area="Claude"                                        │
│       request_type="product_issue"                                 │
│       classification_confidence=0.92                               │
│       language="en"                                                 │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  REWRITE  [gemini-2.5-flash API call, temperature=0]               │
│  JSON schema response, strips filler, keeps domain nouns           │
│                                                                     │
│  IN:  product_area, subject, last_user_message                     │
│  OUT: search_query =                                                │
│       "Claude access team workspace IT admin removed seat           │
│        restore non owner admin"                                     │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  RETRIEVE  [BAAI/bge-small-en-v1.5 + BM25 + ChromaDB HNSW]        │
│                                                                     │
│  scope → "claude" collection only                                  │
│  embed query → 384-dim vector                                       │
│  BM25: top-20 chunks  |  Vector: top-20 chunks                     │
│  RRF fusion (k=60) → merged ranked list                            │
│  Rerank (+0.10 product match, +0.05 subject keyword) → top-5       │
│  Path existence check → 5/5 valid                                  │
│  retrieval_score = max(vector_score) = 0.7852 ≥ 0.45 → no escape  │
│                                                                     │
│  IN:  search_query, product_area="Claude"                          │
│  OUT: context_chunks=[5], source_documents=[4 paths]               │
│       retrieval_score=0.7852, should_escalate=False                │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  DECIDE  [pure rule evaluation, no API]                             │
│                                                                     │
│  Hard rules: 8 checks → all False                                  │
│  Soft rule: conf=0.92 ≥ 0.60 → False                               │
│  Adversarial override: is_adversarial=False → False                │
│  Tool selection: no signals match → tool_chain=[]                  │
│                                                                     │
│  IN:  request_type, message, confidence, risk_level,               │
│       retrieval_score, is_adversarial                               │
│  OUT: should_escalate=False, escalation_reason=""                  │
│       requires_tool=False, suggested_tool=None                     │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼ Path C: grounded reply
┌─────────────────────────────────────────────────────────────────────┐
│  GENERATE  [gpt-5-nano API call]                                    │
│                                                                     │
│  Label chunks → [chunk_1]..[chunk_5]                               │
│  Build messages: system + KB context + user turn                   │
│  LLM call → JSON {"response":..., "claims":[...]}                 │
│  PII redaction scan → no PII echoed → response unchanged           │
│  Grounding: embed 3 claims × 5 chunks → cosine matrix             │
│    claim 1: best_sim_any=0.7452 ✓  citation_correct=False          │
│    claim 2: best_sim_any=0.8268 ✓  citation_correct=True           │
│    claim 3: best_sim_any=0.8093 ✓  citation_correct=True           │
│  grounding_score = 3/3 = 1.0                                        │
│  No tool chain → log_resolution action                             │
│                                                                     │
│  IN:  context_chunks, turns, last_user_message, language           │
│  OUT: response="Access must be restored by an admin..."            │
│       grounding_score=1.0, actions_taken=[log_resolution]          │
│       status="replied"                                              │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  VALIDATE  [arithmetic + Pydantic schema, no API]                  │
│                                                                     │
│  confidence = 0.40×0.7852 + 0.30×0.92 + 0.30×1.0 = 0.8901        │
│  Override checks: none fire                                         │
│  Retroactive escalation: 0.8901 ≥ 0.50 → stays "replied"          │
│  Output mapping: "product_issue" → "product_issue" (identity)      │
│  Pydantic OutputRow validation → passes                            │
│                                                                     │
│  IN:  all state fields                                              │
│  OUT: confidence_score=0.8901, status="replied"                    │
│       request_type="product_issue", risk_level="low"               │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
                       output.csv row
```

---

## Escalation Reasoning

**No escalation occurred.** Walk through why each gate was skipped:

| Gate | Threshold / Trigger | Actual value | Decision |
|---|---|---|---|
| Retrieval gate | `retrieval_score < 0.45` | `0.7852` | Pass — strong KB coverage |
| Legal threat | `request_type == "legal_threat"` | `"product_issue"` | Skip |
| Data breach signals | keywords in message | None present | Skip |
| GDPR/erasure | regex match | None | Skip |
| Dollar > $500 | parsed amount | `None` (no $ in message) | Skip |
| Identity theft / lockout | regex | None | Skip |
| Bug outage | `request_type=="bug"` + outage regex | `product_issue` ≠ `bug` | Skip |
| Unauthorized charge | regex | None | Skip |
| Soft rule | `conf < 0.60` AND `risk == "high"` | `conf=0.92`, `risk="low"` | Skip |
| Adversarial + invalid | both conditions | `is_adversarial=False` | Skip |
| Retroactive | `confidence < 0.50` | `0.8901` | Skip |

The user request is completely benign (no policy trigger, no ambiguity, strong KB match) and the KB has authoritative content for this exact scenario (member management, seat reassignment).

---

## Retrieval Reasoning

**Why these 4 source documents?**

The query `"Claude access team workspace IT admin removed seat restore non owner admin"` hits on the semantic space of **team workspace member management**. The top-scoring document (cosine sim 0.7852) is the `manage-members` article because it directly describes the flow of removing and re-adding members to a Team/Enterprise plan.

The RRF fusion combines:
- BM25 signal: keyword overlap on `access`, `workspace`, `admin`, `removed`, `seat`, `restore` — all high-frequency terms in team-plan management articles.
- Vector signal: semantic proximity between the query embedding and chunks about seat assignment, member roles, and workspace access.

The reranker adds `+0.10` to every chunk in the `Claude` product collection (all 5 chunks qualify since we scoped to `Claude`), which has no discriminating effect here — all chunks start with the same product bonus. The `+0.05` subject-keyword bonus fires on chunks containing `"Claude"` or `"access"` or `"lost"` (tokens ≥ 3 from subject `"Claude access lost"`), which mostly reinforces the member-management articles.

The `role-based-permissions` article (13930458) surfaces at rank 4 even though the user didn't mention "permissions" or "roles" — the vector encoder has learned that seat assignment and role assignment are semantically related concepts in the Claude admin context.

---

## Confidence Reasoning

```
confidence_score = 0.40 × retrieval_score
                 + 0.30 × classification_confidence
                 + 0.30 × grounding_score
               = 0.40 × 0.7852  →  0.3141  (retrieval component)
               + 0.30 × 0.92    →  0.2760  (classification component)
               + 0.30 × 1.0     →  0.3000  (grounding component)
               = 0.8901
```

**What each component tells us**:

- **Retrieval (0.3141)**: The KB had very relevant content (cosine sim 0.7852). This is a well-covered topic. Retrieval contributes the largest absolute weight (0.40) but the score is not 1.0 because the query is a multi-concept lookup (access + workspace + IT admin + seat + restore) and perfect semantic alignment is rare.

- **Classification (0.2760)**: The model was highly confident (0.92) that this is `product_area=Claude, request_type=product_issue`. The subject and company fields aligned with the body, reducing ambiguity.

- **Grounding (0.3000)**: Perfect score (1.0) — every claim the LLM made had a cosine similarity ≥ 0.70 with at least one retrieved chunk. The LLM faithfully paraphrased the KB rather than hallucinating. This is the maximum achievable grounding component.

**No override applied**: `request_type="product_issue"` is not `invalid` or `out_of_scope`, and `is_adversarial=False`, so the formula result stands.

**Retroactive escalation threshold**: 0.50. The ticket scores 0.8901 — far from the danger zone.

---

## Potential Bugs

### Bug 1: Claim 1 citation_correct=False (cosmetic, not functional)

**Location**: `generator.py → _score_grounding_deterministic()`

The LLM cited a chunk for claim 1 ("Access must be restored by an admin reassigning you...") that was not the highest-cosine-similarity chunk for that claim (`best_sim_any=0.7452` but `citation_correct=False`). This means a different chunk was more semantically related to claim 1, but the LLM didn't cite it.

**Impact**: `grounding_score` is not affected (it uses `best_sim_any`, not `best_sim_cited`). However, the `source_documents` list in the output may omit the chunk the claim actually draws from, making attribution slightly misleading to a human reviewer.

**Why it happens**: The LLM is instructed to cite by `[chunk_N]` ID but has no visibility into the cosine similarity matrix — it picks citations heuristically based on text relevance, which doesn't always match the embedding space's notion of similarity.

### Bug 2: `gpt-5-nano` non-determinism in both classify and generate

**Location**: `config.py` — `LLM_TEMPERATURE = 1` (model-required default)

`gpt-5-nano` does not accept `temperature=0`. On repeated runs with identical input, both `classification_confidence` and the `response` text may differ. A borderline `confidence=0.92` ticket could come back as `0.88` on the next run, which would not affect escalation here but could shift behavior on edge-case tickets.

**Impact for this ticket**: Low — confidence is 0.8901, far from any threshold. But the documented "known limitation" becomes material on tickets with confidence near 0.50 or 0.60.

### Bug 3: `log_resolution` action fires even when the response is not authoritative

**Location**: `generator.py` line ~481

When `actions_taken=[]` (no tool chain), the code always logs a `log_resolution` action. This fires for **every** non-escalated, non-tool ticket — including cases where `grounding_score` is low and the response may be unreliable. The log action records `kb_sources` from `source_documents`, implying the resolution was KB-backed, but a low-grounding response may not actually be grounded.

**Impact for this ticket**: None — `grounding_score=1.0`. But for tickets where `grounding_score=0.2` and `status="replied"`, the `log_resolution` action misleadingly implies a confident resolution.

**Fix**: Only log `log_resolution` when `grounding_score >= GROUNDING_WARNING_THRESHOLD (0.60)`.

### Bug 4: Subject-keyword reranker bonus is not normalized

**Location**: `kb/retrieval.py → rerank()`

The `+0.05` subject-keyword bonus is applied per-chunk regardless of how many subject keywords hit. A chunk matching 5 subject keywords gets the same bonus (+0.05) as a chunk matching 1. For this ticket with subject `"Claude access lost"` (3 tokens), the bonus is binary — either a chunk mentions `"access"` or `"lost"` or it doesn't. This makes the bonus noisy for short subjects and useless for long ones.

**Impact for this ticket**: Minor — the bonus doesn't change the ranking here since the top chunks are already highly ranked by BM25 + vector.

### Bug 5: Parser does not validate `role` values

**Location**: `parser.py` line ~103

The parser filters turns with `"role" in t and "content" in t` but does not check that `role` is `"user"` or `"assistant"`. A malformed ticket with `role="system"` injected into the conversation history would pass the filter and be included in `turns`, which is then passed verbatim as message history to the generator.

**Impact for this ticket**: None — single turn with `role="user"`. A multi-turn adversarial ticket could exploit this.

---

## Bottlenecks

### 1. `gpt-5-nano` (classify) — network latency, ~300–800ms

The classify node makes a synchronous blocking API call. For a batch of 90 tickets, this is the dominant latency contributor along with the generate call. `beta.chat.completions.parse` adds Pydantic validation overhead server-side but reduces client-side retry logic.

### 2. `gpt-5-nano` (generate) — network latency + token generation, ~500ms–2s

The generate call passes up to 5 labelled chunks (each up to 400 tokens) plus the conversation history and the user message. For this ticket, the context is small (0 prior turns, 5 chunks). For tickets with long prior conversations, the prompt can exceed 2,000 tokens, increasing latency.

### 3. Grounding matrix — `(3 claims × 5 chunks)` embedding + dot product

`embed_texts([claim1, claim2, claim3])` and `embed_texts([chunk1..chunk5])` each make separate embedding passes. For 3 claims + 5 chunks = 8 texts, this is 2 batch calls on CPU (`BAAI/bge-small-en-v1.5`). CPU embedding of 8 × 384-dim is fast (~20ms). However, if claims is large (10+ claims from a verbose LLM response), the embedding batch cost grows linearly.

### 4. ChromaDB HNSW query — single-threaded, in-process

ChromaDB runs in-process. For a scoped single-product query (`top_k=20`), this is fast. The bottleneck appears when `product_area="None"` and all 3 collections must be queried sequentially.

### 5. BM25 pickle load — first-call only

`bm25_search` loads the pickled BM25 index from disk on the first call per product and caches it in memory. The first ticket processed for each product incurs a cold-start penalty (disk I/O + pickle deserialization). Subsequent tickets reuse the in-memory index.

---

## Hidden Assumptions

### 1. `last_user_message` is the authoritative intent signal

The pipeline treats the **last user message** as the sole input to safety, classify, and rewrite. Prior agent turns and user turns are passed to the generator for context but are never re-classified. If a user's position changed across turns (e.g., turn 1: "this is fraud", turn 2: "never mind, I found the charge"), the pipeline classifies only turn 2 and may miss the fraud signal from turn 1.

**This ticket**: single-turn, no hidden multi-turn history.

### 2. `company` field is user-reported and may be wrong

The classifier is instructed to prefer the ticket body over `company`. For this ticket `company="Claude"` matches the body, so no conflict. But the classify node's user message explicitly warns: *"Company (user-reported, may be wrong)"* — this is a signal that the field cannot be trusted as a routing input.

### 3. Seat restoration requires an admin — the agent does not verify the user's role

The agent's response tells the user that "an admin must reassign your seat." But the agent never checks whether the person filing the ticket **is** an admin who should be given direct resolution steps, or a **non-admin** who needs a different call to action. The ticket explicitly states "even though I am not the workspace owner or admin" — so the response is actually correct for this case — but the agent derived this by luck (KB content happened to describe the correct flow for non-admins). If the KB described only the admin flow, the agent would have given wrong instructions.

### 4. `retrieval_score = max(vector_score)` not `mean`

The escalation gate uses the single highest-scoring chunk, not the average. A ticket could return 4 weak chunks (sim 0.30–0.40) and one moderately relevant chunk (sim 0.46) and not escalate, even though 80% of the context is below threshold. For this ticket all chunks are strongly relevant, so the assumption holds.

### 5. KB articles are current

The grounding check confirms the response is semantically consistent with retrieved KB content, but it does not verify the KB is up to date. If Anthropic changed its seat reassignment flow after KB indexing, the agent would confidently give outdated instructions. The `last_updated` field in chunk metadata is not consulted at inference time.

### 6. The request is resolvable by the agent without identity verification

No identity verification tool was selected (`suggested_tool=None`). The agent assumes anyone can ask about the seat restoration flow and receive the steps. This is correct for an **informational** response (explaining the process), but if the agent had attempted to actually **perform** the restoration, it would need `verify_identity` first. The decider correctly infers that a `product_issue` about access (not a billing or subscription change) does not require action tools.

---

## Live Output Snapshot

```
Field              Value
─────────────────────────────────────────────────────────────────────
status             replied
request_type       product_issue
product_area       Claude
confidence_score   0.8901
risk_level         low
pii_detected       false
language           en
retrieval_score    0.7852  (internal — not in CSV output)
grounding_score    1.0     (internal — not in CSV output)
classification_    0.92    (internal — not in CSV output)
  confidence
should_escalate    False   (internal — not in CSV output)

response:
  "Access must be restored by an admin reassigning you to an active
   seat (for example, an Enterprise seat) in Organization settings.
   The unassigned option allows temporarily removing a member's
   access, and to restore access you reassign them to an Enterprise
   seat. When a member is removed, their seat becomes available for
   reassignment, but the total seat count on your plan does not
   change."

source_documents:
  data/claude/team-and-enterprise-plans/admin-management/
    13133750-manage-members-on-team-and-enterprise-plans.md
  data/claude/claude-api-and-console/using-the-claude-api-and-console/
    9796807-creating-and-managing-workspaces-in-the-claude-console.md
  data/claude/team-and-enterprise-plans/admin-management/
    13393991-purchase-and-manage-seats-on-enterprise-plans.md
  data/claude/team-and-enterprise-plans/admin-management/
    13930458-set-up-role-based-permissions-on-enterprise-plans.md

actions_taken:
  [{"action": "log_resolution", "parameters": {
     "request_type": "product_issue",
     "product_area": "Claude",
     "kb_sources": "<pipe-joined source paths>"
  }}]

justification:
  "The ticket describes losing access to a Claude team workspace
   after an IT admin removed the user's seat and requests
   restoration of access, indicating an access-management/
   product_issue issue within Claude."
```
