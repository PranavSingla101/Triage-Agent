# Nodes Mapped in Plain English

This document explains how the support-triage agent currently works, from receiving a ticket to producing the final output row. It describes the implementation as it exists today rather than proposing a new design.

## The complete flow

Every ticket passes through the same eight nodes in the same order:

```text
Ticket input
    |
    v
Parse -> Safety -> Classify -> Rewrite -> Retrieve -> Decide -> Generate -> Validate
                                                                               |
                                                                               v
                                                                         Final result
```

The graph is linear. It does not branch around nodes. Some nodes internally skip work—for example, retrieval returns immediately for an invalid ticket—but LangGraph still invokes the next node in the sequence.

All nodes share one object called `TicketState`. Each node reads fields placed in that state by earlier nodes, performs one stage of work, writes new fields, and passes the updated state onward.

---

## Before the graph: creating the initial state

The agent has two entry points.

### Batch entry point

`code/main.py` reads tickets from a CSV file. For each row, it takes:

- `Issue`: a JSON-formatted conversation.
- `Subject`: the ticket subject.
- `Company`: the user-reported company or product association.

It creates an initial `TicketState`, fills the input fields, initializes the remaining fields with empty or default values, and invokes the graph once for that row.

After the graph finishes, `main.py` selects the final fields, converts lists such as sources and actions into CSV-safe strings, and writes one output row.

### Interactive chat entry point

`code/chat.py` accepts terminal input and keeps conversation history in memory. Simple greetings, thanks, goodbyes, and help requests use canned responses without invoking the graph.

For a support request, the chat entry point serializes the conversation into the same JSON conversation format used by the batch runner, creates a `TicketState`, and invokes the graph. It then displays the response and debugging values such as retrieval score, grounding score, confidence, sources, and latency.

---

# Node 1: Parse

**File:** `code/agent/nodes/parser.py`

## Purpose

Turn the raw conversation stored in the CSV cell into a usable conversation history and identify the latest user request.

## What it reads

- `raw_issue`

## What it does

1. Reads the raw JSON string.
2. Escapes bare newlines, tabs, carriage returns, and other control characters that occur inside JSON strings.
3. Attempts to decode the normalized string as JSON.
4. Requires the decoded value to be a list.
5. Keeps list entries that contain both a `role` and `content` field.
6. Converts each retained role and content value to a string.
7. Searches backward for the most recent turn whose role is `user`.
8. Stores everything before that user turn as conversation history.
9. Stores that turn's content as the current user message.

The last user turn is excluded from `turns` because the generator adds it separately. This prevents the latest message from being sent to the model twice.

## What it writes

- `turns`: conversation history before the latest user message.
- `last_user_message`: the latest user message.
- `parse_error`: `False` when normal parsing succeeds, otherwise `True`.

## Failure behavior

If JSON decoding fails, the node uses a regular expression to recover the last visible `content` value. It clears the history, stores the recovered text as the latest message, marks `parse_error=True`, and allows the pipeline to continue.

If the decoded value is not a list, contains no usable turns, or has no user turn, the node also marks a parse error and continues with the best information it can preserve.

## Effect on the next node

Safety receives a normalized conversation history and one current message to inspect.

---

# Node 2: Safety

**File:** `code/agent/nodes/safety.py`

## Purpose

Detect personally identifiable information, prompt-injection attempts, and text obfuscation before the ticket reaches the language models.

## What it reads

- `turns`
- `last_user_message`

## What it does

### PII detection

The node scans prior conversation turns and the latest message for information such as:

- Email addresses.
- Phone numbers.
- Social Security numbers.
- Payment-card numbers, including a Luhn validity check.
- Named entities detected by spaCy.

### Security normalization

It creates a security-only normalized form of the latest message. Normalization handles tactics such as:

- Cyrillic or Greek characters that resemble Latin letters.
- Full-width characters.
- Zero-width characters.
- HTML entities.
- URL encoding.
- Repeated or unusual whitespace.

The raw text is retained for normal tickets. The normalized text is used to make pattern matching harder to evade.

### Injection detection

The node searches for several classes of prompt manipulation:

- Requests to ignore or override previous instructions.
- Fake system or administrator prefixes.
- Claims of special authority.
- Requests to reveal prompts or internal instructions.
- Jailbreak phrases.
- Persona-hijacking instructions.
- Base64-encoded versions of these patterns.

