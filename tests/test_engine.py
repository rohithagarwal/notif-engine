"""
Test suite for the Notification Prioritization Engine.
Run with: pytest tests/ -v
"""
import pytest
import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch, MagicMock

from app.models.schemas import (
    NotificationEvent, Disposition, Channel, PriorityHint
)


# ─── Fixtures ─────────────────────────────────────────────────────────────────

def make_event(**kwargs) -> NotificationEvent:
    defaults = dict(
        user_id="user_123",
        event_type="message",
        message="You have a new message from Alice",
        title="New Message",
        source="chat_service",
        priority_hint=PriorityHint.normal,
        channel=Channel.push,
    )
    defaults.update(kwargs)
    return NotificationEvent(**defaults)


# ─── Dedup tests ───────────────────────────────────────────────────────────────

class TestDedup:
    def test_fingerprint_stability(self):
        from app.services.dedup import compute_fingerprint
        e1 = make_event(message="Hello world")
        e2 = make_event(message="Hello world")
        assert compute_fingerprint(e1) == compute_fingerprint(e2)

    def test_fingerprint_differs_on_message(self):
        from app.services.dedup import compute_fingerprint
        e1 = make_event(message="Hello world")
        e2 = make_event(message="Hello world!")
        assert compute_fingerprint(e1) != compute_fingerprint(e2)

    def test_fingerprint_differs_on_user(self):
        from app.services.dedup import compute_fingerprint
        e1 = make_event(user_id="user_1", message="msg")
        e2 = make_event(user_id="user_2", message="msg")
        assert compute_fingerprint(e1) != compute_fingerprint(e2)

    def test_fingerprint_normalises_case(self):
        from app.services.dedup import compute_fingerprint
        e1 = make_event(message="Hello World")
        e2 = make_event(message="hello world")
        assert compute_fingerprint(e1) == compute_fingerprint(e2)

    def test_cosine_identical(self):
        from app.services.dedup import compute_similarity
        vec = [0.1, 0.2, 0.3, 0.4]
        assert compute_similarity(vec, vec) == pytest.approx(1.0, abs=1e-5)

    def test_cosine_orthogonal(self):
        from app.services.dedup import compute_similarity
        assert compute_similarity([1, 0, 0], [0, 1, 0]) == pytest.approx(0.0, abs=1e-5)

    def test_cosine_empty_vectors(self):
        from app.services.dedup import compute_similarity
        assert compute_similarity([], []) == 0.0

    def test_embed_text_returns_list(self):
        from app.services.dedup import embed_text
        vec = embed_text("Hello world notification")
        assert isinstance(vec, list)
        assert len(vec) > 0


# ─── Rules engine tests ────────────────────────────────────────────────────────

class TestRulesEngine:
    def setup_method(self):
        from app.services.rules_engine import RulesEngine
        self.engine = RulesEngine()
        self.engine._rules = [
            {
                "rule_id": "suppress_promo",
                "condition": {"event_type": "promotion", "channel": "sms"},
                "action": "never",
                "rationale": "No promo SMS",
                "active": True,
            },
            {
                "rule_id": "always_now_security",
                "condition": {"event_type": "security_alert"},
                "action": "now",
                "rationale": "Always deliver security alerts",
                "active": True,
            },
            {
                "rule_id": "inactive_rule",
                "condition": {"event_type": "message"},
                "action": "never",
                "rationale": "Should be ignored",
                "active": False,
            },
        ]

    def test_promo_sms_suppressed(self):
        event = make_event(event_type="promotion", channel=Channel.sms)
        result = self.engine.evaluate(event)
        assert result is not None
        assert result[0] == Disposition.never

    def test_security_alert_now(self):
        event = make_event(event_type="security_alert")
        result = self.engine.evaluate(event)
        assert result is not None
        assert result[0] == Disposition.now

    def test_no_match_returns_none(self):
        event = make_event(event_type="reminder")
        result = self.engine.evaluate(event)
        assert result is None

    def test_inactive_rule_skipped(self):
        event = make_event(event_type="message")
        result = self.engine.evaluate(event)
        assert result is None

    def test_partial_condition_matches(self):
        # Only channel specified in condition — should match any event_type on sms
        self.engine._rules = [{
            "rule_id": "sms_only",
            "condition": {"channel": "sms"},
            "action": "later",
            "rationale": "Defer all SMS",
            "active": True,
        }]
        event = make_event(channel=Channel.sms, event_type="anything")
        result = self.engine.evaluate(event)
        assert result is not None
        assert result[0] == Disposition.later

    def test_upsert_adds_rule(self):
        from app.models.schemas import RuleUpsert, RuleCondition
        req = RuleUpsert(
            condition=RuleCondition(event_type="test_event"),
            action=Disposition.never,
            rationale="Test rule",
        )
        with patch.object(self.engine, '_save_yaml'):
            response = self.engine.upsert_rule(req)
        assert response.action == Disposition.never
        assert any(r.get("rule_id") == response.rule_id for r in self.engine._rules)


# ─── Decision engine tests ─────────────────────────────────────────────────────

