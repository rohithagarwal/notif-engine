"""
Audit log — every decision (Now / Later / Never) is written here.
No event is ever silently lost; even suppressed events appear in the log.
"""
from __future__ import annotations
import logging
import uuid
from datetime import datetime

from sqlalchemy import select, func, and_
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.db import AsyncSessionLocal, DecisionRecord, EventRecord, init_db
from app.models.schemas import DecisionResult, NotificationEvent

logger = logging.getLogger(__name__)

_db_ready = False


class AuditLog:
    async def _ensure_db(self):
        global _db_ready
        if not _db_ready:
            await init_db()
            _db_ready = True

    async def write(self, event: NotificationEvent, result: DecisionResult):
        try:
            await self._ensure_db()
            async with AsyncSessionLocal() as session:
                async with session.begin():
                    # Upsert event record
                    evt = EventRecord(
                        event_id=result.event_id,
                        user_id=event.user_id,
                        event_type=event.event_type,
                        message=event.message,
                        title=event.title,
                        source=event.source,
                        priority_hint=event.priority_hint.value if event.priority_hint else None,
                        channel=event.channel.value,
                        metadata_json=event.metadata,
                        dedupe_key=event.dedupe_key,
                        expires_at=event.expires_at,
                        received_at=datetime.utcnow(),
                    )
                    session.add(evt)

                    # Decision record
                    dec = DecisionRecord(
                        decision_id=str(uuid.uuid4()),
                        event_id=result.event_id,
                        user_id=event.user_id,
                        disposition=result.disposition.value,
                        stage_triggered=result.stage_triggered,
                        ai_score=result.ai_score,
                        ai_reason=result.ai_reason,
                        defer_until=result.defer_until,
                        decided_at=result.decided_at,
                        fallback_used=result.fallback_used,
                        stages_json=[s.model_dump() for s in result.stages],
                    )
                    session.add(dec)
        except Exception as e:
            logger.error("Audit log write failed: %s", e)
            # NEVER raise — audit failure must not block the decision response

    async def get_decision(self, event_id: str) -> DecisionRecord | None:
        await self._ensure_db()
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(DecisionRecord).where(DecisionRecord.event_id == event_id)
            )
            return result.scalar_one_or_none()

    async def get_event(self, event_id: str) -> EventRecord | None:
        await self._ensure_db()
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(EventRecord).where(EventRecord.event_id == event_id)
            )
            return result.scalar_one_or_none()

    async def get_user_history(
        self, user_id: str, limit: int = 50, offset: int = 0
    ) -> tuple[list[dict], int]:
        await self._ensure_db()
        async with AsyncSessionLocal() as session:
            # Total count
            count_result = await session.execute(
                select(func.count()).where(DecisionRecord.user_id == user_id)
            )
            total = count_result.scalar() or 0

            # Paginated results with event join
            rows = await session.execute(
                select(DecisionRecord, EventRecord)
                .join(EventRecord, DecisionRecord.event_id == EventRecord.event_id)
                .where(DecisionRecord.user_id == user_id)
                .order_by(DecisionRecord.decided_at.desc())
                .limit(limit)
                .offset(offset)
            )

            items = []
            for dec, evt in rows:
                items.append({
                    "event_id": dec.event_id,
                    "event_type": evt.event_type,
                    "disposition": dec.disposition,
                    "reason": dec.ai_reason or dec.stage_triggered,
                    "stage_triggered": dec.stage_triggered,
                    "decided_at": dec.decided_at,
                    "channel": evt.channel,
                })

            return items, total

    async def count_suppressed_24h(self, user_id: str) -> int:
        await self._ensure_db()
        async with AsyncSessionLocal() as session:
            from datetime import timedelta
            cutoff = datetime.utcnow() - timedelta(hours=24)
            result = await session.execute(
                select(func.count()).where(
                    and_(
                        DecisionRecord.user_id == user_id,
                        DecisionRecord.disposition == "never",
                        DecisionRecord.decided_at >= cutoff,
                    )
                )
            )
            return result.scalar() or 0


audit_log = AuditLog()
