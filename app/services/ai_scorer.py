"""
AI Scorer — calls an OpenAI-compatible endpoint to score a notification.
Falls back to heuristic scoring when:
  - AI_SCORER_URL is not configured
  - Response takes longer than AI_SCORER_TIMEOUT_MS
  - Any network/parse error occurs
"""
from __future__ import annotations
import asyncio
import json
import logging
from datetime import datetime, timedelta
from typing import Optional

from app.core.config import settings
from app.models.schemas import Disposition, NotificationEvent, PriorityHint

logger = logging.getLogger(__name__)


class AIScorerResult:
    def __init__(
        self,
        disposition: Disposition,
        score: float,
        reason: str,
        defer_until: Optional[datetime] = None,
        fallback_used: bool = False,
    ):
        self.disposition = disposition
        self.score = score
        self.reason = reason
        self.defer_until = defer_until
        self.fallback_used = fallback_used


SYSTEM_PROMPT = """You are a notification prioritization assistant.
Given a notification event and user context, decide the best disposition.

Respond ONLY with valid JSON, no markdown:
{
  "disposition": "now" | "later" | "never",
  "score": 0.0-1.0,
  "reason": "brief explanation",
  "defer_minutes": null | integer
}

Guidelines:
- "now": urgent, time-sensitive, or high-value to the user
- "later": useful but not urgent; can be batched/deferred
- "never": promotional spam, already outdated, low value
- score reflects urgency (1.0 = most urgent)
"""


class AIScorer:
    def __init__(self):
        self._available: Optional[bool] = None

    async def score(
        self, event: NotificationEvent, recent_count: int
    ) -> AIScorerResult:
        if not settings.AI_SCORER_URL:
            return self._heuristic(event, reason="AI scorer not configured")

        try:
            result = await asyncio.wait_for(
                self._call_api(event, recent_count),
                timeout=settings.AI_SCORER_TIMEOUT_MS / 1000,
            )
            self._available = True
            return result
        except asyncio.TimeoutError:
            logger.warning("AI scorer timed out (>%dms)", settings.AI_SCORER_TIMEOUT_MS)
            self._available = False
            return self._heuristic(event, reason="AI scorer timeout — using heuristic fallback")
        except Exception as e:
            logger.error("AI scorer error: %s", e)
            self._available = False
            return self._heuristic(event, reason=f"AI scorer error ({type(e).__name__}) — using heuristic fallback")

    async def _call_api(
        self, event: NotificationEvent, recent_count: int
    ) -> AIScorerResult:
        import httpx

        user_msg = json.dumps({
            "event_type": event.event_type,
            "message": event.message,
            "title": event.title,
            "source": event.source,
            "priority_hint": event.priority_hint.value if event.priority_hint else "normal",
            "channel": event.channel.value,
            "notifications_last_hour": recent_count,
            "expires_at": event.expires_at.isoformat() if event.expires_at else None,
        })

        headers = {"Content-Type": "application/json"}
        if settings.AI_SCORER_API_KEY:
            headers["Authorization"] = f"Bearer {settings.AI_SCORER_API_KEY}"

        payload = {
            "model": "gpt-4o-mini",
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            "temperature": 0,
            "max_tokens": 150,
        }

        async with httpx.AsyncClient() as client:
            resp = await client.post(
                f"{settings.AI_SCORER_URL}/chat/completions",
                json=payload,
                headers=headers,
            )
            resp.raise_for_status()
            raw = resp.json()["choices"][0]["message"]["content"]
            data = json.loads(raw)

        score = float(data.get("score", 0.5))
        disposition = Disposition(data.get("disposition", "later"))
        reason = data.get("reason", "AI decision")
        defer_minutes = data.get("defer_minutes")
        defer_until = (
            datetime.utcnow() + timedelta(minutes=defer_minutes)
            if defer_minutes and disposition == Disposition.later
            else None
        )

        # Low confidence guard
        if score < 0.6 and disposition != Disposition.now:
            logger.debug("Low AI confidence (%.2f) — keeping AI suggestion but flagging", score)

        return AIScorerResult(
            disposition=disposition,
            score=score,
            reason=reason,
            defer_until=defer_until,
            fallback_used=False,
        )

    def _heuristic(self, event: NotificationEvent, reason: str) -> AIScorerResult:
        """Pure rule-based scoring used when AI is unavailable."""
        hint = event.priority_hint or PriorityHint.normal

        if hint == PriorityHint.critical:
            return AIScorerResult(Disposition.now, 1.0, reason, fallback_used=True)
        if hint == PriorityHint.high:
            return AIScorerResult(Disposition.now, 0.8, reason, fallback_used=True)
        if hint == PriorityHint.low:
            defer = datetime.utcnow() + timedelta(minutes=settings.DEFAULT_DEFER_MINUTES)
            return AIScorerResult(Disposition.later, 0.3, reason, defer_until=defer, fallback_used=True)

        # normal priority → defer by default
        defer = datetime.utcnow() + timedelta(minutes=settings.DEFAULT_DEFER_MINUTES)
        return AIScorerResult(Disposition.later, 0.5, reason, defer_until=defer, fallback_used=True)

    @property
    def is_available(self) -> bool:
        if settings.AI_SCORER_URL is None:
            return False
        return self._available is not False


ai_scorer = AIScorer()
