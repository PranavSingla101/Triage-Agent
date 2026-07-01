from typing import TypedDict, Optional


class TicketState(TypedDict):
    # ── Input ────────────────────────────────────────────────────────────
    raw_issue: str
    subject: str
    company: str

    # ── Parsed ───────────────────────────────────────────────────────────
    turns: list[dict]            # [{"role": "user"|"assistant", "content": "..."}]
    last_user_message: str

    # ── Safety ───────────────────────────────────────────────────────────
    pii_detected: bool
    is_adversarial: bool
    risk_level: str              # "low" | "medium" | "high" | "critical"
    parse_error: Optional[bool]  # None-safe: defaults to False in main.py initial state

    # ── Classification ───────────────────────────────────────────────────
    product_area: str            # "Claude" | "DevPlatform" | "Visa" | "None"
    request_type: str            # internal type (broader than output enum)
    classification_confidence: float
    justification: str

    # ── Query rewriting ──────────────────────────────────────────────────
    search_query: str

    # ── Retrieval ────────────────────────────────────────────────────────
    context_chunks: list[str]
    chunk_embeddings: list[list[float]]  # stored embeddings parallel to context_chunks
    source_documents: list[str]          # relative paths, deduplicated
    retrieval_score: float               # best cosine similarity across top-5

    # ── Decision ─────────────────────────────────────────────────────────
    should_escalate: bool
    escalation_reason: str       # "no_kb_coverage" | "legal_threat" | etc.
    requires_tool: bool
    suggested_tool: Optional[str]

    # ── Generation ───────────────────────────────────────────────────────
    response: str
    actions_taken: list[dict]    # conforms to internal_tools.json schema
    grounding_score: float       # 0.0–1.0 (supported_claims / total_claims)
    claim_audit: list[dict]      # [{claim_text, cited_sources, valid_sources, best_sim_any, best_sim_cited, best_chunk, citation_correct, supported}]

    # ── Final output ─────────────────────────────────────────────────────
    confidence_score: float
    status: str                  # "replied" | "escalated"
    language: str                # ISO 639-1 code