class TestDecisionEngine:

    @pytest.mark.asyncio
    async def test_expired_event_is_never(self):
        from app.services.decision_engine import DecisionEngine
        engine = DecisionEngine()
        event = make_event(expires_at=datetime.utcnow() - timedelta(hours=1))

        with patch('app.services.decision_engine.audit_log') as mock_audit:
            mock_audit.write = AsyncMock()
            result = await engine.decide(event)

        assert result.disposition == Disposition.never
        assert result.stage_triggered == "expired_check"

    @pytest.mark.asyncio
    async def test_critical_event_is_always_now(self):
        from app.services.decision_engine import DecisionEngine
        engine = DecisionEngine()
        event = make_event(priority_hint=PriorityHint.critical)

        with patch('app.services.decision_engine.audit_log') as mock_audit:
            mock_audit.write = AsyncMock()
            with patch('app.services.decision_engine.dedup_service') as mock_dedup:
                mock_dedup.check_exact = AsyncMock(return_value=None)
                with patch('app.services.decision_engine.state_store') as mock_state:
                    mock_state.get_user_prefs = AsyncMock(return_value={})
                    result = await engine.decide(event)

        assert result.disposition == Disposition.now
        assert result.stage_triggered == "critical_override"

    @pytest.mark.asyncio
    async def test_global_suppress_is_never(self):
        from app.services.decision_engine import DecisionEngine
        engine = DecisionEngine()
        event = make_event()

        with patch('app.services.decision_engine.audit_log') as mock_audit:
            mock_audit.write = AsyncMock()
            with patch('app.services.decision_engine.state_store') as mock_state:
                mock_state.get_user_prefs = AsyncMock(return_value={"global_suppress": True})
                result = await engine.decide(event)

        assert result.disposition == Disposition.never
        assert result.stage_triggered == "kill_switch"

    @pytest.mark.asyncio
    async def test_exact_duplicate_is_never(self):
        from app.services.decision_engine import DecisionEngine
        engine = DecisionEngine()
        event = make_event()

        with patch('app.services.decision_engine.audit_log') as mock_audit:
            mock_audit.write = AsyncMock()
            with patch('app.services.decision_engine.state_store') as mock_state:
                mock_state.get_user_prefs = AsyncMock(return_value={})
                with patch('app.services.decision_engine.dedup_service') as mock_dedup:
                    mock_dedup.check_exact = AsyncMock(return_value="Exact duplicate")
                    result = await engine.decide(event)

        assert result.disposition == Disposition.never
        assert result.stage_triggered == "exact_dedup"

    @pytest.mark.asyncio
    async def test_hard_cap_suppresses(self):
        from app.services.decision_engine import DecisionEngine
        from app.core.config import settings
        engine = DecisionEngine()
        event = make_event()

        with patch('app.services.decision_engine.audit_log') as mock_audit:
            mock_audit.write = AsyncMock()
            with patch('app.services.decision_engine.state_store') as mock_state:
                mock_state.get_user_prefs = AsyncMock(return_value={})
                mock_state.get_counter = AsyncMock(return_value=settings.FATIGUE_HARD_CAP_PER_HOUR)
                with patch('app.services.decision_engine.dedup_service') as mock_dedup:
                    mock_dedup.check_exact = AsyncMock(return_value=None)
                    mock_dedup.check_near_dup = AsyncMock(return_value=None)
                    with patch('app.services.decision_engine.rules_engine') as mock_rules:
                        mock_rules.evaluate = MagicMock(return_value=None)
                        result = await engine.decide(event)

        assert result.disposition == Disposition.never
        assert result.stage_triggered == "fatigue_hard_cap"

    @pytest.mark.asyncio
    async def test_fallback_used_when_ai_unavailable(self):
        from app.services.ai_scorer import AIScorer
        scorer = AIScorer()
        event = make_event(priority_hint=PriorityHint.high)

        # Force heuristic path
        result = scorer._heuristic(event, reason="AI unavailable")
        assert result.fallback_used is True
        assert result.disposition == Disposition.now  # HIGH → now in heuristic

    @pytest.mark.asyncio
    async def test_stages_are_recorded(self):
        from app.services.decision_engine import DecisionEngine
        engine = DecisionEngine()
        event = make_event(expires_at=datetime.utcnow() - timedelta(seconds=1))

        with patch('app.services.decision_engine.audit_log') as mock_audit:
            mock_audit.write = AsyncMock()
            result = await engine.decide(event)

        assert len(result.stages) >= 1
        assert result.stages[0].stage == "expired_check"
        assert result.stages[0].triggered is True


# ─── AI scorer tests ───────────────────────────────────────────────────────────

class TestAIScorer:

    def test_heuristic_critical(self):
        from app.services.ai_scorer import AIScorer
        scorer = AIScorer()
        event = make_event(priority_hint=PriorityHint.critical)
        result = scorer._heuristic(event, "test")
        assert result.disposition == Disposition.now
        assert result.score == 1.0

    def test_heuristic_low(self):
        from app.services.ai_scorer import AIScorer
        scorer = AIScorer()
        event = make_event(priority_hint=PriorityHint.low)
        result = scorer._heuristic(event, "test")
        assert result.disposition == Disposition.later
        assert result.defer_until is not None

    def test_heuristic_normal_defers(self):
        from app.services.ai_scorer import AIScorer
        scorer = AIScorer()
        event = make_event(priority_hint=PriorityHint.normal)
        result = scorer._heuristic(event, "test")
        assert result.disposition == Disposition.later
