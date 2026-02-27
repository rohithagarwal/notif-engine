from fastapi import APIRouter, HTTPException
from typing import List

from app.models.schemas import RuleUpsert, RuleResponse
from app.services.rules_engine import rules_engine

router = APIRouter()


@router.put("", response_model=RuleResponse, summary="Upsert a prioritization rule")
async def upsert_rule(req: RuleUpsert):
    """
    Add or update a suppression / prioritization rule.
    Rules are hot-loaded — no restart required.
    First matching rule wins; new rules are inserted at the top (highest precedence).
    """
    return rules_engine.upsert_rule(req)


@router.get("", response_model=List[RuleResponse], summary="List all active rules")
async def list_rules():
    return rules_engine.list_rules()


@router.delete("/{rule_id}", summary="Delete a rule by ID")
async def delete_rule(rule_id: str):
    deleted = rules_engine.delete_rule(rule_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Rule '{rule_id}' not found")
    return {"rule_id": rule_id, "deleted": True}
