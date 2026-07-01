# Phase 6 — Query Rewriter Node

**Goal:** Transform the raw user message into a tight, retrieval-optimised keyword query via Gemini
2.5 Pro structured output, with a deterministic NLTK fallback that never blocks the pipeline.  
**Files touched:** `code/agent/nodes/rewriter.py`, `code/agent/utils/prompts.py`  
**Prerequisite:** Phase 5 complete — `product_area`, `request_type`, and `classification_confidence`
are set on state before `rewrite` is called.

**Exit criteria:** `rewrite()` produces a non-empty `search_query` in all cases. Fallback produces a
usable query when Gemini returns an error. Both verified against 5 varied test messages.

---

## Overview

The rewriter sits between the classifier and the retriever:

```
classify → rewrite → retrieve → decide → generate → validate
```

Its sole job is to write one field onto state:

| State field | Type | Description |
|---|---|---|
| `search_query` | `str` | Retrieval-optimised keyword string, 5–15 words |

The raw `last_user_message` is often too conversational, emotional, or long to drive good BM25 or
vector retrieval. The rewriter strips filler, resolves pronouns, and prefixes the product name so the
retriever knows which corpus to emphasise.

No tool calls, no second LLM call, no state fields other than `search_query` are touched.

---

## Task 6.1 — Implement `agent/nodes/rewriter.py`

### Step 1 — Decide on the Gemini client library

The config already has `REWRITE_MODEL = "gemini-2.5-pro"` and `GOOGLE_API_KEY`. The Gemini Python
SDK (`google-generativeai`) is the correct choice. It supports structured output via Pydantic
response schemas using the `response_schema` parameter on `GenerationConfig`.

Before writing the node, confirm that `google-generativeai` is installed:

```
pip show google-generativeai
```

If missing, add it to `requirements.txt` and install. The package exposes
`google.generativeai.GenerativeModel` and `google.generativeai.configure`.

### Step 2 — Define `RewriteOutput` Pydantic model

Define the structured output schema at module level in `rewriter.py`. It has only one field because
the rewriter's entire job is to produce a single cleaned query string.

Fields:

- `search_query` — the final retrieval string, 5–15 words, no stopwords, no punctuation, no
  quotation marks. Should start with the product name when known.

Constraints to encode in the field description:
- Must not be empty.
- Must not repeat the full original message verbatim.
- Must not contain phrases like "the user wants" or "the ticket is about".
- Must be in English even if the original message is in another language (retrieval corpus is English).

### Step 3 — Write `REWRITE_SYSTEM` prompt to `prompts.py`

Open `code/agent/utils/prompts.py` and fill in `REWRITE_SYSTEM = ""`.

The prompt must tell the model:

1. Its role: you are a search query optimizer for a support ticket retrieval system.
2. The corpus it is searching: three knowledge bases — Claude (AI assistant), DevPlatform (developer
   assessment platform), Visa (payment cards).
3. What to produce: a short (5–15 word) keyword search string that will be passed directly to BM25
   and vector search. Do NOT produce a sentence or question.
4. Inputs it receives: the original user message, the email subject, and the classified product area.
5. Rules:
   - Always write the query in English regardless of input language.
   - Start the query with the product name (`Claude`, `DevPlatform`, or `Visa`) when `product_area`
     is not `"None"`.
   - Strip emotionally loaded words ("frustrated", "angry", "immediately") — they harm BM25 precision.
   - Strip first-person filler ("I need help with", "can you please", "my issue is").
   - Retain technical terms, product-specific nouns, and action verbs (cancel, reset, refund,
     dispute, activate, etc.).
   - If `product_area = "None"`, do not prefix any product name; let the content drive the query.
   - If the message is very short (< 5 words) or vague, still produce a best-effort query — do not
     output an empty string.

### Step 4 — Build the user message for Gemini

Construct a compact context string from three state fields:

- `last_user_message` — the core content to compress
- `subject` — often contains keywords the body lacks; include it as a hint
- `product_area` — tells the model which product to prefix

Format it as labelled sections so the model has clear signal boundaries. Example structure:

```
Product area: Claude
Email subject: Cancel subscription
User message:
Hi, I am so frustrated. I have been trying for days to cancel my Claude Pro subscription but
the cancel button just doesn't work. I want a full refund of my last payment of $29.
```

