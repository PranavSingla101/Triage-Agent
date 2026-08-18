# Suggested Structural Improvements

This document recommends improvements to the support-triage agent based on its current eight-node structure. It focuses on architecture, node ownership, routing, safety, failure handling, tool execution, retrieval quality, evaluation, and operational reliability.

For a plain-English description of the implementation as it exists today, see `code/DOCS/Nodes-mapped.md`.

## Executive summary

The current pipeline is understandable and appropriate for a prototype:

```text
Parse -> Safety -> Classify -> Rewrite -> Retrieve -> Decide -> Generate -> Validate
```

The primary problem is not the number or names of the nodes. The main structural problems are:

1. The graph is always linear, even when a ticket should terminate early.
2. Routing decisions are hidden inside node functions instead of represented by graph edges.
3. Multiple nodes can write the same final decision fields.
4. Some nodes combine unrelated responsibilities.
5. Proposed action records are described as actions taken even though no external systems execute them.
6. A single weighted confidence score can hide a complete failure in one stage.
7. Provider and internal failures do not have a consistent graph-level recovery path.
8. Quality thresholds are not supported by an automated evaluation set.

The highest-value redesign is to make routing explicit, establish one owner for each state field, separate action planning from action execution, and verify responses before finalizing them.

---

# Recommended target flow

```text
Input
  |
  v
Parse and validate
  |
  v
Safety guard
  |
  v
Triage
  |
  +-- Invalid ----------------------> Template response -> Finalize
  |
  +-- Out of scope -----------------> Template response -> Finalize
  |
  +-- Unsafe -----------------------> Human escalation -> Finalize
  |
  +-- Supported request
          |
          v
     Retrieve evidence
          |
          +-- Insufficient evidence -> Human escalation -> Finalize
          |
          v
     Policy decision
          |
          +-- Information request --> Generate answer
          |
          +-- Action requested -----> Validate parameters and authorization
                                           |
                                           v
                                      Execute tool
                                           |
                                           v
                                      Generate answer
          |
          v
     Verify response
          |
          +-- Failed verification --> Retry once or escalate
          |
          v
       Finalize
```

## Why this is better

- Invalid and out-of-scope tickets avoid unnecessary model and retrieval work.
- Unsafe tickets have an explicit terminal route.
- Retrieval reports evidence but does not make policy decisions.
- Decide becomes the only policy owner.
- Tool execution is separated from text generation.
- Generated responses are checked before users receive them.
- Finalization becomes schema normalization rather than another decision layer.
- Failures have visible, testable routes.

---

# Graph-level improvements

## 1. Add conditional edges

The current graph invokes every node in the same order. Individual nodes sometimes return early, but the graph still invokes every later node.

Use conditional edges after:

- Parse: valid, recovered, or invalid input.
- Safety: allow, allow sanitized, escalate, or reject.
- Triage: supported, invalid, out of scope, or unsafe.
- Retrieval: sufficient evidence, insufficient evidence, or retrieval failure.
- Policy decision: answer, clarify, execute action, escalate, or reject.
- Verification: accept, retry, or escalate.

This makes behavior visible from the graph definition rather than requiring readers to inspect every node for internal shortcuts.

## 2. Add explicit terminal nodes

Create clear terminal paths for:

- Invalid input.
- Out-of-scope input.
- Safety escalation.
- No knowledge-base coverage.
- Provider or internal failure.
- Successful response.

Each terminal path should generate a valid final state rather than relying on later general-purpose nodes to repair it.

## 3. Add a graph-level error path

Every node failure should be classified as:

- Retryable provider failure.
- Non-retryable provider failure.
- Invalid input.
- Internal implementation failure.
- Missing dependency or unhealthy backend.

The graph should apply bounded retries only to transient failures. Non-retryable failures should move to a safe response or human escalation path.

## 4. Make node ownership explicit

Each final field should have one owner. In particular:

- Retrieve should own evidence and retrieval diagnostics.
- Decide should own policy outcome and escalation.
- Action execution should own execution status and tool results.
- Generate should own response text and declared claims.
- Verify should own response acceptance.
- Finalize should own output normalization and serialization.

---

# Node 1: Parse and validate input

## Current responsibility

