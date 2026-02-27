from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager

from app.api import notifications, rules, health
from app.services.state_store import state_store
from app.services.rules_engine import rules_engine
from app.core.config import settings


@asynccontextmanager
async def lifespan(app: FastAPI):
    await state_store.connect()
    await rules_engine.load_rules()
    yield
    await state_store.disconnect()


app = FastAPI(
    title="Notification Prioritization Engine",
    description="Classifies notification events into Now / Later / Never",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(notifications.router, prefix="/v1/notifications", tags=["Notifications"])
app.include_router(rules.router, prefix="/v1/rules", tags=["Rules"])
app.include_router(health.router, prefix="/v1", tags=["Health"])
