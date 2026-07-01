# Implementation Plan: Improving CLI / Chat Support

**Scope:** `code/chat.py` only. The batch pipeline (`main.py`, CSV, `output.csv`, the LangGraph nodes, `TicketState`) must not be touched.

---

## Overview

The current `chat.py` runs every user message through the full 7-node LangGraph pipeline. This causes:
- Conversational intents (greetings, thanks) to be classified as `invalid`
- Robotic responses because the generator is built for formal ticket resolution
- Unnecessary retrieval on every turn even when the topic has not changed
- Silent terminal freeze while the graph runs
- ChromaDB telemetry noise in the terminal

The fix is a **lightweight conversational layer** added inside `chat.py` that wraps the existing graph. The graph itself is untouched.

---

## Step 1 — Suppress ChromaDB Telemetry

**Where:** Top of `chat.py`, before any ChromaDB-touching import.

**What to do:**
- Set `os.environ["ANONYMIZED_TELEMETRY"] = "False"` and `os.environ["CHROMA_TELEMETRY"] = "False"` immediately after the standard `import os` line, before the `from agent.kb.ingestion import build_index` import.
- This must happen before the `chromadb` module is first imported anywhere in the import chain; placing it before the `agent` imports satisfies that requirement.
- No change to any other file.

---

## Step 2 — Add `rich` Imports and Console Setup

**Where:** Import block in `chat.py`.

**What to do:**
- Import `Console` and `Status` from `rich.console`.
- Import `Panel`, `Text`, and `Rule` from `rich` for cleaner turn display.
- Create a single module-level `console = Console()` instance.
- Replace the plain `print(DIVIDER)` calls with `console.rule()` equivalents.
- The existing `print_debug()` function stays; its output format does not change — it will be called with `console.print()` instead of `print()` to keep output consistent under `rich`.

---

## Step 3 — Define Conversational Memory Dataclass

**Where:** Inside `chat.py`, after imports and before `build_state()`.

**What to do:**

Create a simple Python `dataclass` (no external libraries) called `ConvMemory` with these fields:

| Field | Type | Purpose |
|---|---|---|
| `active_product` | `str \| None` | Last confirmed product area ("Claude", "DevPlatform", "Visa", or `None`) |
| `active_issue` | `str \| None` | Short description of the last substantive issue |
| `previous_request_type` | `str \| None` | `request_type` from the last graph result |
| `unresolved_issue` | `bool` | `True` if the last turn was a clarification request from the agent |
| `turn_count` | `int` | How many substantive (non-conversational) turns have run through the graph |

Instantiate one `ConvMemory()` at the top of `chat_loop()`. It lives only for the session; no file persistence is needed.

---

## Step 4 — Implement Conversational Intent Detector

**Where:** New function `detect_intent(message: str) -> str` inside `chat.py`.

**What to do:**

Write a pure-Python function (no LLM call, no imports beyond `re`) that returns one of these string tokens:

| Token | Trigger examples |
|---|---|
| `"greeting"` | "hi", "hello", "hey", "good morning", "howdy" |
| `"thanks"` | "thanks", "thank you", "cheers", "appreciate it", "ty" |
| `"goodbye"` | "bye", "goodbye", "see you", "later", "exit" (but NOT the literal "exit"/"quit" handled earlier) |
| `"help_request"` | "help", "what can you do", "what do you support", "how does this work" |
| `"clarification"` | very short messages (< 5 tokens) when `memory.unresolved_issue` is `True` |
| `"continuation"` | message explicitly references prior turn: "that", "it", "the same issue", "still not working", "as I said" |
| `"support_issue"` | anything else — route to the full graph |

Implementation approach:
- Lowercase + strip the message.
- Check each category via a small set of `re.search` patterns or word-boundary checks.
- Check `"clarification"` only when `memory.unresolved_issue is True` and `len(message.split()) < 5`.
- Check `"continuation"` via a small set of anaphoric keywords.
- Default to `"support_issue"`.

This function must be fast (< 1 ms) — no I/O, no model calls.

---

## Step 5 — Implement Fast-Path Responders