Parse normalizes JSON control characters, decodes the conversation, extracts turns, and identifies the latest user message.

## Recommended responsibility

Make Parse the only boundary that converts untrusted external input into trusted internal conversation data.

## Recommended changes

- Allow only `user` and `assistant` roles.
- Reject imported `system`, `developer`, `tool`, and unknown roles.
- Add a maximum raw payload size.
- Add a maximum number of conversation turns.
- Add a maximum size per message.
- Preserve both the original payload and normalized conversation.
- Distinguish complete parsing from best-effort recovery.
- Validate that at least one meaningful user message exists.
- Route completely invalid input directly to a safe terminal response.

## Suggested output

```text
Parse result:
- outcome: valid | recovered | invalid
- raw_conversation
- normalized_conversation
- history
- latest_user_message
- warnings
```

## Benefit

This prevents untrusted roles and malformed structures from reaching model APIs and gives later nodes a reliable conversation contract.

---

# Node 2: Safety guard

## Current responsibility

Safety combines PII detection, Unicode normalization, injection detection, turn sanitization, and risk calculation.

## Recommended responsibility

Produce structured safety findings and a routing decision without mixing unrelated privacy and operational risk signals.

## Recommended changes

- Scan subject and company as well as conversation content.
- Treat all imported fields and turns as untrusted.
- Preserve original text separately from sanitized text.
- Keep PII findings separate from injection findings.
- Keep “contains PII” separate from “dangerous request.”
- Continue using Unicode and encoding normalization before pattern scanning.
- Add a semantic injection-detection signal for paraphrased attacks.
- Add output-side checks for prompt leakage and injection compliance.
- Use a regex-only fallback if spaCy is unavailable.
- Record which safety detector produced each finding.

## Suggested output

```text
Safety result:
- decision: allow | allow_sanitized | escalate | reject
- pii_findings
- injection_findings
- obfuscation_findings
- content_risk
- sanitized_conversation
- reason
```

## Benefit

Later nodes can make policy decisions from structured findings instead of interpreting a single broad risk level.

---

# Node 3: Classify as Triage

## Current responsibility

Classify predicts product area, request type, language, justification, and model-reported confidence.

## Recommended responsibility

Turn classification into triage: produce all routing signals required by the rest of the graph.

## Recommended changes

Include:

- Primary product.
- Secondary products.
- User intent.
- Whether the request is supported.
- Whether retrieval is required.
- Whether an account action is requested.
- Required entities and whether they are present.
- Language.
- Classification uncertainty.
- Safety or human-review recommendation.

Also:

- Include bounded conversation history or a trusted summary.
- Distinguish classifier API failure from legitimate low confidence.
- Explicitly handle empty structured responses.
- Use deterministic product signals before an LLM where practical.
- Calibrate confidence on a labeled dataset.
- Route invalid and out-of-scope tickets immediately after triage.

## Suggested output

```text
Triage result:
- outcome: supported | invalid | out_of_scope | needs_review
- primary_product
- secondary_products
- intent
- needs_retrieval
- requested_action
- required_entities
- missing_entities
- language
- uncertainty
```

## Benefit

The graph can route from a complete triage result instead of repeatedly interpreting `product_area`, `request_type`, confidence, and risk in later nodes.

---

# Node 4: Make query rewriting conditional

## Current responsibility

Rewrite always calls Gemini to create a short English retrieval query, with deterministic keyword extraction as a fallback.

## Recommended responsibility

Move query construction into the retrieval stage and call an LLM rewriter only when the initial search is weak.

## Recommended flow

1. Build a deterministic query from product, subject, intent, and latest message.
2. Run initial retrieval.
3. If evidence is strong, continue without an LLM rewrite.
4. If evidence is weak, generate one or more alternative queries.
5. Retrieve again and combine the results.

## Approaches to evaluate

- Raw subject plus latest message.
- Deterministic keyword extraction.
- Original text plus triage labels.
- One LLM-rewritten query.
- Multiple query variants.

## Keep the rewrite model only if

- Recall@5 improves measurably.
- End-to-end answer accuracy improves.
- The quality gain justifies additional latency and cost.

## Benefit

This removes an unnecessary provider call for simple tickets and uses the expensive rewrite only where it can help.

