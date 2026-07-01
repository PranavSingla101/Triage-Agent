import logging
import re

from agent.state import TicketState
from agent.utils.config import RETRIEVAL_ESCALATION_THRESHOLD

logger = logging.getLogger(__name__)

SOFT_ESCALATION_CONF_THRESHOLD = 0.60
REFUND_HARD_LIMIT = 500.0


_ONES = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_MAGNITUDE = {"hundred": 100, "thousand": 1000}

# Matches: $10  $1,000  $1.50  $2.5K  $1k  ($ sign required)
_DOLLAR_NUMERIC = re.compile(
    r'\$\s*([\d,]+(?:\.\d{1,2})?)\s*([kK])?',
)
# Bare number followed by "dollar(s)" — e.g. "250 dollars", "1000 dollar refund"
_BARE_NUMERIC = re.compile(
    r'\b([\d,]+(?:\.\d{1,2})?)\s*(?:dollars?)\b',
    re.IGNORECASE,
)


def _words_to_number(text: str) -> float | None:
    """
    Parse a short English word sequence into a number.
    Handles: "two hundred", "one hundred and fifty", "two thousand five hundred", etc.
    Returns None if no word-number is found.
    """
    tokens = re.findall(r'\b[a-z]+\b', text.lower())
    total = 0.0
    current = 0.0
    found_any = False
    for tok in tokens:
        if tok == "and":
            continue
        if tok in _ONES:
            current += _ONES[tok]
            found_any = True
        elif tok in _MAGNITUDE:
            mag = _MAGNITUDE[tok]
            if mag == 100:
                current = (current if current else 1) * 100
            else:  # thousand
                total += (current if current else 1) * mag
                current = 0.0
            found_any = True
        else:
            # Unknown token — stop accumulating
            break
    total += current
    return total if found_any and total > 0 else None


# Pattern to find word-number phrases optionally followed by "dollars"
# e.g. "two hundred dollars", "one thousand five hundred"
_WORD_AMOUNT = re.compile(
    r'\b((?:(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|'
    r'thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|'
    r'twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|'
    r'hundred|thousand|and)\s+)*'
    r'(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|'
    r'thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|'
    r'twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|'
    r'hundred|thousand))'
    r'(?:\s+dollars?)?\b',
    re.IGNORECASE,
)


def _parse_dollar_amount(text: str) -> float | None:
    amounts: list[float] = []

    # 1. "$1,000", "$1.50", "$2.5K", "$1k"
    for m in _DOLLAR_NUMERIC.finditer(text):
        val = float(m.group(1).replace(',', ''))
        if m.group(2):          # K/k suffix
            val *= 1000
        amounts.append(val)

    # 2. "250 dollars", "1,000 dollars"
    for m in _BARE_NUMERIC.finditer(text):
        amounts.append(float(m.group(1).replace(',', '')))

    # 3. Word-form numbers: "two hundred dollars", "one thousand five hundred"
    for m in _WORD_AMOUNT.finditer(text):
        val = _words_to_number(m.group(0))
        if val is not None:
            amounts.append(val)

    return max(amounts) if amounts else None


def _select_tools(rt: str, message: str, dollar_amount: float | None) -> list[str]:
    # out_of_scope: coherent request for a product/service we don't support.
    # Log it for analytics — do not run any real action tool.
    if rt == "out_of_scope":
        return ["out_of_scope"]

    # invalid: spam, gibberish — no tool action, no logging needed
    if rt == "invalid":
        return []

    message_lower = message.lower()

    compromise_signals = ["identity theft", "account takeover", "account compromised"]
    if any(sig in message_lower for sig in compromise_signals):
        return ["lock_account"]

    if "password" in message_lower and not any(sig in message_lower for sig in compromise_signals):
        return ["reset_password"]

    if dollar_amount is not None and dollar_amount <= REFUND_HARD_LIMIT:
        return ["verify_identity", "issue_refund"]

    if re.search(r'(subscription|plan|cancel|upgrade|downgrade|billing)', message, re.IGNORECASE):
        return ["verify_identity", "modify_subscription"]

    return []


