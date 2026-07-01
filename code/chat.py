"""
Interactive terminal chat for the support triage agent.

Usage:
    python code/chat.py

Type 'exit' or 'quit' to stop.
"""

import sys
import os

# Suppress ChromaDB telemetry before chromadb is imported anywhere in the import chain
os.environ["ANONYMIZED_TELEMETRY"] = "False"
os.environ["CHROMA_TELEMETRY"] = "False"

import logging
logging.getLogger("chromadb.telemetry.product.posthog").setLevel(logging.CRITICAL)

import json
import re
import time
import concurrent.futures
from dataclasses import dataclass
from pathlib import Path

# Allow `from agent.xxx import ...` regardless of cwd
sys.path.insert(0, str(Path(__file__).resolve().parent))

from dotenv import load_dotenv
load_dotenv()

for key in ("OPENAI_API_KEY", "GOOGLE_API_KEY"):
    if not os.environ.get(key):
        print(f"ERROR: {key} not set. Add it to .env", file=sys.stderr)
        sys.exit(1)

from rich.console import Console

from agent.utils.logging_setup import configure_logging
configure_logging(log_file=Path(__file__).resolve().parent.parent / "log.txt")

from agent.kb.ingestion import build_index
from agent.utils.config import INDEX_MANIFEST, BM25_CACHE_DIR
from agent.graph import graph
from agent.state import TicketState

console = Console()

# ── KB index ──────────────────────────────────────────────────────────────────
index_exists = INDEX_MANIFEST.exists() and BM25_CACHE_DIR.exists()
if not index_exists:
    console.print("[bold]Building KB index...[/bold]")
    build_index(force=False)
else:
    console.print("[green]KB index ready.[/green]")

# ── In-memory conversation history ───────────────────────────────────────────
conversation: list[dict] = []


# ── Conversational memory ─────────────────────────────────────────────────────

@dataclass
class ConvMemory:
    active_product: str | None = None       # "Claude" | "DevPlatform" | "Visa" | None
    active_issue: str | None = None         # short description of last substantive issue
    previous_request_type: str | None = None
    unresolved_issue: bool = False          # True when agent last asked a clarifying question
    turn_count: int = 0                     # substantive (graph-invoking) turns this session


# ── Intent detection ──────────────────────────────────────────────────────────

_GREETING_PAT = re.compile(
    r"^(hi+|hello+|hey+|howdy|good\s+(morning|afternoon|evening|day)|greetings|sup|what'?s\s+up)\b",
    re.IGNORECASE,
)
_THANKS_PAT = re.compile(
    r"\b(thanks?(\s+you)?|thank\s+you|cheers|much\s+appreciated|appreciate\s+(it|that)|ty|thx)\b",
    re.IGNORECASE,
)
_GOODBYE_PAT = re.compile(
    r"^(bye+|goodbye|good\s*bye|see\s+you|farewell|take\s+care|cya)\b",
    re.IGNORECASE,
)
# Multi-word phrases that unambiguously ask about capabilities
_HELP_PHRASE_PAT = re.compile(
    r"\b(what\s+can\s+you\s+do|what\s+do\s+you\s+support|how\s+does\s+this\s+work|"
    r"what\s+are\s+you|what\s+kind\s+of\s+help)\b",
    re.IGNORECASE,
)
# Bare "help" only when the whole message is just that word (optionally with "?")
_HELP_BARE_PAT = re.compile(r"^\s*help\s*\??\s*$", re.IGNORECASE)
_CONTINUATION_PAT = re.compile(
    r"\b(still\s+not|still\s+(having|getting|seeing)|same\s+(issue|problem|thing)|"
    r"as\s+i\s+(said|mentioned)|that\s+didn'?t\s+(work|help|fix)|not\s+(fixed|resolved)|"
    r"already\s+tried|tried\s+that|doesn'?t\s+work|still\s+broken)\b",
    re.IGNORECASE,
)


def detect_intent(message: str, memory: ConvMemory) -> str:
    """Classify a user message into a conversational intent token.

    Pure Python, no I/O, no model calls — must complete in < 1 ms.
    """
    msg = message.strip()
    low = msg.lower()

    if _GREETING_PAT.match(low):
        return "greeting"
    if _THANKS_PAT.search(low) and len(msg.split()) <= 6:
        return "thanks"
    if _GOODBYE_PAT.match(low):
        return "goodbye"
    if _HELP_PHRASE_PAT.search(low) or _HELP_BARE_PAT.match(low):
        return "help_request"
    # Short response to an agent clarification question
    if memory.unresolved_issue and len(msg.split()) < 5:
        return "clarification"
    if _CONTINUATION_PAT.search(low):
        return "continuation"
    return "support_issue"