---

# Node 5: Make Retrieve a pure evidence node

## Current responsibility

Retrieve performs hybrid search, validates sources, returns chunk embeddings, computes a coverage score, and can write escalation fields.

## Recommended responsibility

Retrieve should report evidence and backend health. It should not decide whether to escalate.

## Retrieve should write

- Candidate chunks.
- Stable chunk identifiers.
- Source paths.
- Per-chunk BM25 scores.
- Per-chunk vector scores.
- Fusion and reranking scores.
- Coverage diagnostics.
- Backend health and errors.
- Query variants used.

## Retrieve should not write

- `should_escalate`
- `escalation_reason`
- Final policy outcome.

## Improve the coverage signal

Do not use only the highest vector similarity. Consider:

- Highest score.
- Mean top-three score.
- BM25/vector agreement.
- Number of distinct supporting sources.
- Product consistency.
- Coverage of required entities and topics.
- Whether relevant results are concentrated or ambiguous.
- Whether both retrieval backends were healthy.

## Retrieval quality improvements

- Support cross-product tickets.
- Use actual model tokenization for chunk limits.
- Normalize BM25 document and query tokenization consistently.
- Cache BM25 indexes in memory.
- Evaluate reranking bonuses rather than relying on hand-selected values.
- Return only sources actually used by the answer.
- Consider a cross-encoder reranker if evaluation shows a meaningful gain.

## Index correctness improvements

- Delete chunks belonging to removed files.
- Delete old trailing chunks after a file becomes shorter.
- Rebuild BM25 from the complete current corpus.
- Remove deleted files from the manifest.
- Build indexes atomically before replacing active indexes.
- Include embedding model, tokenizer, chunk settings, and schema version in the manifest.
- Detect partially missing Chroma or BM25 indexes at startup.

## Benefit

The evidence layer becomes testable independently from business policy, and stale or unhealthy retrieval cannot silently masquerade as low relevance.

---

# Node 6: Make Decide the single policy owner

## Current responsibility

Decide applies hard escalation rules, a soft confidence/risk rule, amount detection, and keyword-based tool selection.

## Recommended responsibility

Decide should be the only node that selects the business outcome.

## Suggested outcomes

```text
Policy outcome:
- answer
- ask_clarification
- execute_action
- escalate
- reject
```

## Suggested decision fields

```text
Decision:
- outcome
- reason
- priority
- department
- proposed_actions
- missing_information
- authorization_requirements
- evidence_requirements
```

## Improve action decisions

Do not infer a destructive or financial action from an isolated amount or keyword.

For a refund, require:

- Explicit refund intent.
- Supported product.
- Exact transaction identifier.
- Valid amount.
- Transaction eligibility.
- Verified identity.
- User confirmation when appropriate.

For account locking, require:

- Explicit compromise or fraud intent.
- A usable account identifier.
- Correct product capability.
- A policy permitting immediate lock or an escalation route.

For subscription modification, require:

- Explicit requested operation.
- Account identity.
- Target plan when required.
- Verification or confirmation.

## Preserve deterministic policy code

A deterministic policy layer is useful because it is auditable and testable. Do not replace all business policy with an unconstrained LLM agent.

Externalize only operational values that genuinely require configuration, such as:

- Refund limit.
- Department mapping.
- Escalation priority mapping.
- Product capabilities.

## Benefit

One node becomes responsible for policy, eliminating disagreement between retrieval, generation, and validation.

---

# Node 7: Split Generate into separate responsibilities

## Current responsibility

Generate handles escalation templates, out-of-scope templates, action-record construction, parameter extraction, LLM response generation, JSON parsing, PII redaction, source appending, and grounding calculation.

This is too much responsibility for one node.

## A. Template responder

Use a deterministic template node for:

- Out-of-scope requests.
- Invalid input.
- Safety rejection.
- Human escalation.
- Provider or internal failure.

This node should not call a language model.

## B. Action executor

Separate action planning from execution.

```text
Proposed action
  -> validate parameters
  -> check product capability
  -> check authorization
  -> verify identity
  -> request confirmation when needed
  -> execute integration
  -> record result
```

Until real integrations exist, rename `actions_taken` to `proposed_actions`.