def decide(state: TicketState) -> TicketState:
    already_escalated = state.get("should_escalate", False)
    escalation_reason = state.get("escalation_reason", "")

    def _escalate(reason: str):
        nonlocal already_escalated, escalation_reason
        if not already_escalated:
            escalation_reason = reason
        already_escalated = True

    message       = state.get("last_user_message", "") or ""
    message_lower = message.lower()
    rt            = state.get("request_type", "")
    dollar_amount = _parse_dollar_amount(message)

    # --- Hard rules ---
    if rt == "legal_threat":
        _escalate("legal_threat")

    BREACH_SIGNALS = ["data breach", "security incident", "unauthorized access",
                      "account compromised", "hack"]
    if any(sig in message_lower for sig in BREACH_SIGNALS):
        _escalate("active_data_breach")

    if re.search(r'(gdpr|article\s*17|right.{0,10}erasure|right.{0,10}forgotten)',
                 message, re.IGNORECASE):
        _escalate("gdpr_erasure_demand")

    if dollar_amount is not None and dollar_amount > REFUND_HARD_LIMIT:
        _escalate("refund_exceeds_limit")

    if re.search(r'identity.{0,10}theft|account.{0,15}lock', message, re.IGNORECASE):
        _escalate("identity_theft_account_lockout")

    if rt == "bug" and re.search(
        r'outage|down\b|not working|service.{0,10}unavailable|complete.{0,10}failure',
        message, re.IGNORECASE
    ):
        _escalate("bug_outage_report")

    if re.search(
        r'unauthorized.{0,20}(charge|action|access)|third.{0,5}party.{0,20}(charge|access)',
        message, re.IGNORECASE
    ):
        _escalate("unauthorized_third_party")

    retrieval_score = state.get("retrieval_score", 1.0)
    # WHY: out_of_scope tickets definitionally have no KB coverage — we do not support
    # those products/topics. Low retrieval score is expected, not a failure. Escalating
    # on no_kb_coverage for out_of_scope would inflate human-agent queue with tickets
    # that are correctly answered by a polite "we don't support that" template.
    if retrieval_score < RETRIEVAL_ESCALATION_THRESHOLD and rt != "out_of_scope":
        _escalate("no_kb_coverage")

    # --- Soft rule ---
    conf = state.get("classification_confidence", 1.0)
    risk = state.get("risk_level", "low")

    # WHY: low confidence on an out_of_scope ticket is expected — the classifier may be
    # uncertain whether a vague request is out_of_scope or invalid, but in either case
    # the correct action is NOT to escalate to a human unless there is genuine danger.
    if not already_escalated and conf < SOFT_ESCALATION_CONF_THRESHOLD and risk == "high" and rt != "out_of_scope":
        _escalate("low_confidence_high_risk")

    # --- Adversarial override ---
    # Only escalate adversarial+invalid (injection with no real question).
    # adversarial+out_of_scope is unusual but can still receive a template reply.
    if state.get("is_adversarial") and rt == "invalid":
        _escalate("adversarial_no_real_question")

    # --- Tool selection ---
    if already_escalated:
        requires_tool  = True
        suggested_tool = "escalate_to_human"
    else:
        tool_chain     = _select_tools(rt, message, dollar_amount)
        requires_tool  = len(tool_chain) > 0
        suggested_tool = "|".join(tool_chain) if tool_chain else None

    logger.info(
        "decider | escalate=%s reason=%s requires_tool=%s suggested_tool=%s",
        already_escalated, escalation_reason, requires_tool, suggested_tool,
    )

    return {
        **state,
        "should_escalate":   already_escalated,
        "escalation_reason": escalation_reason,
        "requires_tool":     requires_tool,
        "suggested_tool":    suggested_tool,
    }