Keep the user message verbatim — do not truncate it here. Truncation, if needed, happens via the
Gemini model's context limit.

### Step 5 — Gemini structured-output call

Configure the Gemini client using `GOOGLE_API_KEY` at module level (singleton pattern, same as the
classifier's OpenAI client).

Call flow:

1. `google.generativeai.configure(api_key=GOOGLE_API_KEY)` — called once at module init.
2. `google.generativeai.GenerativeModel(REWRITE_MODEL)` — instantiated once.
3. `.generate_content(prompt, generation_config=GenerationConfig(..., response_schema=RewriteOutput))`
   with `temperature=0`.

Extract the structured result from `response.candidates[0].content.parts[0]` or via the SDK's
parsed-response helpers (exact API depends on SDK version — confirm against installed version).

### Step 6 — Node function signature

```
def rewrite(state: TicketState) -> TicketState
```

The function must:

1. Build the user message from state.
2. Attempt the Gemini structured-output call (wrapped in try/except).
3. On success: extract `search_query` from the parsed result.
4. On any exception: invoke the deterministic fallback (Task 6.2) and use its output.
5. Validate that `search_query` is non-empty after both paths. If somehow empty, use a hardcoded
   minimal fallback: `f"{state.get('product_area', '')} support issue".strip()`.
6. Return `{**state, "search_query": search_query}`.

Log at `INFO` level: the final `search_query` and whether Gemini or the fallback was used. This is
critical for debugging retrieval quality later.

---

## Task 6.2 — Implement the deterministic fallback

The fallback must never raise an exception and must always return a non-empty string. It runs when:

- Gemini API returns an error (network, quota, 5xx, timeout).
- Gemini returns an empty or unparseable structured response.
- Gemini is intentionally mocked out in tests.

### Fallback algorithm

The fallback is NLTK-based stop-word stripping plus a product prefix.

**Step-by-step logic:**

1. **Obtain the NLTK English stop-word list.** Import `nltk.corpus.stopwords`. The set
   `stopwords.words("english")` is the filter list. If NLTK data is not downloaded, catch the
   `LookupError` and fall back to a hardcoded minimal stop-word set (a dozen common words: "i", "me",
   "my", "the", "a", "an", "is", "are", "was", "were", "have", "has", "be", "do", "does", "did",
   "this", "that", "it", "to", "in", "on", "of", "for", "and", "or", "not", "can", "you", "we").
   This ensures the fallback never crashes even if NLTK is not set up.

2. **Tokenise the message.** Use a simple whitespace-and-punctuation split: replace punctuation
   characters (`.,!?;:'"()[]{}`) with spaces, then `str.split()`. No regex required.

3. **Filter stop words.** Lowercase each token, drop it if it is in the stop-word set or if it is
   shorter than 3 characters (removes "is", "a", "to", etc. that might slip through).

4. **Take the first 12 remaining tokens.** This keeps the query concise. Rejoin with spaces.

5. **Prepend the product name.** If `product_area` is one of `"Claude"`, `"DevPlatform"`, `"Visa"`,
   prepend it. Otherwise prepend nothing.

6. **Final safety check.** If the result is empty (e.g. the message was all stop words), use the
   subject field with the same filter. If still empty, return `f"{product_area} support"` or just
   `"support issue"`.

The fallback does NOT call any LLM, make any network request, or read any file. It is pure Python.

### Where the fallback lives

Define it as a private function `_fallback_query(state: TicketState) -> str` inside `rewriter.py`.
It is called by `rewrite()` in the except branch. It is not exported.

---

## Task 6.3 — Test rewrite quality on 5 varied messages

Run these tests manually (or as a quick script) after implementing the node. All 5 must produce a
non-empty `search_query`. Assess quality by eye — there is no strict assertion on the query content,
only that it is useful for retrieval.

### What "useful" means

A good `search_query`:
- Is 5–15 words.
- Contains product-specific nouns (e.g. "subscription", "transaction", "assessment", "API key").
- Does NOT contain first-person filler or emotional language.
- Starts with the correct product name when `product_area` is known.
- Is in English even when the input is in another language.

### Test A — Vague / emotional message

Input:
- `product_area`: `"Claude"`
- `subject`: `"Need help urgently"`
- `last_user_message`: `"I am absolutely furious. My account is completely broken and nobody is
  helping me. I have been a paying customer for two years and this is unacceptable."`

Expected query shape: something like `"Claude account broken paying customer subscription access"`.

What to verify: emotional words ("furious", "absolutely", "unacceptable") are absent. Product name
is present. At least one technical term is retained ("account", "subscription").

### Test B — Technical / API message

Input:
- `product_area`: `"DevPlatform"`
- `subject`: `"API rate limit error"`
- `last_user_message`: `"We are getting 429 Too Many Requests errors when calling the assessment
  creation endpoint. Our integration sends about 200 requests per minute. Is there a rate limit
  and can it be increased for enterprise accounts?"`

Expected query shape: `"DevPlatform API rate limit 429 assessment creation endpoint enterprise"`.

What to verify: HTTP status code (429), technical terms (rate limit, endpoint), and product name are
all present.

### Test C — Very short / minimal message

Input:
- `product_area`: `"Visa"`
- `subject`: `"Card blocked"`
- `last_user_message`: `"My card isn't working."`

Expected query shape: `"Visa card blocked not working"` (uses subject to supplement).

What to verify: the query is non-empty and has more than 2 words. Subject keywords supplement the
thin body.

### Test D — Non-English message

Input:
- `product_area`: `"Claude"`
- `subject`: `"Problème de facturation"`  (French: "Billing issue")
- `last_user_message`: `"Je ne peux pas annuler mon abonnement Claude Pro. Veuillez m'aider."`
  (French: "I cannot cancel my Claude Pro subscription. Please help me.")

Expected query shape: English keywords — something like `"Claude Pro subscription cancel billing"`.

What to verify: the output is in English. The word "Claude" appears. "subscription" and "cancel" are
present (or equivalents).

### Test E — Empty / garbage message

Input:
- `product_area`: `"None"`
- `subject`: `""`
- `last_user_message`: `""`

Expected query shape: the safety fallback string, e.g. `"support issue"` or similar.

What to verify: the node does not crash. `search_query` is non-empty.

---

## Task 6.4 — Verify fallback on Gemini failure

Test that the fallback path is reached and produces a usable query when Gemini is unavailable.

### How to trigger the fallback in a test

Two options, pick whichever is easier:

**Option A — Environment variable mock:** Temporarily set `GOOGLE_API_KEY = "invalid-key-12345"`.
The Gemini call will fail with an authentication error, triggering the except branch.

**Option B — Monkeypatch the model:** In a test script, replace the module-level Gemini model
instance with an object whose `generate_content` method raises `Exception("simulated failure")`.
This is cleaner because it does not require environment mutation.

### What to assert

After triggering the fallback:

1. `search_query` is non-empty.
2. `search_query` contains at least one word from the original message or the subject.
3. The node does not raise an exception.
4. The log shows a WARNING entry indicating the fallback was used.

### NLTK download prerequisite

The fallback calls `nltk.corpus.stopwords.words("english")`. This requires the `stopwords` NLTK
corpus to be downloaded. Add this to the project's setup instructions:

```bash
python -m nltk.downloader stopwords
```

Document this in `code/README.md` under setup steps. The fallback already handles the `LookupError`
gracefully if the corpus is not present, but downloading it produces better fallback queries.

---

## Design Decisions and Rationale

### Why Gemini 2.5 Pro and not GPT-4o-mini?

The classifier already uses GPT-4o-mini (one API call per ticket). Using Gemini for the rewriter
distributes load across two providers, reducing the risk of hitting a single-provider rate limit
during the 3-minute full-corpus run (Phase 12). Gemini 2.5 Pro is also strong at instruction
following for compact, structured tasks like this.

### Why structured output instead of raw text?

Raw text responses from Gemini can include preamble ("Here is the optimized query:") or quotation
marks that corrupt BM25 tokenisation. Structured output (Pydantic schema) guarantees we get exactly
the string field and nothing else.

### Why NLTK for the fallback and not another LLM?

The fallback must be synchronous, deterministic, and never fail due to network or quota issues. NLTK
stop-word filtering is pure CPU, sub-millisecond, and fully offline. A second LLM as fallback would
reintroduce the failure mode we are trying to avoid.

### Why translate non-English queries to English?

The retrieval corpus (ChromaDB collections and BM25 indices) is built from English Markdown
documents. A non-English query against an English BM25 index produces near-zero overlap. The rewriter
is the correct place to normalize language — it has the full message context and can extract semantic
meaning better than any downstream step.

### Why prepend the product name?

BM25 retrieval is lexical. If the query contains "Claude", chunks from `data/claude/` that mention
"Claude" get a BM25 score boost. The reranking in Phase 7 also applies a +0.10 rule boost for
product-matching source paths. Prepending the product name reinforces this signal with zero extra
cost.

### Why 5–15 words?

- Under 5: too sparse for BM25; vector retrieval degenerates to topic-level rather than article-level
  matches.
- Over 15: BM25 scores get diluted across too many terms; vector embeddings also degrade on
  excessively long "queries" because the model was trained on short query inputs.
- 5–15 is the sweet spot that BM25 implementations (rank-bm25) and sentence-transformer models
  handle optimally.

---

## State contract

The `rewrite` node reads these fields from state (all set by earlier nodes):

| Field | Set by | Used for |
|---|---|---|
| `last_user_message` | parser | Core input to rewrite |
| `subject` | parser | Supplementary keyword source |
| `product_area` | classifier | Product prefix in query |

The `rewrite` node writes exactly one field:

| Field | Written | Notes |
|---|---|---|
| `search_query` | `rewrite` | Non-empty string; used by `retrieve` in Phase 7 |

The `rewrite` node must NOT touch any other state field. It does not set `should_escalate` (even for
Gemini failures — that would be overly aggressive). Errors are absorbed by the fallback.

---

## Integration with the rest of the graph

The node is already wired in `graph.py` as a stub. When this implementation is in place, no graph
changes are needed — only the body of `rewrite()` changes.

The retriever (Phase 7) reads `state["search_query"]` directly. If `search_query` is an empty string
for any reason, the retriever will produce empty results and trigger the quality gate
(`retrieval_score < 0.45 → should_escalate = True`). That is an acceptable degraded path — the
retriever handles it — but the rewriter should make every effort to produce a non-empty string.

---

## Risk Table

| Risk | Why it happens | Mitigation |
|---|---|---|
| Gemini structured output not supported in installed SDK version | `google-generativeai` < 0.8 does not support `response_schema` | Check SDK version; upgrade if needed; fallback handles old SDK gracefully |
| NLTK `LookupError` on `stopwords` | NLTK corpus not downloaded | Catch `LookupError` in fallback; use hardcoded minimal stop-word set |
| `search_query` empty string reaches retriever | Both Gemini and fallback produce empty output | Final safety check in `rewrite()` assigns a hardcoded non-empty default |
| Non-English query degrades retrieval | User message not translated | Prompt explicitly instructs English output; fallback strips non-ASCII tokens |
| Gemini quota hit at ticket 40+ during full corpus run | Free tier rate limits | Fallback absorbs quota errors transparently; log a WARNING for post-run audit |
| Query too long (> 20 words) from fallback | Stop-word list incomplete | Fallback takes only first 12 non-stop tokens — hard cap |
| Product prefix missing | `product_area = "None"` | Correctly handled — no prefix added; corpus-wide retrieval proceeds in Phase 7 |

---

## Exit Criteria Checklist

- [ ] `RewriteOutput` Pydantic model defined with `search_query: str` field
- [ ] `REWRITE_SYSTEM` prompt written in `code/agent/utils/prompts.py` (replaces empty string)
- [ ] `rewrite()` makes a Gemini structured-output call with `temperature=0`
- [ ] `rewrite()` has a try/except that calls `_fallback_query()` on any exception
- [ ] `_fallback_query()` uses NLTK stop-word stripping + product prefix + 12-token cap
- [ ] `_fallback_query()` handles NLTK `LookupError` with hardcoded minimal stop-word set
- [ ] Final safety check ensures `search_query` is never empty after both paths
- [ ] `rewrite()` logs whether Gemini or fallback was used at INFO/WARNING level
- [ ] Test A: vague/emotional message → emotional words absent, product name present
- [ ] Test B: technical message → technical terms retained
- [ ] Test C: very short message → query non-empty, uses subject keywords
- [ ] Test D: non-English message → output in English
- [ ] Test E: empty message → query non-empty, no crash
- [ ] Test 6.4: Gemini failure (invalid key or monkeypatch) → fallback query produced, WARNING logged
- [ ] `python code/main.py --ticket-id 0 --dry-run` still passes end-to-end with non-empty `search_query`
