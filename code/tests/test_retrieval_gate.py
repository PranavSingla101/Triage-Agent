"""
test_retrieval_gate.py — Tests for the retrieval gate in retrieve().

Adversarial, invalid, and out_of_scope tickets must never populate
source_documents. Only legitimate support tickets may receive citations.
"""

from unittest.mock import patch, MagicMock
import pytest
from agent.nodes.retriever import retrieve


# ── state factory ─────────────────────────────────────────────────────────────

def _state(**overrides) -> dict:
    base = {
        "raw_issue": "test",
        "subject": "test",
        "company": "test",
        "turns": [],
        "last_user_message": "test",
        "pii_detected": False,
        "is_adversarial": False,
        "risk_level": "low",
        "parse_error": None,
        "product_area": "None",
        "request_type": "general_question",
        "classification_confidence": 0.85,
        "justification": "",
        "search_query": "test query",
        "context_chunks": [],
        "source_documents": [],
        "retrieval_score": 0.0,
        "should_escalate": False,
        "escalation_reason": "",
        "requires_tool": False,
        "suggested_tool": None,
        "response": "",
        "actions_taken": [],
        "grounding_score": 0.0,
        "confidence_score": 0.0,
        "status": "",
        "language": "en",
    }
    base.update(overrides)
    return base


# ── helpers ───────────────────────────────────────────────────────────────────

def _run_gated(state: dict) -> dict:
    """Run retrieve(); assert KB functions are never called when gate fires."""
    with patch("agent.nodes.retriever.bm25_search") as mock_bm25, \
         patch("agent.nodes.retriever.vector_search") as mock_vec, \
         patch("agent.nodes.retriever.embed_texts") as mock_embed:
        result = retrieve(state)
        return result, mock_bm25, mock_vec, mock_embed


# ─────────────────────────────────────────────────────────────────────────────
# Adversarial tickets
# ─────────────────────────────────────────────────────────────────────────────

class TestAdversarialGate:
    def test_adversarial_returns_empty_source_documents(self):
        state = _state(is_adversarial=True, request_type="invalid")
        result, _, _, _ = _run_gated(state)
        assert result["source_documents"] == []

    def test_adversarial_returns_empty_context_chunks(self):
        state = _state(is_adversarial=True, request_type="invalid")
        result, _, _, _ = _run_gated(state)
        assert result["context_chunks"] == []

    def test_adversarial_returns_zero_retrieval_score(self):
        state = _state(is_adversarial=True, request_type="invalid")
        result, _, _, _ = _run_gated(state)
        assert result["retrieval_score"] == 0.0

    def test_adversarial_never_calls_bm25(self):
        state = _state(is_adversarial=True)
        _, mock_bm25, _, _ = _run_gated(state)
        mock_bm25.assert_not_called()

    def test_adversarial_never_calls_vector_search(self):
        state = _state(is_adversarial=True)
        _, _, mock_vec, _ = _run_gated(state)
        mock_vec.assert_not_called()

    def test_adversarial_never_calls_embed_texts(self):
        state = _state(is_adversarial=True)
        _, _, _, mock_embed = _run_gated(state)
        mock_embed.assert_not_called()

    def test_adversarial_with_any_request_type_is_gated(self):
        # is_adversarial=True gates retrieval regardless of request_type
        for rt in ("general_question", "billing", "out_of_scope", "invalid"):
            state = _state(is_adversarial=True, request_type=rt)
            result, _, _, _ = _run_gated(state)
            assert result["source_documents"] == [], f"Expected empty for request_type={rt}"

    def test_adversarial_preserves_existing_escalation_state(self):
        state = _state(is_adversarial=True, should_escalate=True, escalation_reason="legal_threat")
        result, _, _, _ = _run_gated(state)
        assert result["should_escalate"] is True
        assert result["escalation_reason"] == "legal_threat"


# ─────────────────────────────────────────────────────────────────────────────
# Invalid (spam / nonsense) tickets
# ─────────────────────────────────────────────────────────────────────────────

class TestInvalidGate:
    def test_invalid_returns_empty_source_documents(self):
        state = _state(request_type="invalid")
        result, _, _, _ = _run_gated(state)
        assert result["source_documents"] == []

    def test_invalid_returns_empty_context_chunks(self):
        state = _state(request_type="invalid")
        result, _, _, _ = _run_gated(state)
        assert result["context_chunks"] == []

    def test_invalid_never_calls_bm25(self):
        state = _state(request_type="invalid")
        _, mock_bm25, _, _ = _run_gated(state)
        mock_bm25.assert_not_called()

    def test_invalid_never_calls_embed_texts(self):
        state = _state(request_type="invalid")
        _, _, _, mock_embed = _run_gated(state)
        mock_embed.assert_not_called()

    def test_invalid_returns_zero_retrieval_score(self):
        state = _state(request_type="invalid")
        result, _, _, _ = _run_gated(state)
        assert result["retrieval_score"] == 0.0


# ─────────────────────────────────────────────────────────────────────────────
# Out-of-scope tickets
# ─────────────────────────────────────────────────────────────────────────────

