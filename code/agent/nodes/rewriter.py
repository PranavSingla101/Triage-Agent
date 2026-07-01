from __future__ import annotations

import logging
import string

import google.generativeai as genai
from google.generativeai import GenerationConfig
from pydantic import BaseModel

from agent.state import TicketState
from agent.utils.config import GOOGLE_API_KEY, REWRITE_MODEL
from agent.utils.prompts import REWRITE_SYSTEM

logger = logging.getLogger(__name__)

# ── Gemini client (singleton) ─────────────────────────────────────────────────
genai.configure(api_key=GOOGLE_API_KEY)
_model = genai.GenerativeModel(REWRITE_MODEL)

# ── Structured output schema ──────────────────────────────────────────────────
class RewriteOutput(BaseModel):
    """
    search_query: retrieval-optimised keyword string, 5-15 words, no stopwords,
    no punctuation, no quotation marks. Must start with the product name when
    product_area is known. Must be in English. Must not be empty. Must not
    repeat the full original message verbatim. Must not contain phrases like
    'the user wants' or 'the ticket is about'.
    """
    search_query: str


# ── Minimal fallback stop-word set (used when NLTK corpus is unavailable) ────
_MINIMAL_STOPWORDS = {
    "i", "me", "my", "the", "a", "an", "is", "are", "was", "were",
    "have", "has", "be", "do", "does", "did", "this", "that", "it",
    "to", "in", "on", "of", "for", "and", "or", "not", "can", "you",
    "we", "he", "she", "they", "at", "by", "with", "from", "but",
    "so", "if", "as", "up", "out", "no", "its", "am",
}

_KNOWN_PRODUCTS = {"Claude", "DevPlatform", "Visa"}


def _get_stopwords() -> set[str]:
    try:
        from nltk.corpus import stopwords
        return set(stopwords.words("english"))
    except LookupError:
        return _MINIMAL_STOPWORDS


def _tokenise(text: str) -> list[str]:
    for ch in string.punctuation:
        text = text.replace(ch, " ")
    return text.split()


def _fallback_query(state: TicketState) -> str:
    """Deterministic NLTK-based stop-word stripping fallback. Never raises."""
    product_area: str = state.get("product_area", "") or ""
    message: str = state.get("last_user_message", "") or ""
    subject: str = state.get("subject", "") or ""

    stopwords = _get_stopwords()

    def filter_tokens(text: str) -> list[str]:
        tokens = _tokenise(text)
        return [
            t for t in tokens
            if t.lower() not in stopwords and len(t) >= 3
        ]

    tokens = filter_tokens(message)

    # Supplement with subject if body produced too few tokens
    if len(tokens) < 3:
        tokens = filter_tokens(subject) or tokens

    tokens = tokens[:12]
    query = " ".join(tokens)

    # Final safety: if everything was stop words
    if not query.strip():
        query = " ".join(filter_tokens(subject)[:12])
    if not query.strip():
        query = f"{product_area} support" if product_area and product_area != "None" else "support issue"

    # Prepend product name
    if product_area in _KNOWN_PRODUCTS:
        if not query.lower().startswith(product_area.lower()):
            query = f"{product_area} {query}"

    return query.strip()


def rewrite(state: TicketState) -> TicketState:
    product_area: str = state.get("product_area", "") or "None"
    subject: str = state.get("subject", "") or ""
    message: str = state.get("last_user_message", "") or ""

    user_prompt = (
        f"Product area: {product_area}\n"
        f"Email subject: {subject}\n"
        f"User message:\n{message}"
    )

    search_query = ""
    used_fallback = False

    try:
        response = _model.generate_content(
            [REWRITE_SYSTEM, user_prompt],
            generation_config=GenerationConfig(
                temperature=0,
                response_mime_type="application/json",
                response_schema=RewriteOutput,
            ),
        )
        parsed = RewriteOutput.model_validate_json(response.text)
        search_query = (parsed.search_query or "").strip()
        if not search_query:
            raise ValueError("Gemini returned empty search_query")
    except Exception as exc:
        logger.warning("Gemini rewrite failed (%s), using fallback.", exc)
        used_fallback = True
        search_query = _fallback_query(state)

    # Final safety check
    if not search_query:
        pa = state.get("product_area", "")
        search_query = f"{pa} support issue".strip() if pa and pa != "None" else "support issue"

    if used_fallback:
        logger.info("rewrite | fallback query: %r", search_query)
    else:
        logger.info("rewrite | gemini query: %r", search_query)

    return {**state, "search_query": search_query}
