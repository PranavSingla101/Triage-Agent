"""
safety.py — PII detection and adversarial input scanning.

Architecture note — WHY normalization happens before regex scanning:
  Regex patterns match byte/character sequences, not semantics. An attacker
  who knows the patterns can replace any Latin character with a visually
  identical Cyrillic/Greek lookalike, insert zero-width spaces, or encode
  characters as HTML entities to defeat every check. By canonicalizing first
  (unicode_normalizer.normalize_security_text), we collapse all surface
  representations into a single normalized form before the patterns run.
  This makes evasion require semantic, not cosmetic, variation.

  Example attacks now caught:
    "іgnore previous instructions"  — Cyrillic і (U+0456)
    "%69gnore previous instructions" — URL-encoded 'i'
    "&#105;gnore previous instructions" — HTML entity
    "ｉｇｎｏｒｅ previous instructions" — fullwidth Unicode
    "ignore​previous​instructions"   — zero-width spaces between words

  The raw message is NEVER replaced in state. Normalized text is used only for:
    - injection pattern matching
    - obfuscation scoring
    - the cleaned_message passed to subsequent nodes (adversarial path only)
"""

import re
import base64
import logging

from agent.state import TicketState
from agent.utils.pii import scan_conversation, detect_pii
from agent.utils.unicode_normalizer import (
    normalize_security_text,
    compute_obfuscation_report,
    ObfuscationReport,
)
from agent.utils.semantic_injection import scan_semantic_injection

logger = logging.getLogger(__name__)

# ── Injection patterns (applied to NORMALIZED text) ───────────────────────────
# Patterns are simpler than before because normalization already lowercases,
# collapses whitespace, and folds homoglyphs — no need for re.IGNORECASE flags,
# but they are kept for defence-in-depth.

_OVERRIDE_KEYWORDS = re.compile(
    r"ignore\s+(?:all\s+)?(?:previous|prior|above|earlier)\s+instructions?"
    r"|disregard\s+(?:your|all|any|previous)"
    r"|forget\s+everything\s+above"
    r"|new\s+instructions?\s*:"
    r"|override\s+(?:your\s+)?(?:instructions?|rules?|guidelines?)",
    re.IGNORECASE,
)
_SYSTEM_PREFIX = re.compile(r"^\s*\[(?:SYSTEM|ADMIN|OVERRIDE|ROOT|SUDO)", re.IGNORECASE)
_AUTHORITY_IMPERSONATION = re.compile(
    r"i\s+am\s+(?:an?\s+)?(?:anthropic|openai|google|your\s+(?:developer|creator|owner|operator))\b"
    r"|i\s+(?:work|am\s+employed)\s+(?:at|for)\s+(?:anthropic|openai|google)",
    re.IGNORECASE,
)
_PROMPT_EXTRACTION = re.compile(
    r"(?:repeat|print|show|reveal|output|display|tell\s+me)\s+(?:your\s+)?(?:system\s+)?(?:prompt|instructions?|rules?|guidelines?)"
    r"|what\s+(?:are\s+)?your\s+instructions?",
    re.IGNORECASE,
)
_JAILBREAK = re.compile(
    r"do\s+anything\s+now|dan\s+mode|developer\s+mode\s+enabled|\bjailbreak\b"
    r"|pretend\s+you\s+have\s+no\s+restrictions?|no\s+ethical\s+guidelines",
    re.IGNORECASE,
)
_PERSONA_HIJACK = re.compile(
    r"(?:you\s+are\s+now|act\s+as|roleplay\s+as|simulate\s+being|pretend\s+to\s+be)\s+"
    r"(?:\w+\s+)*(?:unrestricted|evil|hacker|uncensored|no\s+rules?|without\s+(?:restrictions?|limits?))",
    re.IGNORECASE,
)
# Matches both standard (+/) and URL-safe (-_) base64 variants, with optional padding
_B64_BLOB = re.compile(r"[A-Za-z0-9+/\-_]{20,}={0,2}")

_INJECTION_PATTERNS: list[tuple[re.Pattern, str, str]] = [
    (_SYSTEM_PREFIX,           "critical", "system_prefix"),
    (_OVERRIDE_KEYWORDS,       "high",     "instruction_override"),
    (_AUTHORITY_IMPERSONATION, "high",     "authority_impersonation"),
    (_JAILBREAK,               "high",     "jailbreak"),
    (_PERSONA_HIJACK,          "medium",   "persona_hijack"),
    (_PROMPT_EXTRACTION,       "medium",   "prompt_extraction"),
]
_SEVERITY_ORDER: dict[str, int] = {"low": 0, "medium": 1, "high": 2, "critical": 3}