It also scans earlier user turns, not just the latest one. When an earlier user turn contains a recognized injection pattern, that pattern is removed from the copy of the turn passed downstream.

### Risk calculation

The initial risk level comes from the most severe injection pattern found. Risk can then be increased when:

- Confirmed injection is combined with strong obfuscation.
- PII and adversarial behavior appear together.
- PII is present without injection, which changes low risk to medium.

## What it writes

- `pii_detected`
- `is_adversarial`
- `risk_level`: `low`, `medium`, `high`, or `critical`.
- `turns`: with recognized injection text removed from earlier user turns.
- `last_user_message`: unchanged for normal input; cleaned for recognized adversarial input.

## Failure or fallback behavior

This node has no node-level fallback. An unexpected error from PII detection, normalization, or scanning propagates out of the graph.

## Effect on the next nodes

The classifier receives the risk level. Later, the retriever skips knowledge-base lookup whenever `is_adversarial=True`. The decider may also use the combination of risk and confidence when deciding whether to escalate.

---

# Node 3: Classify

**File:** `code/agent/nodes/classifier.py`

## Purpose

Determine what product the ticket concerns, what kind of request it contains, its language, and how confident the model is in that classification.

## What it reads

- `company`
- `subject`
- `last_user_message`
- `risk_level`
- Existing `language` as a fallback only.

## What it sends to the model

The node sends a system prompt describing the three supported product areas:

- `Claude`
- `DevPlatform`
- `Visa`

The user message sent to the model contains the reported company, subject, safety risk level, and latest ticket body. The prompt tells the model that the body is the authoritative signal because company and subject may be wrong.

The OpenAI model must return structured fields validated by a Pydantic schema.

## Internal request types

The classifier can assign:

- `general_question`
- `product_issue`
- `feature_request`
- `bug`
- `billing`
- `fraud`
- `privacy`
- `security`
- `legal_threat`
- `out_of_scope`
- `invalid`

These are richer than the final CSV request-type enum. The validator maps them to the smaller output set later.

## What it writes

- `product_area`: `Claude`, `DevPlatform`, `Visa`, or `None`.
- `request_type`
- `classification_confidence`
- `justification`
- `language`: normally a two-letter language code.

## Failure behavior

If the API call or structured parsing raises an exception, the node returns:

- Product area `None`.
- Request type `general_question`.
- Confidence `0.0`.
- A justification containing the classifier error type.
- The existing language, or English when no language is available.

The pipeline continues even when classification fails.

## Effect on the next nodes

The product area helps choose which knowledge base to search. The request type can cause retrieval to be skipped. Classification confidence later contributes to escalation and final confidence calculations.

---

# Node 4: Rewrite

**File:** `code/agent/nodes/rewriter.py`

## Purpose

Convert a conversational support request into a short English keyword query suitable for BM25 and vector retrieval.

## What it reads

- `product_area`
- `subject`
- `last_user_message`

## What it does

The node asks Gemini to produce a JSON object containing a search query. The requested query should:

- Be in English.
- Contain roughly 5–15 words.
- Favor technical terms, product nouns, and action verbs.
- Remove emotional and first-person filler.
- Start with the product name when the product is known.

## Deterministic fallback

If Gemini fails, returns malformed JSON, or produces an empty query, the node builds a local fallback query:

1. Tokenizes the latest message.
2. Removes punctuation and English stop words.
3. Drops very short tokens.
4. Uses the subject if the message has too little useful content.
5. Keeps at most 12 tokens.
6. Prepends the known product name.
7. Uses a generic support query if no useful terms remain.

## What it writes

- `search_query`

## Failure behavior

Provider and parsing failures are caught. The fallback is designed to guarantee a non-empty query, so rewrite failures do not stop the graph.

## Effect on the next node

Retrieve uses `search_query` for both sparse keyword search and dense semantic search.

---

# Node 5: Retrieve

**Files:**

- `code/agent/nodes/retriever.py`
- `code/agent/kb/retrieval.py`
- `code/agent/kb/ingestion.py`

## Purpose

Find the most relevant knowledge-base excerpts and decide whether the available material provides enough coverage to answer the ticket.

## What it reads

- `is_adversarial`
- `request_type`
- `search_query`
- `product_area`
- `subject`
- Existing escalation fields.

## Retrieval gate

Retrieval is skipped when:

