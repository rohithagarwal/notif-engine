# Notification Prioritization Engine

A production-grade AI-native backend that classifies every incoming notification event into **Now / Later / Never** — eliminating alert fatigue, duplicate spam, and missed critical alerts.

Built for the **Cyepro Solutions AI Team Hiring — Round 1** technical assessment.

---

## Features

| Feature | Details |
|---|---|
| **9-Stage Decision Waterfall** | Expiry → Kill-switch → Critical override → Exact dedup → Near-dup → Fatigue hard cap → Fatigue soft cap → DND blackout → Rules engine → AI scorer |
| **Exact Deduplication** | SHA-256 content fingerprint with 24-hour Redis TTL |
| **Near-Duplicate Detection** | Cosine similarity on sentence embeddings (TF-IDF fallback if model not installed) |
| **Configurable Rules Engine** | YAML-based rules, hot-reloaded every 5 seconds — no restarts needed |
| **AI Scorer** | OpenAI-compatible endpoint with 80ms timeout + automatic heuristic fallback |
| **Full Audit Log** | Every decision (including suppressed) written to SQLite/Postgres with full stage trace |
| **Graceful Degradation** | Works without Redis (in-memory fallback) and without AI (heuristic fallback) |
| **REST API** | 5 documented endpoints with Swagger UI |

---

## Architecture

```
Inbound Event
      │
      ▼
┌─────────────┐     ┌──────────────┐
│  FastAPI    │────▶│ Decision     │
│  Gateway    │     │ Engine       │──────────────────────┐
└─────────────┘     │ (9 stages)   │                      │
                    └──────┬───────┘                      │
                           │                              ▼
              ┌────────────┼────────────┐         ┌──────────────┐
              ▼            ▼            ▼         │  Audit Log   │
       ┌────────────┐ ┌─────────┐ ┌──────────┐   │  (SQLite /   │
       │ State Store│ │  Rules  │ │ AI Scorer│   │  Postgres)   │
       │  (Redis /  │ │ Engine  │ │ + Fallbk │   └──────────────┘
       │  in-memory)│ │ (YAML)  │ └──────────┘
       └────────────┘ └─────────┘
```

### Decision Waterfall

```
Stage 1  ── Expired?            → Never
Stage 2  ── Kill-switch / opt-out? → Never
Stage 3  ── CRITICAL priority?  → Now  (hard override)
Stage 4  ── Exact duplicate?    → Never
Stage 5  ── Near-duplicate?     → Never  (cosine sim > 0.92)
Stage 6  ── Fatigue hard cap?   → Never  (> 20 notifs/hour)
Stage 7  ── Fatigue soft cap?   → Later  (> 10/hour or > 4/15min, low-priority only)
Stage 8  ── DND blackout hours? → Later  (deferred to end of window)
Stage 9  ── Rules engine match? → Now / Later / Never
Stage 10 ── AI scorer           → Now / Later / Never  (heuristic if AI unavailable)
```

---

## Quickstart

### Option A — Local (no Docker)

```bash
# 1. Clone
git clone https://github.com/YOUR_USERNAME/notif-engine.git
cd notif-engine

# 2. Create virtual environment
python -m venv .venv
source .venv/bin/activate       # Windows: .venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. (Optional) Install sentence-transformers for semantic near-dup detection
pip install sentence-transformers

# 5. Copy and edit config
cp .env.example .env

# 6. Start the server
uvicorn app.main:app --reload --port 8000
```

Open **http://localhost:8000/docs** for the interactive Swagger UI.

> Redis is optional. If not running, the engine automatically uses an in-memory fallback.

### Option B — Docker Compose (Redis included)

```bash
docker compose up --build
```

---

## API Reference

### `POST /v1/notifications/ingest`
Submit a notification event for prioritization.

```json
{
  "user_id": "user_123",
  "event_type": "message",
  "message": "You have a new message from Alice",
  "title": "New Message",
  "source": "chat_service",
  "priority_hint": "normal",
  "channel": "push",
  "metadata": {},
  "dedupe_key": "msg_abc123",
  "expires_at": null
}
```

**Response:**
```json
{
  "event_id": "550e8400-e29b-41d4-a716-446655440000",
  "disposition": "now",
  "reason": "AI score=0.78 | Message from a contact is time-sensitive",
  "defer_until": null,
  "decided_at": "2025-02-25T10:30:00Z"
}
```

---

### `GET /v1/notifications/decisions/{event_id}`
Full audit trail with every stage evaluation.