When integrations are added, keep separate fields:

- `proposed_actions`
- `approved_actions`
- `executed_actions`
- `action_results`

Each execution should include:

- Idempotency key.
- Request parameters.
- Authorization decision.
- Execution timestamp.
- Provider response.
- Success or failure status.
- Safe user-facing summary.

## C. Answer generator

The answer generator should receive only:

- Sanitized user request.
- Approved conversation context.
- Selected evidence.
- Real tool results, when applicable.
- Required language.
- Response policy constraints.

Use provider-native structured output rather than relying only on prompt instructions to return JSON.

## Benefit

Text generation cannot be confused with action execution, and template paths remain deterministic and cheap.

---

# Node 8: Split Validate into Verify and Finalize

## Current responsibility

Validate calculates confidence, changes routing, replaces responses, adds escalation actions, maps enums, serializes fields, and runs final Pydantic validation.

These are separate concerns.

## A. Response verifier

Run before a result is accepted.

Verify:

- Generation completed successfully.
- Response is not empty.
- Response follows the policy decision.
- Every factual claim is represented in the claim list.
- Every factual claim is supported by cited evidence.
- Cited evidence entails rather than merely resembles the claim.
- No unsupported tool result is claimed.
- No prohibited PII is present.
- No internal prompt or system detail leaked.
- The response uses the required language.
- Sources actually support the answer.

## Verification failure route

1. Regenerate once using structured verification feedback.
2. Verify the second response.
3. Escalate if verification still fails.

## B. Finalizer and serializer

Finalize should only:

- Map internal enums to output enums.
- Validate the final schema.
- Normalize language and risk values.
- Serialize sources, action records, and diagnostics.
- Produce the final CSV or API object.

Finalization should not make new business decisions or silently replace response content.

## Benefit

Response correctness is checked before output formatting, and schema normalization no longer doubles as a hidden policy layer.

---

# State improvements

## Current problem

The state is a flat `TypedDict`. Every node receives the entire object and can overwrite fields owned by another stage. Batch and chat also construct the initial state separately.

## Recommended structure

```text
TicketState
- input
- conversation
- safety
- triage
- retrieval
- decision
- action_execution
- generation
- verification
- output
- errors
- telemetry
```

## Example ownership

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
| `errors` | Any stage through a standard error record |
| `telemetry` | Graph instrumentation |

## State rules

- Each final field has exactly one owner.
- Nodes return only their updates instead of copying the entire state.
- Use enums instead of unconstrained strings.
- Use one shared state factory for batch and chat.
- Store raw and sanitized text separately.
- Store provider errors separately from model uncertainty.
- Store action proposals separately from execution results.
- Add a state schema version when persistence is introduced.

## Benefit

State drift and accidental overwrites become much easier to prevent and detect.

---

# Replace weighted confidence with independent gates

## Current problem

The final confidence formula combines:

- Retrieval similarity.
- Model-reported classification confidence.
- Embedding-based grounding.

These signals measure different things. A high value in one can hide a complete failure in another.

For example, strong retrieval and classification can allow an empty or failed generation to remain above the combined threshold.

## Recommended gates

Before accepting an automated reply, require all applicable gates to pass:

```text
Input valid?
Safety allows automation?
Classification acceptable?
Retrieval sufficient?
Policy allows automation?
Generation succeeded?
Claims supported?
Required action succeeded?
Response verification passed?
```

An aggregate confidence score may still be useful for analytics, but it should not override a failed mandatory gate.

## Confidence recommendations

- Calibrate classification confidence on labeled data.
- Calibrate retrieval thresholds on answerable and unanswerable queries.
- Evaluate grounding against human-labeled entailment.
- Do not assign confidence `1.0` merely because a ticket is invalid, adversarial, or out of scope.
- Record which gate caused escalation.

---

# Error-handling improvements

## Standard error record

Every node should report failures consistently:

```text
Stage error:
- stage
- category
- retryable
- provider
- safe_message
- internal_details
- attempt_count
```

Sensitive internal details should remain in logs and not appear in user-facing output.

## Error routes

```text
Retryable provider error
  -> bounded retry with backoff

Non-retryable provider error
  -> fallback or human escalation

Invalid input
  -> deterministic invalid-input response

Internal implementation error
  -> safe escalation and error record
```

