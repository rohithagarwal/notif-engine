from datetime import datetime
from sqlalchemy import Column, String, Float, Boolean, DateTime, Text, JSON
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.core.config import settings


class Base(DeclarativeBase):
    pass


class EventRecord(Base):
    __tablename__ = "events"

    event_id = Column(String, primary_key=True)
    user_id = Column(String, nullable=False, index=True)
    event_type = Column(String, nullable=False)
    message = Column(Text)
    title = Column(String)
    source = Column(String)
    priority_hint = Column(String)
    channel = Column(String)
    metadata_json = Column(JSON)
    dedupe_key = Column(String)
    expires_at = Column(DateTime)
    received_at = Column(DateTime, default=datetime.utcnow)


class DecisionRecord(Base):
    __tablename__ = "decisions"

    decision_id = Column(String, primary_key=True)
    event_id = Column(String, nullable=False, index=True)
    user_id = Column(String, nullable=False, index=True)
    disposition = Column(String, nullable=False)
    stage_triggered = Column(String)
    ai_score = Column(Float)
    ai_reason = Column(Text)
    defer_until = Column(DateTime)
    decided_at = Column(DateTime, default=datetime.utcnow)
    fallback_used = Column(Boolean, default=False)
    stages_json = Column(JSON)       # full waterfall trace


# ── DB engine & session factory ───────────────────────────────────────────────

engine = create_async_engine(settings.DATABASE_URL, echo=False)

AsyncSessionLocal = sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def get_db():
    async with AsyncSessionLocal() as session:
        yield session
