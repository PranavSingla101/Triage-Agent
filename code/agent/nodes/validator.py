import json
import logging
from typing import Literal

from pydantic import BaseModel, ValidationError

from agent.state import TicketState
from agent.nodes.classifier import map_request_type
from agent.tools.api_tools import build_action
from agent.utils.config import (
    CONF_WEIGHT_RETRIEVAL,
    CONF_WEIGHT_CLASSIFICATION,
    CONF_WEIGHT_GROUNDING,
    CONF_ESCALATION_THRESHOLD,
)

logger = logging.getLogger(__name__)

VALID_RISK_LEVELS = {"low", "medium", "high", "critical"}


class OutputRow(BaseModel):
    issue:              str
    subject:            str
    company:            str
    response:           str
    product_area:       str
    status:             Literal["replied", "escalated"]
    request_type:       Literal["product_issue", "feature_request", "bug", "invalid"]
    justification:      str
    confidence_score:   float
    source_documents:   str
    risk_level:         Literal["low", "medium", "high", "critical"]
    pii_detected:       Literal["true", "false"]
    language:           str
    actions_taken:      str


def _fallback_state(state: TicketState) -> TicketState:
    return {
        **state,
        "confidence_score": 0.0,
        "status": "escalated",
        "request_type": "invalid",  # internal error → invalid, never out_of_scope
        "risk_level": "low",
        "response": "An internal error occurred. Your ticket has been escalated for manual review.",
        "actions_taken": [],
        "source_documents": [],
        "grounding_score": 0.0,
    }


def validate(state: TicketState) -> TicketState:
    # Step 1 — read scores with safe defaults
    retrieval_score           = state.get("retrieval_score", 0.0) or 0.0
    classification_confidence = state.get("classification_confidence", 0.0) or 0.0
    grounding_score           = state.get("grounding_score", 0.0) or 0.0

    # Step 2 — compute weighted confidence score
    confidence_score = (
        CONF_WEIGHT_RETRIEVAL      * retrieval_score
        + CONF_WEIGHT_CLASSIFICATION * classification_confidence
        + CONF_WEIGHT_GROUNDING      * grounding_score
    )

    # Step 3 — special-case overrides (priority order)
    raw_rt = state.get("request_type") or "invalid"
    if raw_rt == "invalid":
        confidence_score = 1.0
    elif raw_rt == "out_of_scope":
        # WHY: out_of_scope tickets have low retrieval scores by design (no KB content
        # exists for unsupported products). The weighted confidence formula would penalise
        # them unfairly and trigger retroactive escalation — which is exactly wrong.
        # A correctly identified out_of_scope ticket is handled with full confidence.
        confidence_score = 1.0
    elif state.get("is_adversarial"):
        confidence_score = 1.0
    # parse_error no longer forces 0.0 — the weighted score reflects real quality

    # Step 4 — retroactive escalation
    was_retroactively_escalated = False
    if confidence_score < CONF_ESCALATION_THRESHOLD and state.get("status") == "replied":
        status = "escalated"
        was_retroactively_escalated = True
        if not state.get("escalation_reason"):
            state = {**state, "escalation_reason": "low_confidence"}
        # Replace the LLM reply with the escalation template so status and
        # response are consistent; inject the escalate_to_human action.
        language = (state.get("language") or "en").lower()[:2]
        _ESCALATION_TEMPLATES = {
            "en": "Thank you for reaching out. Your request has been escalated to our support team and someone will be in contact with you shortly.",
            "es": "Gracias por contactarnos. Su solicitud ha sido escalada a nuestro equipo de soporte y alguien se comunicará con usted en breve.",
            "fr": "Merci de nous avoir contactés. Votre demande a été transmise à notre équipe d'assistance et quelqu'un vous contactera sous peu.",
            "pt": "Obrigado por entrar em contato. Sua solicitação foi encaminhada para nossa equipe de suporte e alguém entrará em contato em breve.",
            "de": "Vielen Dank für Ihre Kontaktaufnahme. Ihre Anfrage wurde an unser Support-Team weitergeleitet und jemand wird sich in Kürze bei Ihnen melden.",
        }
        escalation_response = _ESCALATION_TEMPLATES.get(language, _ESCALATION_TEMPLATES["en"])
        escalation_reason = state.get("escalation_reason") or "low_confidence"
        subject = state.get("subject") or ""
        prefix = f"Escalated: {escalation_reason} — Subject: '"
        suffix = "'"
        available = max(0, 120 - len(prefix) - len(suffix))
        summary = f"{prefix}{subject[:available]}{suffix}"
        try:
            escalate_action = build_action(
                "escalate_to_human",
                priority="normal",
                department="general",
                summary=summary,
            )
        except Exception:
            escalate_action = {"action": "escalate_to_human", "parameters": {"summary": summary}}
        existing_actions = list(state.get("actions_taken") or [])
        state = {
            **state,
            "response": escalation_response,
            "actions_taken": existing_actions + [escalate_action],
        }
    else:
        status = state.get("status") or "escalated"

    # Step 5 — normalise request_type to output enum
    output_rt = map_request_type(raw_rt)

    # Step 6 — normalise other output fields
    raw_risk = state.get("risk_level") or "low"
    risk_level = raw_risk if raw_risk in VALID_RISK_LEVELS else "low"

    pii_detected = "true" if state.get("pii_detected") else "false"

    source_docs_list = state.get("source_documents") or []
    source_documents_str = "|".join(source_docs_list)

    actions_list = state.get("actions_taken") or []
    try:
        actions_taken_str = json.dumps(actions_list)
    except (TypeError, ValueError):
        actions_taken_str = "[]"

    language = state.get("language") or "en"
    justification = state.get("justification") or ""
    response = state.get("response") or ""

    # Step 7 — validate with OutputRow schema
    try:
        row = OutputRow(
            issue=state.get("raw_issue") or "",
            subject=state.get("subject") or "",
            company=state.get("company") or "",
            response=response,
            product_area=state.get("product_area") or "",
            status=status,
            request_type=output_rt,
            justification=justification,
            confidence_score=confidence_score,
            source_documents=source_documents_str,
            risk_level=risk_level,
            pii_detected=pii_detected,
            language=language,
            actions_taken=actions_taken_str,
        )
    except ValidationError as exc:
        logger.error(
            "validator | ValidationError — writing fallback escalation row: %s", exc
        )
        return _fallback_state(state)

    logger.info(
        "validator | status=%s request_type=%s confidence=%.3f retroactive_escalation=%s",
        row.status, row.request_type, row.confidence_score, was_retroactively_escalated,
    )

    # Step 8 — write normalised scalars back to state
    return {
        **state,
        "confidence_score": row.confidence_score,
        "status": row.status,
        "request_type": row.request_type,
        "risk_level": row.risk_level,
    }