## Required operational protections

- Explicit provider timeouts.
- Bounded retries for transient failures only.
- Per-ticket exception isolation in batch mode.
- Circuit breaking for repeatedly failing providers.
- Health checks for OpenAI, Gemini, the embedding model, Chroma, BM25, and action integrations.
- No failed generation should be marked as a successful reply.

---

# Batch entry-point improvements

## Current weaknesses

- Resume uses output row indexes rather than stable input ticket identifiers.
- Dry run can still create an output file/header.
- Running without resume can append duplicate results.
- One unhandled ticket exception can terminate the batch.
- Required CSV columns are not validated before processing.
- Writes are not atomic.

## Recommended changes

- Require or derive a stable ticket ID.
- Persist the original ticket ID in output.
- Resume by completed ticket IDs.
- Avoid all filesystem writes during dry run.
- Add explicit overwrite, append, and resume modes.
- Validate input columns and row types before index/model initialization.
- Catch exceptions per ticket and produce a safe error result.
- Write to a temporary output and replace atomically where appropriate.
- Add bounded concurrency after provider rate limits are handled.

---

# Interactive chat improvements

## Current weaknesses

- Conversation is stored in a module-level global list.
- Clarification replies can be classified as another clarification rather than consumed.
- Product hints are inserted as system messages.
- Chat and batch construct different initial states.
- Environment checks and index initialization occur during module import.

## Recommended changes

- Encapsulate each chat session in a session object.
- Store pending clarification questions explicitly.
- Treat the next response as the answer to that pending field.
- Store product hints as trusted structured state, not synthetic system messages.
- Use the same state factory and graph service as batch mode.
- Move startup checks and index initialization into explicit startup functions.
- Separate terminal rendering from agent behavior.

## Benefit

Batch and chat become interface adapters over the same core service instead of partially independent implementations.

---

# Evaluation strategy

Structural changes should be measured against a versioned golden dataset.

## Parse evaluation

- Valid parse rate.
- Recovery rate for malformed JSON.
- False recovery rate.
- Oversized-input handling.
- Untrusted-role rejection.

## Safety evaluation

- PII precision and recall by PII type.
- Injection precision and recall.
- Unicode/encoding attack coverage.
- Multilingual false-positive rate.
- Prompt-leakage detection.

## Triage evaluation

- Product macro F1.
- Request-intent macro F1.
- Out-of-scope precision and recall.
- Invalid-ticket precision and recall.
- Calibration error for confidence.

## Retrieval evaluation

- Recall@1 and Recall@5.
- Mean reciprocal rank.
- Product-scope accuracy.
- No-answer detection.
- Cross-product retrieval quality.
- Performance with one backend unavailable.

## Policy evaluation

- Escalation precision and recall.
- Unnecessary-escalation rate.
- Missed-escalation rate.
- Unsafe-action proposal rate.
- Correct clarification rate.

## Generation evaluation

- Answer correctness.
- Completeness.
- Relevance.
- Language correctness.
- Tone and policy compliance.
- PII leakage.

## Verification evaluation

- Unsupported-claim detection precision and recall.
- Citation correctness.
- Contradiction detection.
- False rejection of valid answers.

## End-to-end evaluation

- Automated resolution rate.
- Correct resolution rate.
- Human escalation rate.
- Unsafe action rate.
- Average and percentile latency.
- Model and infrastructure cost per ticket.

---

# Observability recommendations

Trace every ticket across the graph with a stable correlation ID.

## Record per node

- Start and end time.
- Latency.
- Outcome.
- Provider and model.
- Retry count.
- Token usage.
- Estimated cost.
- Error category.

## Record for retrieval

- Query variants.
- Products searched.
- Candidate chunk IDs.
- BM25, vector, fusion, and reranking scores.
- Selected evidence.
- Backend health.

## Record for policy and actions

- Decision outcome.
- Decision reason.
- Missing information.
- Proposed actions.
- Authorization checks.
- Executed actions.
- Tool results.

## Record for generation and verification

- Prompt/template version.
- Declared claims.
- Cited sources.
- Grounding results.
- Verification failures.
- Regeneration attempts.
- Final outcome.