# ── Fast-path responses ───────────────────────────────────────────────────────

_GREETING_FIRST = (
    "Hello! I'm the support assistant for [bold]Claude[/bold], "
    "[bold]DevPlatform[/bold], and [bold]Visa[/bold]. How can I help you today?"
)
_GREETINGS_RETURN = [
    "Hi again! What can I help you with?",
    "Hey! What's on your mind?",
    "Hello! How can I assist you?",
]
_HELP_TEXT = (
    "I can help you with:\n"
    "  • [bold]Claude[/bold] — AI assistant subscriptions, billing, model behaviour, API usage\n"
    "  • [bold]DevPlatform[/bold] — assessments, test management, invitations, API keys\n"
    "  • [bold]Visa[/bold] — card transactions, disputes, fraud, card management\n\n"
    "Just describe your issue and I'll do my best to assist."
)


def fast_response(intent: str, memory: ConvMemory) -> str | None:
    """Return a canned response string for non-support intents, or None to run the graph."""
    if intent == "greeting":
        if memory.turn_count == 0:
            return _GREETING_FIRST
        return _GREETINGS_RETURN[memory.turn_count % len(_GREETINGS_RETURN)]

    if intent == "thanks":
        suffix = " Is there anything else I can help with?" if memory.unresolved_issue else ""
        return f"You're welcome!{suffix}"

    if intent == "goodbye":
        memory.active_product = None
        memory.active_issue = None
        memory.previous_request_type = None
        memory.unresolved_issue = False
        return "Goodbye! Feel free to come back if you need help."

    if intent == "help_request":
        return _HELP_TEXT

    if intent == "clarification":
        if memory.active_product is None:
            return (
                "Could you let me know if this is about "
                "[bold]Claude[/bold], [bold]DevPlatform[/bold], or [bold]Visa[/bold]? "
                "That'll help me find the right answer."
            )
        return f"Could you give me a bit more detail about your {memory.active_product} issue?"

    # "continuation" → caller should run the graph
    return None


# ── Smart re-run gate ─────────────────────────────────────────────────────────

_KNOWN_PRODUCTS = {"claude", "devplatform", "visa"}


def _names_different_product(message: str, active: str | None) -> bool:
    """Return True when the message names a product that differs from active_product."""
    if active is None:
        return False
    named = {p for p in _KNOWN_PRODUCTS if p in message.lower()}
    return bool(named) and active.lower() not in named


def should_rerun_graph(message: str, memory: ConvMemory) -> bool:
    """Return True when the full graph pipeline should run for this message."""
    if memory.turn_count == 0:
        return True
    if _names_different_product(message, memory.active_product):
        return True
    if len(message.split()) > 30:
        return True
    # Conservative skip: short answer to an open clarification question
    if (
        memory.unresolved_issue
        and len(message.split()) <= 10
        and memory.active_product is not None
    ):
        return False
    # Short continuation phrase with known product — topic unchanged
    if _CONTINUATION_PAT.search(message) and memory.active_product is not None:
        return False
    return True


# ── Spinner wrapper ───────────────────────────────────────────────────────────

_SPINNER_PHASES = [
    (0.0, "[bold cyan]Thinking...[/bold cyan]"),
    (1.5, "[bold cyan]Retrieving knowledge...[/bold cyan]"),
    (4.0, "[bold cyan]Generating response...[/bold cyan]"),
]


def invoke_with_spinner(state: TicketState) -> tuple[dict, float]:
    """Run graph.invoke(state) in a thread while showing a live spinner.

    Returns (result_dict, latency_seconds). Propagates any graph exception.
    """
    result_holder: dict = {}
    exc_holder: dict = {}
    t0 = time.perf_counter()

    def _run() -> None:
        try:
            result_holder["result"] = graph.invoke(state)
        except Exception as exc:  # noqa: BLE001
            exc_holder["exc"] = exc

    with console.status(_SPINNER_PHASES[0][1], spinner="dots") as status:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(_run)
            phase_idx = 0
            while not future.done():
                elapsed = time.perf_counter() - t0
                next_idx = phase_idx + 1
                if next_idx < len(_SPINNER_PHASES) and elapsed >= _SPINNER_PHASES[next_idx][0]:
                    phase_idx = next_idx
                    status.update(_SPINNER_PHASES[phase_idx][1])
                time.sleep(0.1)

    latency = time.perf_counter() - t0

    if "exc" in exc_holder:
        raise exc_holder["exc"]

    return result_holder["result"], latency


# ── State builder ─────────────────────────────────────────────────────────────