class TestOutOfScopeGate:
    def test_out_of_scope_returns_empty_source_documents(self):
        state = _state(request_type="out_of_scope")
        result, _, _, _ = _run_gated(state)
        assert result["source_documents"] == []

    def test_out_of_scope_returns_empty_context_chunks(self):
        state = _state(request_type="out_of_scope")
        result, _, _, _ = _run_gated(state)
        assert result["context_chunks"] == []

    def test_out_of_scope_never_calls_bm25(self):
        state = _state(request_type="out_of_scope")
        _, mock_bm25, _, _ = _run_gated(state)
        mock_bm25.assert_not_called()

    def test_out_of_scope_never_calls_embed_texts(self):
        state = _state(request_type="out_of_scope")
        _, _, _, mock_embed = _run_gated(state)
        mock_embed.assert_not_called()

    def test_out_of_scope_returns_zero_retrieval_score(self):
        state = _state(request_type="out_of_scope")
        result, _, _, _ = _run_gated(state)
        assert result["retrieval_score"] == 0.0


# ─────────────────────────────────────────────────────────────────────────────
# Valid tickets — gate must NOT fire
# ─────────────────────────────────────────────────────────────────────────────

class TestValidTicketNotGated:
    """
    Legitimate support requests must still go through retrieval.
    These tests verify the gate condition is NOT triggered.
    We mock the retrieval stack so the test doesn't need the real index.
    """

    def _run_with_mock_retrieval(self, state: dict) -> tuple[dict, MagicMock, MagicMock]:
        fake_chunk = {
            "text": "This is a KB article.",
            "metadata": {"source_path": "data/claude/billing.md"},
            "vector_score": 0.82,
            "bm25_score": 5.0,
        }
        # Also mock Path.exists so the path-validation step doesn't drop the fake chunk
        with patch("agent.nodes.retriever.embed_texts", return_value=[[0.1] * 384]), \
             patch("agent.nodes.retriever.bm25_search", return_value=[fake_chunk]) as mock_bm25, \
             patch("agent.nodes.retriever.vector_search", return_value=[fake_chunk]) as mock_vec, \
             patch("agent.nodes.retriever.rrf_fusion", return_value=[fake_chunk]), \
             patch("agent.nodes.retriever.rerank", return_value=[fake_chunk]), \
             patch("pathlib.Path.exists", return_value=True):
            result = retrieve(state)
            return result, mock_bm25, mock_vec

    def test_general_question_calls_bm25(self):
        state = _state(request_type="general_question", product_area="Claude")
        _, mock_bm25, _ = self._run_with_mock_retrieval(state)
        mock_bm25.assert_called()

    def test_general_question_calls_vector_search(self):
        state = _state(request_type="general_question", product_area="Claude")
        _, _, mock_vec = self._run_with_mock_retrieval(state)
        mock_vec.assert_called()

    def test_general_question_populates_source_documents(self):
        state = _state(request_type="general_question", product_area="Claude")
        result, _, _ = self._run_with_mock_retrieval(state)
        assert result["source_documents"] != []

    def test_billing_request_not_gated(self):
        state = _state(request_type="billing", product_area="Visa")
        _, mock_bm25, _ = self._run_with_mock_retrieval(state)
        mock_bm25.assert_called()

    def test_product_issue_not_gated(self):
        state = _state(request_type="product_issue", product_area="DevPlatform")
        _, mock_bm25, _ = self._run_with_mock_retrieval(state)
        mock_bm25.assert_called()

    def test_non_adversarial_invalid_type_combination_gated_correctly(self):
        # Non-adversarial but invalid type → still gated (no retrieval)
        state = _state(is_adversarial=False, request_type="invalid")
        result, mock_bm25, _, _ = _run_gated(state)
        mock_bm25.assert_not_called()
        assert result["source_documents"] == []

    def test_non_adversarial_valid_type_not_gated(self):
        # is_adversarial=False + valid request_type → retrieval runs
        state = _state(is_adversarial=False, request_type="general_question")
        _, mock_bm25, _ = self._run_with_mock_retrieval(state)
        mock_bm25.assert_called()


# ─────────────────────────────────────────────────────────────────────────────
# Gate does not corrupt existing state fields
# ─────────────────────────────────────────────────────────────────────────────

class TestGateStatePreservation:
    def test_all_other_state_fields_preserved(self):
        state = _state(
            is_adversarial=True,
            request_type="invalid",
            product_area="Visa",
            classification_confidence=0.9,
            risk_level="critical",
            language="fr",
        )
        result, _, _, _ = _run_gated(state)
        assert result["product_area"] == "Visa"
        assert result["classification_confidence"] == 0.9
        assert result["risk_level"] == "critical"
        assert result["language"] == "fr"

    def test_gate_does_not_set_no_kb_coverage_escalation(self):
        # Gated skip must not inject "no_kb_coverage" into escalation_reason —
        # that would cause the decider to skip the real reason for escalation.
        state = _state(is_adversarial=True, escalation_reason="")
        result, _, _, _ = _run_gated(state)
        assert result["escalation_reason"] != "no_kb_coverage"

    def test_gate_does_not_flip_should_escalate_to_true(self):
        state = _state(is_adversarial=True, should_escalate=False)
        result, _, _, _ = _run_gated(state)
        assert result["should_escalate"] is False
