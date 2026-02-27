import time
from fastapi import APIRouter
from app.models.schemas import HealthResponse
from app.services.state_store import state_store
from app.services.ai_scorer import ai_scorer

router = APIRouter()

_start_time = time.time()


@router.get("/health", response_model=HealthResponse, summary="System health check")
async def health():
    redis_ok, redis_latency = await state_store.ping()

    status = "ok"
    if not redis_ok or state_store.using_fallback:
        status = "degraded"

    return HealthResponse(
        status=status,
        ai_available=ai_scorer.is_available,
        redis_available=redis_ok,
        redis_latency_ms=redis_latency if redis_ok else None,
        queue_depth=0,   # extend with real queue monitoring as needed
        uptime_seconds=round(time.time() - _start_time, 1),
    )
