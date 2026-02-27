"""
Human-configurable rules engine.
Rules are stored in a YAML file AND in-memory (synced from Redis when available).
Hot-reload: rules are refreshed every 5 seconds without redeployment.
"""
from __future__ import annotations
import asyncio
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

import yaml

from app.core.config import settings
from app.models.schemas import (
    Disposition, NotificationEvent, RuleCondition, RuleUpsert, RuleResponse
)

logger = logging.getLogger(__name__)


class RulesEngine:
    def __init__(self):
        self._rules: list[dict] = []
        self._reload_task: Optional[asyncio.Task] = None

    async def load_rules(self):
        self._rules = self._read_yaml_rules()
        self._reload_task = asyncio.create_task(self._hot_reload_loop())
        logger.info("Loaded %d rules from %s", len(self._rules), settings.RULES_FILE)

    def _read_yaml_rules(self) -> list[dict]:
        path = Path(settings.RULES_FILE)
        if not path.exists():
            logger.warning("Rules file not found: %s", path)
            return []
        with open(path) as f:
            data = yaml.safe_load(f) or {}
        return [r for r in data.get("rules", []) if r.get("active", True)]

    async def _hot_reload_loop(self):
        while True:
            await asyncio.sleep(5)
            try:
                fresh = self._read_yaml_rules()
                if fresh != self._rules:
                    self._rules = fresh
                    logger.info("Rules hot-reloaded: %d rules active", len(self._rules))
            except Exception as e:
                logger.error("Hot-reload failed: %s", e)

    def evaluate(self, event: NotificationEvent) -> Optional[tuple[Disposition, str]]:
        """
        Returns (disposition, rationale) if a rule matches, else None.
        Rules are evaluated in order; first match wins.
        """
        for rule in self._rules:
            if not rule.get("active", True):
                continue
            cond = rule.get("condition", {})
            if self._matches(event, cond):
                action = Disposition(rule["action"])
                rationale = rule.get("rationale", "Matched rule: " + rule.get("rule_id", "?"))
                return action, f"[Rule: {rule.get('rule_id', 'unknown')}] {rationale}"
        return None

    def _matches(self, event: NotificationEvent, cond: dict) -> bool:
        if cond.get("event_type") and cond["event_type"] != event.event_type:
            return False
        if cond.get("source") and cond["source"] != event.source:
            return False
        if cond.get("priority_hint") and cond["priority_hint"] != (event.priority_hint.value if event.priority_hint else None):
            return False
        if cond.get("channel") and cond["channel"] != event.channel.value:
            return False
        if cond.get("user_id") and cond["user_id"] != event.user_id:
            return False
        return True

    # ── Programmatic rule management ──────────────────────────────────────────

    def upsert_rule(self, req: RuleUpsert) -> RuleResponse:
        rule_id = req.rule_id or str(uuid.uuid4())[:8]
        rule_dict = {
            "rule_id": rule_id,
            "condition": req.condition.model_dump(exclude_none=True),
            "action": req.action.value,
            "rationale": req.rationale,
            "active": req.active,
        }
        # Replace if exists, else append
        existing = next((i for i, r in enumerate(self._rules) if r.get("rule_id") == rule_id), None)
        if existing is not None:
            self._rules[existing] = rule_dict
        else:
            self._rules.insert(0, rule_dict)   # new rules take precedence

        # Persist back to YAML
        self._save_yaml()

        return RuleResponse(
            rule_id=rule_id,
            condition=req.condition,
            action=req.action,
            rationale=req.rationale,
            active=req.active,
            applied_at=datetime.utcnow(),
        )

    def list_rules(self) -> list[RuleResponse]:
        out = []
        for r in self._rules:
            out.append(RuleResponse(
                rule_id=r["rule_id"],
                condition=RuleCondition(**r.get("condition", {})),
                action=Disposition(r["action"]),
                rationale=r.get("rationale", ""),
                active=r.get("active", True),
                applied_at=datetime.utcnow(),
            ))
        return out

    def delete_rule(self, rule_id: str) -> bool:
        before = len(self._rules)
        self._rules = [r for r in self._rules if r.get("rule_id") != rule_id]
        if len(self._rules) < before:
            self._save_yaml()
            return True
        return False

    def _save_yaml(self):
        path = Path(settings.RULES_FILE)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w") as f:
            yaml.safe_dump({"rules": self._rules}, f, default_flow_style=False)


rules_engine = RulesEngine()
