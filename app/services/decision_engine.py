"""
Decision Engine — 9-stage waterfall classifier.

Stage 1  Expired check
Stage 2  Kill-switch / global suppress
Stage 3  Hard priority override (CRITICAL → Now immediately)
Stage 4  Exact dedup
Stage 5  Near-dup detection
Stage 6  Fatigue hard cap
Stage 7  Fatigue soft cap (defer, not suppress)
Stage 8  Channel blackout (user DND hours)
Stage 9  Rules engine match
Stage 10 AI scorer (with heuristic fallback)
"""
from __future__ import annotations
import logging
import uuid
from datetime import datetime, timedelta
from typing import Optional

from app.core.config import settings
from app.models.schemas import (
    Disposition, NotificationEvent, DecisionResult, StageResult, PriorityHint
)
from app.services.dedup import dedup_service
from app.services.state_store import state_store
from app.services.rules_engine import rules_engine
from app.services.ai_scorer import ai_scorer
from app.services.audit_log import audit_log

logger = logging.getLogger(__name__)


class DecisionEngine:

    async def decide(self, event: NotificationEvent) -> DecisionResult:
        event_id = str(uuid.uuid4())
        stages: list[StageResult] = []

        def emit(stage: str, triggered: bool, disposition: Optional[Disposition], reason: str):
            stages.append(StageResult(
                stage=stage, triggered=triggered, disposition=disposition, reason=reason
            ))

        # ── Stage 1: Expired ──────────────────────────────────────────────────
        if event.expires_at and datetime.utcnow() > event.expires_at:
            emit("expired_check", True, Disposition.never, "Event has passed its expires_at timestamp")
            return await self._finalize(event_id, event, Disposition.never, "expired_check",
                                        "Event expired before processing", stages=stages)
        emit("expired_check", False, None, "Not expired")

        # ── Stage 2: Global kill-switch / opt-out ─────────────────────────────
        prefs = await state_store.get_user_prefs(event.user_id)
        if prefs.get("global_suppress"):
            emit("kill_switch", True, Disposition.never, "User has global_suppress enabled")
            return await self._finalize(event_id, event, Disposition.never, "kill_switch",
                                        "User opted out of all notifications", stages=stages)
        opted_out_channels = prefs.get("opted_out_channels", [])
        if event.channel.value in opted_out_channels:
            emit("kill_switch", True, Disposition.never,
                 f"User opted out of channel '{event.channel.value}'")
            return await self._finalize(event_id, event, Disposition.never, "kill_switch",
                                        f"User opted out of {event.channel.value}", stages=stages)
        emit("kill_switch", False, None, "No kill-switch active")

        # ── Stage 3: Hard CRITICAL override ──────────────────────────────────
        if event.priority_hint == PriorityHint.critical:
            emit("critical_override", True, Disposition.now,
                 "CRITICAL priority_hint forces immediate delivery")
            return await self._finalize(event_id, event, Disposition.now, "critical_override",
                                        "Critical priority override — sent immediately", stages=stages)
        emit("critical_override", False, None, "Not critical priority")

        # ── Stage 4: Exact dedup ──────────────────────────────────────────────
        dup_reason = await dedup_service.check_exact(event, event_id)
        if dup_reason:
            emit("exact_dedup", True, Disposition.never, dup_reason)
            return await self._finalize(event_id, event, Disposition.never, "exact_dedup",
                                        dup_reason, stages=stages)
        emit("exact_dedup", False, None, "No exact duplicate found")

        # ── Stage 5: Near-dup ────────────────────────────────────────────────
        near_dup_reason = await dedup_service.check_near_dup(event)
        if near_dup_reason:
            emit("near_dup", True, Disposition.never, near_dup_reason)
            return await self._finalize(event_id, event, Disposition.never, "near_dup",
                                        near_dup_reason, stages=stages)
        emit("near_dup", False, None, "No near-duplicate found")

        # ── Stage 6: Fatigue hard cap ─────────────────────────────────────────
        count_1h = await state_store.get_counter(event.user_id, 3600)
        if count_1h >= settings.FATIGUE_HARD_CAP_PER_HOUR:
            emit("fatigue_hard_cap", True, Disposition.never,
                 f"Hard cap: {count_1h}/{settings.FATIGUE_HARD_CAP_PER_HOUR} notifications/hour")
            return await self._finalize(event_id, event, Disposition.never, "fatigue_hard_cap",
                                        f"User hit hard notification cap ({count_1h}/h)", stages=stages)
        emit("fatigue_hard_cap", False, None, f"Within hard cap ({count_1h}/h)")

        # ── Stage 7: Fatigue soft cap → defer ────────────────────────────────
        count_15m = await state_store.get_counter(event.user_id, 900)
        soft_hit = (
            count_15m >= settings.FATIGUE_SOFT_CAP_PER_15MIN
            or count_1h >= settings.FATIGUE_SOFT_CAP_PER_HOUR
        )
        if soft_hit and event.priority_hint not in (PriorityHint.high, PriorityHint.critical):
            defer_until = datetime.utcnow() + timedelta(minutes=settings.DEFAULT_DEFER_MINUTES)
            emit("fatigue_soft_cap", True, Disposition.later,
                 f"Soft cap reached ({count_15m}/15min or {count_1h}/h) — deferring low-priority event")
            return await self._finalize(event_id, event, Disposition.later, "fatigue_soft_cap",
                                        "Deferred: soft fatigue cap reached",
                                        defer_until=defer_until, stages=stages)
        emit("fatigue_soft_cap", False, None, f"Soft cap not triggered ({count_15m}/15min, {count_1h}/h)")

        # ── Stage 8: Channel blackout / DND hours ────────────────────────────
        dnd = prefs.get("dnd_hours")   # e.g. {"start": 22, "end": 8}
        if dnd and event.priority_hint not in (PriorityHint.high, PriorityHint.critical):
            hour = datetime.utcnow().hour
            start, end = dnd.get("start", 22), dnd.get("end", 8)
            in_dnd = (hour >= start) or (hour < end) if start > end else (start <= hour < end)
            if in_dnd:
                # Defer to end of DND window
                defer_until = datetime.utcnow().replace(hour=end, minute=0, second=0)
                if defer_until <= datetime.utcnow():
                    defer_until += timedelta(days=1)
                emit("channel_blackout", True, Disposition.later,
                     f"DND hours active (start={start}, end={end}, current UTC hour={hour})")
                return await self._finalize(event_id, event, Disposition.later, "channel_blackout",
                                            "Deferred: user DND hours active",
                                            defer_until=defer_until, stages=stages)
        emit("channel_blackout", False, None, "No DND blackout active")

        # ── Stage 9: Rules engine ─────────────────────────────────────────────
        rule_result = rules_engine.evaluate(event)
        if rule_result:
            rule_disp, rule_reason = rule_result
            defer_until = (
                datetime.utcnow() + timedelta(minutes=settings.DEFAULT_DEFER_MINUTES)
                if rule_disp == Disposition.later else None
            )
            emit("rules_engine", True, rule_disp, rule_reason)
            return await self._finalize(event_id, event, rule_disp, "rules_engine",
                                        rule_reason, defer_until=defer_until, stages=stages)
        emit("rules_engine", False, None, "No matching rule found")

        # ── Stage 10: AI scorer (with fallback) ───────────────────────────────
        ai_result = await ai_scorer.score(event, recent_count=count_1h)
        emit("ai_scorer", True, ai_result.disposition,
             f"AI score={ai_result.score:.2f} | {ai_result.reason}")

        # Increment counters only when actually delivering
        if ai_result.disposition == Disposition.now:
            await state_store.increment_counter(event.user_id, 3600)
            await state_store.increment_counter(event.user_id, 900)

        return await self._finalize(
            event_id, event, ai_result.disposition, "ai_scorer",
            ai_result.reason,
            ai_score=ai_result.score,
            ai_reason=ai_result.reason,
            defer_until=ai_result.defer_until,
            fallback_used=ai_result.fallback_used,
            stages=stages,
        )

    async def _finalize(
        self,
        event_id: str,
        event: NotificationEvent,
        disposition: Disposition,
        stage_triggered: str,
        reason: str,
        *,
        ai_score: Optional[float] = None,
        ai_reason: Optional[str] = None,
        defer_until: Optional[datetime] = None,
        fallback_used: bool = False,
        stages: list[StageResult],
    ) -> DecisionResult:
        result = DecisionResult(
            event_id=event_id,
            user_id=event.user_id,
            disposition=disposition,
            reason=reason,
            stage_triggered=stage_triggered,
            ai_score=ai_score,
            ai_reason=ai_reason,
            defer_until=defer_until,
            fallback_used=fallback_used,
            stages=stages,
        )
        await audit_log.write(event, result)
        return result


decision_engine = DecisionEngine()