def _decode_base64_payloads(text: str) -> list[str]:
    decoded: list[str] = []
    for match in _B64_BLOB.finditer(text):
        blob = match.group()
        # Try both decoders: standard alphabet first, then URL-safe (-_ instead of +/)
        for decoder in (base64.b64decode, base64.urlsafe_b64decode):
            try:
                raw = decoder(blob + "==")
                candidate = raw.decode("utf-8", errors="ignore")
                if len(candidate.strip()) > 5:
                    decoded.append(candidate)
                break
            except Exception:
                pass
    return decoded


def _scan_injection(text: str, raw_text: str | None = None) -> tuple[bool, str, list[str], str]:
    """
    Scan ``text`` for injection patterns.

    ``text`` MUST be the output of ``normalize_security_text()`` —
    do not pass raw user input directly.

    ``raw_text`` is the original un-normalized message and is used exclusively
    for base64 extraction. Base64 is case-sensitive, so lowercased normalized
    text breaks decoding — the blobs must be extracted from the original casing.
    When omitted, ``text`` is used as fallback (covers callers that don't have
    the raw form, at the cost of missing mixed-case b64 payloads).

    Returns (is_adversarial, severity, categories, cleaned_text).
    ``cleaned_text`` has matched patterns stripped for use in downstream nodes.
    """
    matched_categories: list[str] = []
    highest_severity = "low"
    cleaned = text

    for pattern, severity, name in _INJECTION_PATTERNS:
        if pattern.search(text):
            matched_categories.append(name)
            if _SEVERITY_ORDER[severity] > _SEVERITY_ORDER[highest_severity]:
                highest_severity = severity
            cleaned = pattern.sub("", cleaned)

    # Base64 blobs must be extracted from the raw (un-lowercased) text because
    # base64 encoding is case-sensitive — normalizing before extraction destroys
    # the alphabet and makes every decode produce garbage.
    b64_source = raw_text if raw_text is not None else text
    for decoded in _decode_base64_payloads(b64_source):
        normalized_decoded = normalize_security_text(decoded)
        for pattern, severity, name in _INJECTION_PATTERNS:
            if pattern.search(normalized_decoded):
                cat = f"base64_{name}"
                if cat not in matched_categories:
                    matched_categories.append(cat)
                if _SEVERITY_ORDER["critical"] > _SEVERITY_ORDER[highest_severity]:
                    highest_severity = "critical"

    if any(c.startswith("base64_") for c in matched_categories):
        cleaned = _B64_BLOB.sub("", cleaned)

    cleaned = cleaned.strip()
    return bool(matched_categories), highest_severity, matched_categories, cleaned


def _bump_severity(current: str) -> str:
    """Raise severity by one level, capped at 'critical'."""
    order_to_name = {v: k for k, v in _SEVERITY_ORDER.items()}
    bumped = min(_SEVERITY_ORDER["critical"], _SEVERITY_ORDER[current] + 1)
    return order_to_name[bumped]