**Where:** New function `fast_response(intent: str, memory: ConvMemory) -> str` inside `chat.py`.

**What to do:**

Return a natural-language string for each non-support intent. These responses must NOT go through the graph:

- **greeting:** Vary 2–3 phrasings based on `memory.turn_count`. First greeting: introduce the agent and the products it supports. Subsequent greetings: short acknowledgement.
- **thanks:** Short warm acknowledgement. If `memory.unresolved_issue` is `True`, append "Is there anything else I can help with?".
- **goodbye:** Polite farewell. Clear `memory` fields.
- **help_request:** One-paragraph description of supported products (Claude, DevPlatform, Visa) and how to ask a question.
- **clarification:** Prompt the user for the missing information. If `memory.active_product` is `None`, ask which product they need help with. Otherwise, ask them to elaborate on the issue.
- **continuation:** Do NOT skip the graph here — return `None` to signal the caller to run the graph with the previous `memory.active_product` injected into the state.

The function returns `str | None`. `None` means "run the graph". Any string means "print this directly".

---

## Step 6 — Implement Smart Re-Run Gate

**Where:** New function `should_rerun_graph(message: str, memory: ConvMemory) -> bool` inside `chat.py`.

**What to do:**

Before invoking the graph for a `"support_issue"` or `"continuation"` intent, check whether the full pipeline needs to run:

**Always rerun if:**
- `memory.turn_count == 0` (first substantive turn)
- The message explicitly names a different product than `memory.active_product`
- The message is longer than 30 tokens (complex new query)

