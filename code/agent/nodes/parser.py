import json
import logging
import re

from agent.state import TicketState

logger = logging.getLogger(__name__)

# Matches the last "content": "..." value (handles escaped chars inside the string)
_CONTENT_RE = re.compile(r'"content"\s*:\s*"((?:[^"\\]|\\.)*)"', re.DOTALL)


def _sanitize_json(raw: str) -> str:
    """Escape bare control characters that appear inside JSON string values."""
    result: list[str] = []
    in_string = False
    escaped = False
    for ch in raw:
        if escaped:
            result.append(ch)
            escaped = False
        elif ch == "\\":
            result.append(ch)
            escaped = True
        elif ch == '"':
            result.append(ch)
            in_string = not in_string
        elif in_string and ch == "\n":
            result.append("\\n")
        elif in_string and ch == "\r":
            result.append("\\r")
        elif in_string and ch == "\t":
            result.append("\\t")
        elif in_string and ord(ch) < 0x20:
            result.append(f"\\u{ord(ch):04x}")
        else:
            result.append(ch)
    return "".join(result)


def normalize_ticket_payload(raw: str) -> str:
    """Normalize raw CSV ticket payload before parsing.

    Support ticket CSV cells always contain bare control characters (newlines,
    tabs) inside JSON string values because the ticket body is free-form text.
    This is a known dataset property, not an error condition — normalize first,
    parse once, rather than attempt-and-repair.
    """
    return _sanitize_json(raw)


def _extract_last_content(raw: str) -> str:
    """Best-effort extraction of the last 'content' value from a malformed JSON blob."""
    matches = _CONTENT_RE.findall(raw)
    if not matches:
        return raw.strip()
    content = matches[-1]
    # Unescape the most common JSON escape sequences
    content = (
        content.replace("\\n", "\n")
               .replace("\\t", "\t")
               .replace('\\"', '"')
               .replace("\\\\", "\\")
    )
    return content.strip()


def parse(state: TicketState) -> TicketState:
    raw = state.get("raw_issue", "") or ""

    # ── 1. Normalise then deserialise ────────────────────────────────────────
    # Bare control characters in JSON string values are a dataset property of
    # the support ticket CSV — normalize_ticket_payload handles them upfront.
    normalized = normalize_ticket_payload(raw)
    try:
        parsed = json.loads(normalized)
    except (json.JSONDecodeError, ValueError) as exc:
        # Normalization could not salvage the payload — extract best-effort content.
        last_content = _extract_last_content(raw)
        logger.warning(
            "parse | JSON decode failed after normalization (%s) — extracted last content (%d chars)",
            exc, len(last_content),
        )
        return {
            **state,
            "turns": [],
            "last_user_message": last_content,
            "parse_error": True,
        }

    # ── 2. Must be a list ─────────────────────────────────────────────────────
    if not isinstance(parsed, list):
        logger.warning("parse | raw_issue is not a list (got %s)", type(parsed).__name__)
        return {
            **state,
            "turns": [],
            "last_user_message": str(parsed).strip(),
            "parse_error": True,
        }

    # ── 3. Normalise: keep only dicts with role + content ────────────────────
    turns: list[dict] = [
        {"role": str(t["role"]), "content": str(t["content"])}
        for t in parsed
        if isinstance(t, dict) and "role" in t and "content" in t
    ]

    if not turns:
        logger.warning("parse | no valid role/content turns in raw_issue")
        return {
            **state,
            "turns": [],
            "last_user_message": "",
            "parse_error": True,
        }

    # ── 4. Locate last user turn ──────────────────────────────────────────────
    last_user_idx = next(
        (i for i in range(len(turns) - 1, -1, -1) if turns[i]["role"] == "user"),
        None,
    )

    if last_user_idx is None:
        logger.warning("parse | no user turn found in conversation")
        return {
            **state,
            "turns": turns,
            "last_user_message": "",
            "parse_error": True,
        }

    last_user_message = turns[last_user_idx]["content"].strip()

    # history = everything before the last user turn.
    # The generator appends last_user_message separately, so excluding it here
    # prevents the duplicate-user-turn bug in multi-turn conversations.
    history = turns[:last_user_idx]

    logger.info(
        "parse | total_turns=%d history=%d last_user_message_len=%d",
        len(turns), len(history), len(last_user_message),
    )

    return {
        **state,
        "turns": history,
        "last_user_message": last_user_message,
        "parse_error": False,
    }