```json
{
  "event_id": "...",
  "disposition": "never",
  "stage_triggered": "exact_dedup",
  "stages": [
    { "stage": "expired_check", "triggered": false, "reason": "Not expired" },
    { "stage": "kill_switch",   "triggered": false, "reason": "No kill-switch active" },
    { "stage": "exact_dedup",   "triggered": true,  "disposition": "never", "reason": "Exact duplicate detected (fingerprint=a3f1b2c4...)" }
  ],
  "fallback_used": false,
  "decided_at": "2025-02-25T10:30:01Z"
}
```

---

### `GET /v1/notifications/history/{user_id}`
Paginated delivery history with suppression stats.

```
GET /v1/notifications/history/user_123?limit=20&offset=0
```

---

### `PUT /v1/rules`
Add or update a rule without redeployment.

```json
{
  "condition": {
    "event_type": "promotion",
    "channel": "sms"
  },
  "action": "never",
  "rationale": "No promotional SMS — too intrusive",
  "active": true
}
```

---

### `GET /v1/health`
System health and dependency status.

```json
{
  "status": "ok",
  "ai_available": false,
  "redis_available": true,
  "redis_latency_ms": 0.42,
  "queue_depth": 0,
  "uptime_seconds": 42.3
}
```

---

## Configuration

All settings are configurable via `.env`:

| Variable | Default | Description |
|---|---|---|
| `REDIS_URL` | `redis://localhost:6379` | Redis connection string |
| `DATABASE_URL` | `sqlite+aiosqlite:///./notif_engine.db` | DB URL |
| `AI_SCORER_URL` | `null` | OpenAI-compatible endpoint base URL |
| `AI_SCORER_API_KEY` | `null` | API key for AI scorer |
| `AI_SCORER_TIMEOUT_MS` | `80` | Max wait for AI response before fallback |
| `FATIGUE_HARD_CAP_PER_HOUR` | `20` | Max notifications per user per hour |
| `FATIGUE_SOFT_CAP_PER_HOUR` | `10` | Soft cap — low-priority events deferred |
| `DEDUP_NEAR_DUP_SIMILARITY` | `0.92` | Cosine similarity threshold for near-dup |
| `DEFAULT_DEFER_MINUTES` | `30` | How far ahead to schedule "Later" events |
| `RULES_FILE` | `rules/default_rules.yaml` | Path to rules file |

---

## Rules Engine

Rules live in `rules/default_rules.yaml` and are hot-reloaded every 5 seconds.

```yaml
rules:
  - rule_id: suppress_promo_sms
    condition:
      event_type: promotion
      channel: sms
    action: never
    rationale: Promotional messages must never be sent via SMS.
    active: true

  - rule_id: immediate_security_alerts
    condition:
      event_type: security_alert
    action: now
    rationale: Security alerts must always be delivered immediately.
    active: true
```

Rules are evaluated top-to-bottom; first match wins. You can also manage rules via the API (`PUT /v1/rules`, `GET /v1/rules`, `DELETE /v1/rules/{id}`).

---

## Running Tests

```bash
pip install pytest pytest-asyncio
pytest tests/ -v
```

---

## Fallback Strategy

The system is designed to **never lose important notifications**:

| Failure | Behaviour |
|---|---|
| AI scorer timeout (> 80ms) | Heuristic fallback based on `priority_hint` |
| AI scorer error | Same heuristic fallback; `fallback_used: true` in audit log |
| Redis unavailable | In-memory counter/dedup fallback; dedup/fatigue checks continue |
| DB write failure | Logged as error; **never blocks the decision response** |
| Rules file missing | Warning logged; engine continues without rules |

---

## Project Structure

```
notif-engine/
├── app/
│   ├── main.py                  # FastAPI app + lifespan
│   ├── api/
│   │   ├── notifications.py     # Ingest, decisions, history endpoints
│   │   ├── rules.py             # Rule management endpoints
│   │   └── health.py            # Health check endpoint
│   ├── core/
│   │   └── config.py            # Pydantic settings
│   ├── models/
│   │   ├── schemas.py           # Pydantic request/response models
│   │   └── db.py                # SQLAlchemy ORM models + engine
│   └── services/
│       ├── decision_engine.py   # 9-stage waterfall classifier
│       ├── dedup.py             # Exact + near-dup detection
│       ├── rules_engine.py      # YAML rules loader + evaluator
│       ├── ai_scorer.py         # AI scorer + heuristic fallback
│       ├── audit_log.py         # Append-only decision log
│       └── state_store.py       # Redis / in-memory state
├── rules/
│   └── default_rules.yaml       # Default suppression/priority rules
├── tests/
│   └── test_engine.py           # Unit + integration tests
├── docker-compose.yml
├── Dockerfile
├── requirements.txt
└── .env.example
```

---

## Tools Used

- **Claude (Anthropic)** — assisted with document structure and code review suggestions
- All architectural decisions, logic design, and implementation by the candidate

---

## License

MIT
