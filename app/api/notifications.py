from datetime import datetime
from fastapi import APIRouter, HTTPException, Query

from app.models.schemas import (
    IngestResponse, NotificationEvent, DecisionDetail,
    HistoryResponse, HistoryItem, StageResult, Disposition
)
from app.services.decision_engine import decision_engine
from app.services.audit_log import audit_log

router = APIRouter()


@router.post("/ingest", response_model=IngestResponse, summary="Submit a notification event")
async def ingest_notification(event: NotificationEvent):
    """
    Submit a notification event for prioritization.
    Returns the disposition (now / later / never) with an explanation.
    """
    result = await decision_engine.decide(event)
    return IngestResponse(
        event_id=result.event_id,
        disposition=result.disposition,
        reason=result.reason,
        defer_until=result.defer_until,
        decided_at=result.decided_at,
    )


@router.get(
    "/decisions/{event_id}",
    response_model=DecisionDetail,
    summary="Get full audit record for an event",
)
async def get_decision(event_id: str):
    """
    Retrieve the complete audit trail for a notification event,
    including every stage evaluation and AI model output.
    """
    record = await audit_log.get_decision(event_id)
    if not record:
        raise HTTPException(status_code=404, detail=f"No decision found for event_id={event_id}")

    stages = [StageResult(**s) for s in (record.stages_json or [])]
    return DecisionDetail(
        event_id=record.event_id,
        user_id=record.user_id,
        disposition=Disposition(record.disposition),
        reason=record.ai_reason or record.stage_triggered,
        stage_triggered=record.stage_triggered,
        ai_score=record.ai_score,
        ai_reason=record.ai_reason,
        defer_until=record.defer_until,
        fallback_used=record.fallback_used,
        decided_at=record.decided_at,
        stages=stages,
    )


@router.get(
    "/history/{user_id}",
    response_model=HistoryResponse,
    summary="Get notification history for a user",
)
async def get_user_history(
    user_id: str,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """
    Returns paginated notification decision history for a user,
    plus suppression stats for the last 24 hours.
    """
    items_raw, total = await audit_log.get_user_history(user_id, limit, offset)
    suppressed_24h = await audit_log.count_suppressed_24h(user_id)

    items = [
        HistoryItem(
            event_id=i["event_id"],
            event_type=i["event_type"],
            disposition=Disposition(i["disposition"]),
            reason=i["reason"] or "",
            stage_triggered=i["stage_triggered"] or "",
            decided_at=i["decided_at"] or datetime.utcnow(),
            channel=i["channel"] or "",
        )
        for i in items_raw
    ]

    return HistoryResponse(
        user_id=user_id,
        items=items,
        total=total,
        total_suppressed_24h=suppressed_24h,
    )