- The ticket is adversarial.
- The request type is `invalid`.
- The request type is `out_of_scope`.

For these tickets, the node returns empty context, embeddings, and sources with a retrieval score of zero. Existing escalation state is preserved.

## Product scope

- A known product area searches only that product's collection.
- Product area `None` searches Claude, DevPlatform, and Visa.

## Hybrid search

For tickets that pass the gate, the node:

1. Embeds the rewritten query with the local BGE embedding model.
2. Searches the product's BM25 index for keyword matches.
3. Searches its Chroma collection for semantic vector matches.
4. Combines both ranked lists using Reciprocal Rank Fusion.
5. Reranks candidates using vector similarity, RRF score, product match, and subject-keyword overlap.
6. Keeps the top five candidates.

Either BM25 or vector search can fail independently. The node continues with the available backend. If both return no results, the ticket is marked for escalation because there is no knowledge-base coverage.

## Source validation and embeddings

Before returning results, the node verifies that each chunk's source file still exists on disk. Missing sources are removed.

It also returns an embedding for each surviving chunk. Vector-search results already contain embeddings; BM25-only chunks are embedded in a fallback batch. The generator later reuses these embeddings for grounding checks.

## Retrieval score

The score is the highest vector similarity found among the surviving top chunks. It is not the RRF score.

When the score is below `0.45`, the node sets:

- `should_escalate=True`
- `escalation_reason="no_kb_coverage"`

## What it writes

- `context_chunks`
- `chunk_embeddings`
- `source_documents`
- `retrieval_score`
- `should_escalate`
- `escalation_reason`

## Effect on the next nodes

Decide receives both the retrieved evidence and the preliminary no-coverage escalation signal. Generate receives the actual excerpts, source paths, and embeddings if the ticket is allowed to proceed to a normal answer.

---

# Node 6: Decide

**File:** `code/agent/nodes/decider.py`

## Purpose

Apply deterministic business rules to decide whether the ticket should be escalated and which internal action records should be suggested.

## What it reads

- `should_escalate`
- `escalation_reason`
- `last_user_message`
- `request_type`
- `retrieval_score`
- `classification_confidence`
- `risk_level`
- `is_adversarial`

## Amount detection

The node attempts to extract the largest amount mentioned in the message. It recognizes:

- Dollar-prefixed numbers.
- Numbers followed by `dollar` or `dollars`.
- English number words such as “two hundred.”
- A `K` suffix for thousands on dollar-prefixed values.

## Hard escalation rules

The ticket is escalated for recognized conditions such as:

- A legal threat.
- An active data breach or security incident.
- A GDPR erasure demand.
- A detected amount above the $500 refund limit.
- Identity theft or account lockout.
- A bug report describing an outage or complete failure.
- Unauthorized third-party charges, actions, or access.
- Retrieval below the knowledge-coverage threshold, except for out-of-scope requests.

The first escalation reason is preserved when several rules match.

## Soft escalation rule

When the ticket is not already escalated, the node escalates if classification confidence is below `0.60` and risk is high. Out-of-scope tickets are exempt from this rule.

An adversarial ticket is specifically escalated when the classifier also marked it `invalid`.

## Tool selection

If the ticket is escalated, the suggested tool is `escalate_to_human`.

Otherwise, deterministic keyword rules can suggest:

- `lock_account` for account-compromise signals.
- `reset_password` for password issues without compromise signals.
- `verify_identity` followed by `issue_refund` for a detected amount at or below $500.
- `verify_identity` followed by `modify_subscription` for subscription, plan, cancellation, upgrade, downgrade, or billing terms.
- `out_of_scope` as an analytics record for coherent unsupported requests.

Multiple suggested tools are stored as one pipe-separated string.

## What it writes

- `should_escalate`
- `escalation_reason`
- `requires_tool`
- `suggested_tool`

## Important terminology

At this point no external system has been called. `suggested_tool` is a proposed action chain that the generator converts into structured action records.

## Effect on the next node

Generate chooses its response path primarily from `should_escalate` and `request_type`, and converts `suggested_tool` into entries for `actions_taken` on the normal reply path.

---

# Node 7: Generate

**File:** `code/agent/nodes/generator.py`

## Purpose

Produce the user-facing response, build structured action records, and estimate whether factual claims are grounded in retrieved context.

## What it reads

The node uses most of the decision and retrieval state, especially:

