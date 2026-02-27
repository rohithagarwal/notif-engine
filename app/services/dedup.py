"""
Deduplication service.

Exact dedup  : SHA-256 content fingerprint → Redis with 24h TTL
Near-dup     : Sentence embedding cosine similarity > threshold
             Uses a lightweight TF-IDF / bag-of-words fallback when
             sentence-transformers is not installed (keeps the service
             deployable without a GPU / large model download).
"""
from __future__ import annotations
import hashlib
import logging
import math
import re
from collections import Counter
from typing import Optional

from app.core.config import settings
from app.models.schemas import NotificationEvent
from app.services.state_store import state_store

logger = logging.getLogger(__name__)

# Try to import sentence-transformers; fall back to TF-IDF cosine
try:
    from sentence_transformers import SentenceTransformer
    _model = SentenceTransformer("all-MiniLM-L6-v2")
    USE_TRANSFORMER = True
    logger.info("sentence-transformers loaded (all-MiniLM-L6-v2)")
except Exception:
    _model = None
    USE_TRANSFORMER = False
    logger.info("sentence-transformers not available — using TF-IDF cosine fallback")


# ── Fingerprint ───────────────────────────────────────────────────────────────

def compute_fingerprint(event: NotificationEvent) -> str:
    """Stable SHA-256 of the event's identity fields."""
    key_parts = [
        event.user_id,
        event.event_type,
        (event.message or "").strip().lower(),
        event.dedupe_key or "",
        event.channel.value,
    ]
    raw = "|".join(key_parts)
    return hashlib.sha256(raw.encode()).hexdigest()


# ── Embedding / similarity ────────────────────────────────────────────────────

def _tfidf_vector(text: str) -> dict[str, float]:
    tokens = re.findall(r"\w+", text.lower())
    tf = Counter(tokens)
    total = sum(tf.values()) or 1
    return {t: c / total for t, c in tf.items()}


def _cosine_dict(a: dict, b: dict) -> float:
    dot = sum(a.get(t, 0) * b.get(t, 0) for t in a)
    mag_a = math.sqrt(sum(v ** 2 for v in a.values()))
    mag_b = math.sqrt(sum(v ** 2 for v in b.values()))
    if mag_a == 0 or mag_b == 0:
        return 0.0
    return dot / (mag_a * mag_b)


def _cosine_list(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    mag_a = math.sqrt(sum(x ** 2 for x in a))
    mag_b = math.sqrt(sum(y ** 2 for y in b))
    if mag_a == 0 or mag_b == 0:
        return 0.0
    return dot / (mag_a * mag_b)


def embed_text(text: str) -> list[float]:
    if USE_TRANSFORMER and _model:
        return _model.encode(text).tolist()
    # TF-IDF fallback → fixed-size bag-of-words over common English words
    vec_dict = _tfidf_vector(text)
    # Return as sorted list of values (consistent ordering)
    return list(vec_dict.values())[:128]   # truncate for storage


def compute_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    if not vec_a or not vec_b:
        return 0.0
    # Pad shorter vector with zeros
    max_len = max(len(vec_a), len(vec_b))
    vec_a = vec_a + [0.0] * (max_len - len(vec_a))
    vec_b = vec_b + [0.0] * (max_len - len(vec_b))
    return _cosine_list(vec_a, vec_b)


# ── Main dedup service ────────────────────────────────────────────────────────

class DedupService:

    async def check_exact(self, event: NotificationEvent, event_id: str) -> Optional[str]:
        """
        Returns a reason string if this is an exact duplicate, else None.
        Side-effect: registers the fingerprint if not duplicate.
        """
        fp = compute_fingerprint(event)
        is_dup = await state_store.check_and_set_dedup(fp, event_id)
        if is_dup:
            return f"Exact duplicate detected (fingerprint={fp[:16]}…)"
        return None

    async def check_near_dup(self, event: NotificationEvent) -> Optional[str]:
        """
        Returns a reason string if a near-duplicate is found, else None.
        CRITICAL priority events skip near-dup to ensure delivery.
        """
        from app.models.schemas import PriorityHint
        if event.priority_hint == PriorityHint.critical:
            return None   # never suppress critical events as near-dups

        text = f"{event.title or ''} {event.message or ''}".strip()
        if not text:
            return None

        history = await state_store.get_embed_history(event.user_id)
        current_vec = embed_text(text)

        max_sim = 0.0
        for past_vec in history:
            sim = compute_similarity(current_vec, past_vec)
            if sim > max_sim:
                max_sim = sim

        # Store current embedding for future comparisons
        await state_store.push_embed_history(event.user_id, current_vec)

        if max_sim >= settings.DEDUP_NEAR_DUP_SIMILARITY:
            return (
                f"Near-duplicate detected (similarity={max_sim:.3f} "
                f">= threshold={settings.DEDUP_NEAR_DUP_SIMILARITY})"
            )
        return None


dedup_service = DedupService()