def build_state(
    user_message: str,
    subject: str = "",
    company: str = "",
    product_hint: str | None = None,
) -> TicketState:
    """Pack the current conversation + new message into a fresh TicketState.

    product_hint: when set to a known product name, prepends a system context
    turn so the classifier and generator have a strong prior on the active product.
    """
    turns: list[dict] = list(conversation)

    if product_hint and product_hint in {"Claude", "DevPlatform", "Visa"}:
        # Prepend a system note that parser/generator will see in history
        turns = [
            {"role": "system", "content": f"Context hint: user previously identified product as {product_hint}."}
        ] + turns

    turns = turns + [{"role": "user", "content": user_message}]
    raw_issue = json.dumps(turns)

    return TicketState(
        raw_issue=raw_issue,
        subject=subject,
        company=company,
        turns=turns,
        last_user_message=user_message,
        pii_detected=False,
        is_adversarial=False,
        risk_level="low",
        parse_error=False,
        product_area="",
        request_type="",
        classification_confidence=0.0,
        justification="",
        search_query="",
        context_chunks=[],
        source_documents=[],
        retrieval_score=0.0,
        should_escalate=False,
        escalation_reason="",
        requires_tool=False,
        suggested_tool=None,
        response="",
        actions_taken=[],
        grounding_score=0.0,
        claim_audit=[],
        confidence_score=0.0,
        status="",
        language="en",
    )


# ── Debug printer ─────────────────────────────────────────────────────────────

def print_debug(result: dict, latency: float) -> None:
    console.rule("[dim]debug[/dim]", style="dim")
    console.print(f"  [dim]request_type    :[/dim] {result.get('request_type', '')}")
    console.print(f"  [dim]retrieval_score :[/dim] {result.get('retrieval_score', 0.0):.4f}")
    console.print(f"  [dim]grounding_score :[/dim] {result.get('grounding_score', 0.0):.4f}")
    console.print(f"  [dim]confidence_score:[/dim] {result.get('confidence_score', 0.0):.4f}")
    console.print(f"  [dim]status          :[/dim] {result.get('status', '')}")
    sources = result.get("source_documents", [])
    console.print(f"  [dim]source_documents:[/dim] {sources if sources else '[]'}")
    console.print(f"  [dim]latency         :[/dim] [bold]{latency:.2f}s[/bold]")
    console.rule(style="dim")


# ── Main chat loop ────────────────────────────────────────────────────────────

def chat_loop() -> None:
    global conversation
    memory = ConvMemory()

    console.print("\n[bold]Support Triage Agent — Interactive Chat[/bold]")
    console.print("[dim]Type 'exit' or 'quit' to stop.[/dim]\n")
    console.rule()

    while True:
        try:
            user_input = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\nGoodbye.")
            break

        if not user_input:
            continue

        if user_input.lower() in {"exit", "quit"}:
            console.print("Goodbye.")
            break

        intent = detect_intent(user_input, memory)

        # ── Fast-path: bypass graph entirely ──────────────────────────────────
        if intent in {"greeting", "thanks", "goodbye", "help_request", "clarification"}:
            response = fast_response(intent, memory)
            console.print(f"\n[bold]Agent:[/bold] {response}")
            if intent == "goodbye":
                break
            continue

        # ── Graph path ────────────────────────────────────────────────────────
        hint = memory.active_product if intent == "continuation" else None
        state = build_state(user_input, product_hint=hint)

        try:
            result, latency = invoke_with_spinner(state)
        except Exception as exc:
            console.print(f"\n[red]\[ERROR][/red] Agent raised an exception: {exc}")
            continue

        agent_response: str = result.get("response", "").strip()
        product_area: str = result.get("product_area") or ""

        # When the graph cannot identify the product on a short message, ask for clarification
        if product_area in ("", "None") and len(user_input.split()) < 5:
            clarification = (
                "\n\nCould you let me know if this is about "
                "Claude, DevPlatform, or Visa? That'll help me find the right answer."
            )
            agent_response = (agent_response + clarification) if agent_response else clarification.strip()
            memory.unresolved_issue = True
        else:
            memory.unresolved_issue = (
                result.get("status") == "escalated"
                or "?" in agent_response
            )

        # Update conversational memory
        if product_area and product_area not in ("", "None"):
            memory.active_product = product_area
        memory.previous_request_type = result.get("request_type")
        memory.active_issue = user_input[:80]
        memory.turn_count += 1

        # Append to in-memory conversation history
        conversation.append({"role": "user", "content": user_input})
        conversation.append({"role": "assistant", "content": agent_response})

        console.print(f"\n[bold]Agent:[/bold] {agent_response}")
        print_debug(result, latency)


if __name__ == "__main__":
    chat_loop()
