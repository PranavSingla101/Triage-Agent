import logging
from typing import Literal
from pydantic import BaseModel, Field
from openai import OpenAI
from agent.state import TicketState
from agent.utils.config import OPENAI_API_KEY, CLASSIFY_MODEL
from agent.utils.prompts import CLASSIFY_SYSTEM

logger = logging.getLogger(__name__)

# ── Structured output schema ──────────────────────────────────────────────────

class ClassificationOutput(BaseModel):
    product_area: Literal["Claude", "DevPlatform", "Visa", "None"] = Field(
        description=(
            "Which product the ticket is about. "
            "Use 'None' only when the body gives no usable signal."
        )
    )
    request_type: Literal[
        "general_question", "product_issue", "feature_request", "bug",
        "billing", "fraud", "privacy", "security", "legal_threat",
        "out_of_scope", "invalid",
    ] = Field(
        description=(
            "The nature of the request. Use the most specific applicable type. "
            "'out_of_scope' = coherent but unrelated to Claude/DevPlatform/Visa (e.g. asking "
            "about a Microsoft product, weather, unrelated legal advice). "
            "'invalid' = spam, gibberish, test submissions with no discernible intent."
        )
    )
    classification_confidence: float = Field(
        ge=0.0, le=1.0,
        description="Your confidence in the above classification, 0.0–1.0.",
    )
    justification: str = Field(
        description=(
            "1–2 sentences explaining why you chose this product_area and request_type. "
            "Reference specific words or phrases from the ticket body."
        )
    )
    language: str = Field(
        description=(
            "ISO 639-1 two-letter code for the language of the ticket body "
            "(e.g. 'en', 'es', 'fr', 'de', 'pt', 'ar', 'zh', 'ja', 'hi'). "
            "Detect from the body text. Default to 'en' only when the body is empty or undetectable."
        )
    )


# ── Request-type mapping (used by validator in Phase 10) ─────────────────────

REQUEST_TYPE_MAP: dict[str, str] = {
    "general_question": "product_issue",
    "product_issue":    "product_issue",
    "feature_request":  "feature_request",
    "bug":              "bug",
    "billing":          "product_issue",
    "fraud":            "product_issue",
    "privacy":          "product_issue",
    "security":         "product_issue",
    "legal_threat":     "product_issue",
    # out_of_scope maps to "invalid" in the output CSV to comply with the spec enum
    # {"product_issue", "feature_request", "bug", "invalid"}.
    # Internal routing throughout the pipeline continues to use "out_of_scope" in state;
    # this mapping only fires at the final output stage in validator.py.
    "out_of_scope":     "invalid",
    "invalid":          "invalid",
}

def map_request_type(internal_type: str) -> str:
    return REQUEST_TYPE_MAP.get(internal_type, "product_issue")


# ── OpenAI client (singleton) ─────────────────────────────────────────────────

_client: OpenAI | None = None

def _get_client() -> OpenAI:
    global _client
    if _client is None:
        _client = OpenAI(api_key=OPENAI_API_KEY)
    return _client


# ── User message builder ──────────────────────────────────────────────────────

def _build_user_message(state: TicketState) -> str:
    company    = state.get("company") or "Unknown"
    subject    = state.get("subject") or "(no subject)"
    message    = state.get("last_user_message") or "(empty)"
    risk_level = state.get("risk_level", "low")
    return (
        f"Company (user-reported, may be wrong): {company}\n"
        f"Subject (user-written, may be misleading): {subject}\n"
        f"Risk level (from safety layer): {risk_level}\n\n"
        f"Ticket body:\n{message}"
    )


# ── Node function ─────────────────────────────────────────────────────────────

def classify(state: TicketState) -> TicketState:
    user_msg = _build_user_message(state)

    try:
        completion = _get_client().beta.chat.completions.parse(
            model=CLASSIFY_MODEL,
            messages=[
                {"role": "system", "content": CLASSIFY_SYSTEM},
                {"role": "user",   "content": user_msg},
            ],
            response_format=ClassificationOutput,
        )
        result: ClassificationOutput | None = completion.choices[0].message.parsed

        if result is None:
            refusal = completion.choices[0].message.refusal
            raise ValueError(f"model returned no structured output (refusal={refusal!r})")

    except Exception as exc:
        # WHY: a classifier failure (API error, refusal, empty parse) is not a legitimate
        # low-confidence classification — it means we have no signal at all. Forcing
        # escalation here (rather than relying on the downstream soft confidence rule,
        # which only fires when risk_level == "high") guarantees the ticket is routed to
        # a human instead of silently falling through to generate() as an ordinary,
        # if uncertain, "general_question".
        logger.error("Classifier failed: %s", exc)
        return {
            **state,
            "product_area":              "None",
            "request_type":              "general_question",
            "classification_confidence": 0.0,
            "justification":             f"Classifier error: {type(exc).__name__}",
            "language":                  state.get("language") or "en",
            "should_escalate":           True,
            "escalation_reason":         "classifier_failure",
        }

    logger.info(
        "Classified — product=%s type=%s confidence=%.2f language=%s",
        result.product_area, result.request_type, result.classification_confidence, result.language,
    )

    return {
        **state,
        "product_area":              result.product_area,
        "request_type":              result.request_type,
        "classification_confidence": result.classification_confidence,
        "justification":             result.justification,
        "language":                  result.language or "en",
    }