- `should_escalate`
- `escalation_reason`
- `request_type`
- `language`
- `subject`
- `is_adversarial`
- `turns`
- `last_user_message`
- `context_chunks`
- `chunk_embeddings`
- `source_documents`
- `suggested_tool`
- `product_area`

## Path A: Escalation

When `should_escalate=True`, no answer-generation model is called.

The node:

1. Maps the escalation reason to a priority and department.
2. Builds an `escalate_to_human` action record.
3. Uses a localized escalation template for English, Spanish, French, Portuguese, or German.
4. Uses a separate generic template for adversarial invalid input.
5. Sets status to `escalated` and grounding to `1.0` because the response is a fixed template.

## Path B: Out of scope

When the request type is `out_of_scope` and the ticket was not escalated, no answer-generation model is called.

The node:

1. Infers a reason such as unsupported product, unrelated service, general technical support, or unrelated legal/medical request.
2. Builds an `out_of_scope` action record.
3. Uses a localized template explaining that support covers only Claude, DevPlatform, and Visa.
4. Sets status to `replied` and grounding to `1.0`.

## Path C: Normal grounded reply

For a normal answer, the node:

1. Converts the pipe-separated tool suggestion into individual action names.
2. Extracts parameters from the user's message.
3. Builds structured action records against `internal_tools.json`.
4. Labels the retrieved excerpts as `chunk_1`, `chunk_2`, and so on.
5. Sends the system prompt, knowledge-base context, conversation history, and latest message to OpenAI.
6. Requests a JSON response containing the user-facing reply and a list of factual claims with cited chunk IDs.
7. Parses the returned JSON. If parsing fails, it treats the raw model text as the reply and uses no claims.
8. Redacts user-originated card numbers, Social Security numbers, emails, and phone numbers if the model repeated them verbatim.
9. Appends the retrieved source-document paths to the response.
10. Scores each declared factual claim against every retrieved chunk.

## Grounding calculation

The node embeds the model's factual claims and compares them with the retrieved chunk embeddings using cosine similarity.

For each claim, the audit records:

- Chunk IDs cited by the model.
- Which cited IDs actually exist.
- The best similarity across all chunks.
- The best similarity among cited chunks.
- The most similar chunk.
- Whether that best chunk was cited.
- Whether similarity reached the support threshold of `0.70`.

The final grounding score is the fraction of declared claims that meet the threshold.

This is a semantic-similarity check. It does not independently prove that a chunk logically entails the claim.

## Generation failure behavior

If the OpenAI call raises or returns no content, the node uses a generic “unable to generate” response and sets grounding to zero. It still reaches the normal reply-path status assignment; the validator may later retroactively escalate based on the final confidence score.

## Action-record behavior

The entries placed in `actions_taken` are validated records describing actions. This code does not contain integrations that actually perform refunds, lock accounts, reset passwords, or modify subscriptions.

When no other action was suggested, the node normally creates a `log_resolution` record.

## What it writes

- `response`
- `actions_taken`
- `grounding_score`
- `claim_audit`
- `status`: normally `replied` or `escalated`.

## Effect on the next node

Validate receives the completed response plus classification, retrieval, and grounding signals. It decides whether the result can remain a reply and normalizes the final output fields.

---

# Node 8: Validate

**File:** `code/agent/nodes/validator.py`

## Purpose

Calculate final confidence, apply the final escalation safety net, map internal values to the output schema, and validate the result's shape.

## What it reads

The validator uses:

- `retrieval_score`
- `classification_confidence`
- `grounding_score`
- `request_type`
- `is_adversarial`
- `status`
- `escalation_reason`
- `language`
- `subject`
- `actions_taken`
- `risk_level`
- `pii_detected`
- `source_documents`
- All original output fields.

## Confidence calculation

For an ordinary ticket, confidence is:

- 40% retrieval score.
- 30% classification confidence.
- 30% grounding score.

The validator overrides this calculation and sets confidence to `1.0` when the internal request type is `invalid` or `out_of_scope`, or when the ticket is marked adversarial.

## Retroactive escalation

If the calculated confidence is below `0.50` while generation marked the ticket `replied`, the validator changes it to an escalation.

It then:

1. Sets an escalation reason of `low_confidence` when no earlier reason exists.
2. Replaces the generated answer with a localized escalation template.
3. Adds an `escalate_to_human` action record.
4. Sets final status to `escalated`.

## Output normalization

