from __future__ import annotations
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field
import uuid


class Channel(str, Enum):
    push = "push"
    email = "email"
    sms = "sms"
    in_app = "in_app"


class PriorityHint(str, Enum):
    low = "low"
    normal = "normal"
    high = "high"
    critical = "critical"


class Disposition(str, Enum):
    now = "now"
    later = "later"
    never = "never"


# ── Inbound event ────────────────────────────────────────────────────────────

class NotificationEvent(BaseModel):
    user_id: str
    event_type: str
    message: str
    title: Optional[str] = None
    source: Optional[str] = None
    priority_hint: Optional[PriorityHint] = PriorityHint.normal
    timestamp: Optional[datetime] = Field(default_factory=datetime.utcnow)
    channel: Channel = Channel.push
    metadata: Optional[Dict[str, Any]] = {}
    dedupe_key: Optional[str] = None
    expires_at: Optional[datetime] = None


# ── Decision output ───────────────────────────────────────────────────────────

class StageResult(BaseModel):
    stage: str
    triggered: bool
    disposition: Optional[Disposition] = None
    reason: str


class DecisionResult(BaseModel):
    event_id: str
    user_id: str
    disposition: Disposition
    reason: str
    stage_triggered: str
    ai_score: Optional[float] = None
    ai_reason: Optional[str] = None
    defer_until: Optional[datetime] = None
    fallback_used: bool = False
    decided_at: datetime = Field(default_factory=datetime.utcnow)
    stages: List[StageResult] = []


# ── API responses ─────────────────────────────────────────────────────────────

class IngestResponse(BaseModel):
    event_id: str
    disposition: Disposition
    reason: str
    defer_until: Optional[datetime] = None
    decided_at: datetime


class DecisionDetail(DecisionResult):
    pass


class HistoryItem(BaseModel):
    event_id: str
    event_type: str
    disposition: Disposition
    reason: str
    stage_triggered: str
    decided_at: datetime
    channel: str


class HistoryResponse(BaseModel):
    user_id: str
    items: List[HistoryItem]
    total: int
    total_suppressed_24h: int


# ── Rules ─────────────────────────────────────────────────────────────────────

class RuleCondition(BaseModel):
    event_type: Optional[str] = None
    source: Optional[str] = None
    priority_hint: Optional[PriorityHint] = None
    channel: Optional[Channel] = None
    user_id: Optional[str] = None          # None = all users


class RuleUpsert(BaseModel):
    rule_id: Optional[str] = None
    condition: RuleCondition
    action: Disposition
    rationale: str
    active: bool = True


class RuleResponse(BaseModel):
    rule_id: str
    condition: RuleCondition
    action: Disposition
    rationale: str
    active: bool
    applied_at: datetime


# ── Health ────────────────────────────────────────────────────────────────────

class HealthResponse(BaseModel):
    status: str                     # "ok" | "degraded"
    ai_available: bool
    redis_available: bool
    redis_latency_ms: Optional[float]
    queue_depth: int
    uptime_seconds: float