**Skip retrieval/classification rerun (reuse previous context) if:**
- `memory.turn_count > 0`
- `memory.unresolved_issue is True` and message length ≤ 10 tokens (likely answering the agent's clarifying question)
- Message starts with a continuation keyword and `memory.active_product` is set

For now, return `True` (always rerun) by default and return `False` only in the conservative short-message + continuation case. This keeps the implementation simple while still providing a meaningful optimization.

Note: The actual graph invocation path does not change; this gate simply decides whether to call `graph.invoke()` or to assemble a lightweight response from memory.

---

## Step 7 — Add Rich Spinner Around Graph Invocation

**Where:** New helper function `invoke_with_spinner(state: TicketState) -> tuple[dict, float]` inside `chat.py`.

**What to do:**

- Wrap `graph.invoke(state)` inside a `with console.status(..., spinner="dots"):` block.
- The status message should progress through three phases using a simple elapsed-time check:
  - 0–1 s: "Thinking..."
  - 1–3 s: "Retrieving knowledge..."
  - 3 s+: "Generating response..."
  
  Since `rich`'s `Status` context manager does not natively support mid-block message updates via a simple API, implement this by running `graph.invoke(state)` in a `concurrent.futures.ThreadPoolExecutor` with a single worker thread, then polling `future.done()` every 0.1 s in the main thread while updating `status.update(...)`. Stop polling as soon as the future completes.

- Measure wall-clock latency using `time.perf_counter()` around the actual `graph.invoke()` call (inside the worker thread).
- If the graph raises an exception, let it propagate after the spinner exits. Catch it in `chat_loop()` as before.
- Return `(result_dict, latency_seconds)`.

This is the only place in `chat.py` that calls `graph.invoke()`. The existing direct call in `chat_loop()` is replaced by a call to this helper.

---

## Step 8 — Update `build_state` to Accept Product Hint

**Where:** `build_state()` function in `chat.py`.

**What to do:**

Add an optional `product_hint: str | None = None` parameter. When provided and `product_hint` is one of "Claude", "DevPlatform", "Visa", prepend a system-level note to `turns` so the classifier has a strong prior signal:

```
{"role": "system", "content": "Context hint: user previously identified product as {product_hint}."}
```

This does not change `TicketState`'s schema — system turns are valid in the `turns` list and the existing parser already ignores non-user/assistant roles gracefully.

**Important:** Only do this when `memory.active_product` is set and `should_rerun_graph()` returns `False` (the continuation path). On fresh support issues, do not inject the hint so classification runs unbiased.

---

## Step 9 — Update `print_debug` for Rich and Latency

**Where:** `print_debug()` in `chat.py`.

**What to do:**
- Replace bare `print()` calls with `console.print()`.
- Show latency prominently: `"  latency: {latency:.2f}s"`.
- Move the debug block to print *after* the agent response (already the case) but visually separate it with `console.rule("[dim]debug[/dim]", style="dim")`.
- Keep all existing fields: `request_type`, `retrieval_score`, `grounding_score`, `confidence_score`, `status`, `source_documents`, `latency`.

---

## Step 10 — Rewrite `chat_loop()` to Wire Everything Together

**Where:** `chat_loop()` in `chat.py`.

**What to do (logical flow per turn):**

```
1. Read user input (same as today).
2. Handle "exit"/"quit" (same as today).
3. Call detect_intent(user_input).
4. If intent in {greeting, thanks, goodbye, help_request, clarification}:
     response = fast_response(intent, memory)
     console.print(f"\nAgent: {response}")
     if intent == "goodbye": break
     continue   # skip graph entirely
5. If intent == "continuation":
     if should_rerun_graph(user_input, memory):
         state = build_state(user_input, product_hint=memory.active_product)
         result, latency = invoke_with_spinner(state)
     else:
         # Lightweight reply: reuse last context, just generate a short follow-up
         # (simplest implementation: still call graph but with product hint injected)
         state = build_state(user_input, product_hint=memory.active_product)
         result, latency = invoke_with_spinner(state)
6. If intent == "support_issue":
     state = build_state(user_input)
     result, latency = invoke_with_spinner(state)
7. Extract agent_response from result.
8. Update memory:
     memory.active_product = result.get("product_area") or memory.active_product
     memory.previous_request_type = result.get("request_type")
     memory.active_issue = user_input[:80]
     memory.unresolved_issue = (result.get("status") == "escalated") or \
                               ("?" in result.get("response",""))
     memory.turn_count += 1
9. Append to conversation history (same as today).
10. Print agent response with console.print().
11. Call print_debug(result, latency).
```

---

## Step 11 — Handle Clarification Prompts from the Graph

**Where:** Still inside `chat_loop()`, after receiving the graph result.

**What to do:**

After step 7 above, inspect `result.get("product_area")`:
- If `product_area` is `""` or `"None"` and the user's message was short (< 5 words), print an additional clarification prompt:
  > "Could you let me know if this is about **Claude**, **DevPlatform**, or **Visa**? That'll help me find the right answer."
- Set `memory.unresolved_issue = True`.
- Do NOT re-invoke the graph; this prompt is generated locally.

---

## Step 12 — Test the Fast-Path

**How to verify (manual):**

| Input | Expected behaviour |
|---|---|
| "hello" | Greeting response, no graph call (latency should be < 50 ms) |
| "thanks" | Acknowledgement, no graph call |
| "I cannot login to Claude" | Spinner shown → full graph → structured response |
| "still not working" (after above) | Spinner shown → graph with Claude hint → response |
| "what do you support?" | Help text, no graph call |
| "bye" | Farewell, loop exits |

The batch pipeline test: `python code/main.py` must produce the same `output.csv` as before — run a quick diff against a known-good output to confirm nothing changed.

---

## File Change Summary

| File | Change type | Details |
|---|---|---|
| `code/chat.py` | Modify | All changes: telemetry suppression, rich imports, `ConvMemory`, `detect_intent`, `fast_response`, `should_rerun_graph`, `invoke_with_spinner`, updated `build_state`, updated `print_debug`, rewritten `chat_loop` |
| `code/main.py` | **None** | Untouched |
| `code/agent/**` | **None** | Untouched |
| `support_tickets/output.csv` | **None** | Untouched |

All changes are self-contained to `chat.py`. The existing graph nodes, `TicketState`, retrieval pipeline, validator, and batch CSV flow are identical.

---

## Dependencies

`rich` is the only new dependency used in `chat.py`. Verify it is already in `requirements.txt` (it is used elsewhere in the project); if not, add `rich>=13.0.0`.

`concurrent.futures` is part of the Python standard library — no new install needed.