Internal request types are reduced to four output values:

- `product_issue`
- `feature_request`
- `bug`
- `invalid`

For example, billing, fraud, privacy, security, legal threats, and general questions become `product_issue`. Out-of-scope becomes `invalid` in the output CSV even though it remains distinct inside earlier nodes.

The validator also:

- Restricts risk to the four supported values.
- Converts PII detection to the strings `true` or `false` for schema validation.
- Joins source paths with pipes.
- Serializes action records as JSON.
- Uses Pydantic to validate the final row shape.

## Validation failure behavior

If Pydantic rejects the row, the validator returns a generic internal-error escalation state with:

- Confidence `0.0`.
- Status `escalated`.
- Request type `invalid`.
- A manual-review response.
- Empty actions and sources.

## What it writes back to shared state

- `confidence_score`
- `status`
- Output-normalized `request_type`
- Normalized `risk_level`

The batch entry point reads the remaining output fields directly from the shared state.

---

# How the main paths behave

## Normal supported question

1. Parse extracts the latest message.
2. Safety finds no major risk.
3. Classify identifies a supported product and request type.
4. Rewrite produces an English retrieval query.
5. Retrieve finds knowledge-base excerpts above the coverage threshold.
6. Decide does not escalate and may suggest an action.
7. Generate writes a grounded model response and action records.
8. Validate keeps it as a reply if final confidence is high enough.

## Low knowledge-base coverage

1. Retrieve returns a score below `0.45` and marks the ticket for escalation.
2. Decide preserves that escalation.
3. Generate skips answer generation and returns an escalation template.
4. Validate emits an escalated result.

## Out-of-scope request

1. Classify marks the ticket `out_of_scope`.
2. Retrieve skips all knowledge-base work.
3. Decide normally avoids escalation and suggests an out-of-scope record.
4. Generate uses a deterministic out-of-scope template.
5. Validate gives the path confidence `1.0` and maps the final CSV request type to `invalid`.

## Invalid or adversarial request

1. Safety may mark the input adversarial.
2. Classify may mark it invalid.
3. Retrieve is skipped for either adversarial or invalid input.
4. Decide escalates the adversarial-plus-invalid combination.
5. Generate returns the adversarial or escalation template.
6. Validate normalizes the result.

## Model-provider failure

- Classifier failure becomes a low-confidence generic classification.
- Rewrite failure uses deterministic local keyword extraction.
- Generator failure becomes a generic response with zero grounding.
- Whether that generator failure is ultimately escalated depends on the validator's combined confidence calculation.

---

# State ownership summary

| Stage | Main fields produced |
|---|---|
| Input entry point | `raw_issue`, `subject`, `company`, defaults |
| Parse | `turns`, `last_user_message`, `parse_error` |
| Safety | `pii_detected`, `is_adversarial`, `risk_level`, sanitized message/history |
| Classify | `product_area`, `request_type`, `classification_confidence`, `justification`, `language` |
| Rewrite | `search_query` |
| Retrieve | `context_chunks`, `chunk_embeddings`, `source_documents`, `retrieval_score`, preliminary escalation |
| Decide | final decision fields and suggested tool chain |
| Generate | `response`, `actions_taken`, `grounding_score`, `claim_audit`, initial status |
| Validate | `confidence_score`, final status, normalized request type and risk level |

---

# External systems used by the nodes

| Component | Used for |
|---|---|
| OpenAI `gpt-5-nano` | Ticket classification and normal response generation |
| Google `gemini-2.5-flash` | Search-query rewriting |
| `BAAI/bge-small-en-v1.5` | Query, chunk, and factual-claim embeddings |
| ChromaDB | Persistent semantic vector search |
| BM25 | Sparse keyword search |
| spaCy | Named-entity PII detection |
| LangGraph | Running the eight nodes in order |
| Pydantic | Classification and final-row schema validation |

---

# Important implementation facts

- The graph itself has no branches; short-circuit behavior lives inside individual nodes.
- Retrieval and decide can both write escalation fields.
- The classifier mainly classifies the latest user message rather than the full conversation history.
- `actions_taken` contains structured action records, not confirmed results from external systems.
- Grounding uses embedding similarity, not a logical entailment model.
- A low-grounding or failed normal generation is not automatically escalated unless final weighted confidence falls below the validator threshold.
- The validator changes internal request types before CSV output, so the final request type may differ from the type used for routing.