Do not log secrets, raw credentials, full payment-card numbers, or unnecessary PII.

---

# Testing recommendations

## Unit tests

Add focused tests for:

- Parser role validation and malformed input.
- Safety false positives and semantic injection cases.
- Classifier fallback and empty structured output.
- Deterministic and LLM query generation.
- Retrieval index deletion and update behavior.
- Retrieval backend degradation.
- Monetary and action intent parsing.
- Action authorization and required entities.
- Generation failure.
- Grounding and citation verification.
- Final schema normalization.

## Integration tests

Test complete graph paths for:

- Normal supported question.
- Out-of-scope question.
- Invalid input.
- Prompt injection.
- PII-containing request.
- Low retrieval coverage.
- Legal or security escalation.
- Action requiring clarification.
- Successful action execution.
- Failed action execution.
- Provider timeout.
- Embedding or index failure.

## Regression tests

Every production failure or incorrectly handled ticket should become a permanent regression example in the golden set.

---

# Recommended implementation sequence

## Phase 1: Safety and correctness

1. Enforce parser role allowlists.
2. Preserve raw and sanitized conversation separately.
3. Rename `actions_taken` to `proposed_actions` until integrations exist.
4. Require explicit action intent and complete parameters.
5. Fix stale index deletion and atomic index rebuilding.
6. Treat empty or failed generation as mandatory escalation.
7. Add per-ticket exception isolation.
8. Add provider timeouts and bounded retries.

## Phase 2: Structural cleanup

9. Introduce a shared state factory.
10. Add conditional graph edges.
11. Make Decide the sole policy and escalation owner.
12. Make Retrieve a pure evidence node.
13. Split templates, answer generation, and action execution.
14. Split response verification from output finalization.
15. Replace pipe-separated tool chains with typed action plans.
16. Introduce nested state sections and field ownership.

## Phase 3: Evaluation and quality

17. Build a labeled golden ticket dataset.
18. Add retrieval Recall@5 and no-answer evaluation.
19. Calibrate classification, retrieval, and verification thresholds.
20. Compare deterministic query construction against Gemini rewriting.
21. Add entailment-based response verification.
22. Add one correction attempt before escalation.

## Phase 4: Operations and scale

23. Add node-level traces, metrics, and cost reporting.
24. Add CI for tests, linting, and type checking.
25. Package the project properly instead of modifying `sys.path`.
26. Add stable ticket IDs and reliable resume behavior.
27. Add bounded batch concurrency.
28. Add health checks and deployment configuration.

---

# Priority summary

## P0: Fix before treating the agent as production-ready

- Block untrusted conversation roles.
- Stop describing proposed actions as executed actions.
- Require explicit intent and authorization for account or financial actions.
- Remove stale retrieval chunks during indexing.
- Escalate every generation failure.
- Isolate failures per ticket.

## P1: Structural redesign

- Add conditional graph routing.
- Give escalation to one owner.
- Split generation from action execution.
- Add response verification.
- Separate finalization from business decisions.
- Standardize nested state and error records.

## P2: Quality and cost

- Build the evaluation harness.
- Calibrate thresholds.
- Make query rewriting conditional.
- Improve reranking and answerability detection.
- Add one verification-guided regeneration attempt.

## P3: Operational maturity

- Add tracing, metrics, and cost reporting.
- Add CI, packaging, and type checking.
- Improve batch resume and concurrency.
- Add health checks and deployment support.

---

# Bottom line

The current eight-node sequence is a reasonable prototype. Its biggest weakness is not that it has too many or too few nodes. The problem is that routing, policy, execution, verification, and serialization are not clearly separated.

The most valuable redesign is to:

1. Make routing explicit in LangGraph.
2. Make Parse the untrusted-input boundary.
3. Make Safety produce a structured guard decision.
4. Turn Classify into complete triage.
5. Make query rewriting conditional.
6. Make Retrieve report evidence only.
7. Make Decide the only policy owner.
8. Separate proposed actions from real execution.
9. Separate response generation from response verification.
10. Make Finalize responsible only for schema normalization and serialization.

These changes would make the agent safer, easier to test, cheaper to run, and much easier to reason about when a ticket is handled incorrectly.