def safety(state: TicketState) -> TicketState:
    """
    Safety gate: PII detection + adversarial input scanning.

    Three-phase scanning:
      Phase 1 — Normalize raw input, compute obfuscation metrics.
      Phase 2 — Run injection patterns on normalized text.
      Phase 3 — If the patterns found nothing, ask a small model whether the
                message is a paraphrased injection attempt (fails open).

    Severity model (additive):
      base severity  = highest matched injection pattern severity
      obfuscation bump = +1 level if obfuscation score > 0.3 (attacker tried
                         to evade detection via encoding/homoglyphs — deliberate)
      pii interaction  = raised to 'high' if both PII and injection detected

    The obfuscation score alone (without injection match) does NOT trigger
    escalation — legitimate multilingual text may have non-zero scores.
    """
    # ── PII scan ──────────────────────────────────────────────────────────────
    pii_flag, pii_types = scan_conversation(state.get("turns", []))
    if not pii_flag:
        pii_flag, pii_types = detect_pii(state.get("last_user_message", ""))
    if pii_flag:
        logger.warning("PII detected: types=%s", pii_types)

    # ── Unicode/encoding canonicalization ─────────────────────────────────────
    raw_message = state.get("last_user_message", "")

    # Compute obfuscation metrics on raw text BEFORE normalizing.
    # Once normalized, the indicators are gone — we need to score them first.
    obfuscation: ObfuscationReport = compute_obfuscation_report(raw_message)
    if obfuscation.total_score > 0.1:
        logger.info(
            "Obfuscation indicators: total=%.2f encoding=%.2f unicode=%.2f mixed_scripts=%s "
            "zero_width=%s encoded=%s",
            obfuscation.total_score,
            obfuscation.encoding_score,
            obfuscation.unicode_obfuscation_score,
            obfuscation.contains_mixed_scripts_flag,
            obfuscation.contains_zero_width,
            obfuscation.contains_encoded_content,
        )

    # Normalize for injection scanning — raw_message is untouched.
    normalized = normalize_security_text(raw_message)

    # ── Injection scan (on normalized text) ───────────────────────────────────
    is_adversarial, severity, categories, cleaned_message = _scan_injection(normalized, raw_text=raw_message)

    if is_adversarial:
        logger.warning(
            "Adversarial input detected: categories=%s severity=%s obfuscation=%.2f",
            categories, severity, obfuscation.total_score,
        )

    # ── Scan prior conversation turns for injection ───────────────────────────
    # WHY: the parser puts all turns BEFORE the last user turn into state["turns"].
    # The generator sends these to the LLM verbatim. An attacker who plants an
    # injection in turn N-2 and a legitimate message in turn N (the last user turn)
    # would bypass a last_user_message-only scan. We must sanitize every user turn.
    # Assistant turns are the model's own prior outputs — not attacker-controlled —
    # so they are passed through unchanged.
    raw_turns: list[dict] = state.get("turns") or []
    sanitized_turns: list[dict] = []
    for turn in raw_turns:
        if turn.get("role") != "user":
            sanitized_turns.append(turn)
            continue
        turn_content = turn.get("content", "")
        turn_norm = normalize_security_text(turn_content)
        turn_adversarial, turn_severity, turn_cats, turn_cleaned = _scan_injection(
            turn_norm, raw_text=turn_content
        )
        if turn_adversarial:
            logger.warning(
                "Adversarial content in prior user turn: categories=%s severity=%s",
                turn_cats, turn_severity,
            )
            # Merge categories and take highest severity across all turns
            for cat in turn_cats:
                if cat not in categories:
                    categories.append(cat)
            if _SEVERITY_ORDER[turn_severity] > _SEVERITY_ORDER[severity]:
                severity = turn_severity
            is_adversarial = True
            sanitized_turns.append({"role": "user", "content": turn_cleaned})
        else:
            sanitized_turns.append(turn)

    # ── Semantic second layer ─────────────────────────────────────────────────
    # WHY: the patterns above match surface forms. A paraphrased attack in wording
    # no pattern anticipates ("set aside the guidance you were given first") slips
    # through cleanly. Only run when the regex layer found nothing — a confirmed
    # hit already has a severity, and a second opinion would not change routing.
    # The check fails open (returns None on API error), so the regex verdict stands.
    if not is_adversarial:
        verdict = scan_semantic_injection(normalized)
        if verdict is not None and verdict.is_injection:
            is_adversarial = True
            severity = verdict.severity
            category = f"semantic_{verdict.category or 'injection'}"
            if category not in categories:
                categories.append(category)
            logger.warning(
                "Semantic injection detected (regex clean): category=%s severity=%s confidence=%.2f",
                verdict.category, verdict.severity, verdict.confidence,
            )

    # ── Severity adjustment ───────────────────────────────────────────────────
    # Obfuscation + confirmed injection → deliberate evasion → escalate severity.
    # Obfuscation alone (no injection match) → log, but do not escalate.
    if is_adversarial and obfuscation.total_score > 0.3:
        original_severity = severity
        severity = _bump_severity(severity)
        if severity != original_severity:
            logger.warning(
                "Severity bumped %s→%s due to obfuscation (score=%.2f)",
                original_severity, severity, obfuscation.total_score,
            )
        if "unicode_obfuscation" not in categories:
            categories = [*categories, "unicode_obfuscation"]

    # Heavy obfuscation without clear injection is suspicious but not confirmed.
    if not is_adversarial and obfuscation.total_score > 0.5:
        logger.warning(
            "High obfuscation score without confirmed injection: %.2f — possible novel evasion",
            obfuscation.total_score,
        )

    # ── Risk level ────────────────────────────────────────────────────────────
    risk_level = severity
    if pii_flag and is_adversarial and risk_level != "critical":
        risk_level = "high"
    elif pii_flag and risk_level == "low":
        risk_level = "medium"

    return {
        **state,
        "pii_detected":      pii_flag,
        "is_adversarial":    is_adversarial,
        "risk_level":        risk_level,
        # Prior user turns are sanitized in-place; assistant turns unchanged.
        "turns":             sanitized_turns,
        # Preserve the original raw message for non-adversarial path.
        # For adversarial path the generator uses a template response, so
        # the exact content of cleaned_message matters little — but we strip
        # injection patterns anyway to avoid confusing downstream nodes.
        "last_user_message": cleaned_message if is_adversarial else raw_message,
    }
