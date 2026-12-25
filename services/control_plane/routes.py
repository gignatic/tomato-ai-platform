from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import desc
from sqlalchemy.orm import Session

from shared.config import get_settings
from shared.db import ApiKey, EvalDataset, EvalRun, Order, PromptVersion, Team, Trace, get_db, new_id, utcnow
from shared.providers import get_model_catalog
from shared.routing import get_circuit_breaker
from shared.store import (
    compute_observability_summary,
    create_team_with_key,
    generate_api_key,
    hash_api_key,
    serialize_team,
    serialize_trace,
)

eval_router = APIRouter(prefix="/api/eval", tags=["Eval Hooks"])
api_router = APIRouter(prefix="/api", tags=["Control Plane"])


# --- Request schemas ---

class EvalTeamCreate(BaseModel):
    name: str | None = None
    rpm: int | None = None
    budget_inr: float | None = None
    blocked_topics: list[str] | None = None
    routing_policy: str = "cheapest"


class TeamCreateRequest(BaseModel):
    name: str
    rpm: int = 60
    budget_inr: float = 500.0
    budget_tokens: int = 500_000
    routing_policy: str = "cheapest"
    blocked_topics: list[str] = Field(default_factory=list)
    cache_enabled: bool = True
    cache_threshold: float = 0.88
    cache_ttl_seconds: int = 3600


class TeamUpdateRequest(BaseModel):
    rpm: int | None = None
    budget_inr: float | None = None
    budget_tokens: int | None = None
    routing_policy: str | None = None
    blocked_topics: list[str] | None = None
    cache_enabled: bool | None = None
    cache_threshold: float | None = None
    cache_ttl_seconds: int | None = None
    ab_enabled: bool | None = None
    ab_split_ratio: float | None = None
    ab_candidate_provider: str | None = None


class ApiKeyCreateRequest(BaseModel):
    label: str = "default"
    rpm: int | None = None


class PromptCreateRequest(BaseModel):
    name: str
    template: str
    description: str = ""
    activate: bool = False


class EvalRunRequest(BaseModel):
    dataset_name: str = "refund-golden-v1"
    prompt_name: str = "refund-assistant"
    prompt_v1: int = 1
    prompt_v2: int = 2
    models: list[str] | None = None


# --- Required Automated Evaluation Hooks (exact contract) ---

def _ensure_eval_hooks_enabled() -> None:
    if not get_settings().enable_eval_hooks:
        raise HTTPException(status_code=404, detail="Eval hooks are disabled on this deployment")


@eval_router.post("/team")
def eval_create_team(payload: EvalTeamCreate | None = None, db: Session = Depends(get_db)) -> dict[str, Any]:
    _ensure_eval_hooks_enabled()
    body = payload or EvalTeamCreate()
    team, api_key, raw_key = create_team_with_key(
        db,
        name=body.name,
        rpm=body.rpm,
        budget_inr=body.budget_inr,
        blocked_topics=body.blocked_topics,
        routing_policy=body.routing_policy or "cheapest",
        key_label="eval-auto",
    )
    return {
        "api_key": raw_key,
        "team_id": team.id,
        "team_name": team.name,
        "rpm": team.rpm,
        "budget_inr": team.budget_inr,
        "blocked_topics": team.blocked_topics,
        "key_id": api_key.id,
    }


@eval_router.get("/providers")
def eval_list_providers() -> dict[str, list[str]]:
    _ensure_eval_hooks_enabled()
    return {"providers": get_settings().configured_providers()}


# --- Teams & Keys ---

@api_router.get("/teams")
def list_teams(db: Session = Depends(get_db)) -> dict[str, Any]:
    teams = db.query(Team).order_by(desc(Team.created_at)).all()
    items = []
    for t in teams:
        keys = db.query(ApiKey).filter(ApiKey.team_id == t.id).all()
        d = serialize_team(t)
        d["keys"] = [
            {
                "id": k.id,
                "key_prefix": k.key_prefix,
                "label": k.label,
                "rpm": k.rpm,
                "is_active": k.is_active,
                "created_at": k.created_at.isoformat() if k.created_at else None,
            }
            for k in keys
        ]
        items.append(d)
    return {"teams": items}


@api_router.post("/teams")
def create_team(body: TeamCreateRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    existing = db.query(Team).filter(Team.name == body.name).first()
    if existing:
        raise HTTPException(status_code=409, detail=f"Team '{body.name}' already exists")
    team, api_key, raw_key = create_team_with_key(
        db,
        name=body.name,
        rpm=body.rpm,
        budget_inr=body.budget_inr,
        budget_tokens=body.budget_tokens,
        blocked_topics=body.blocked_topics,
        routing_policy=body.routing_policy,
        cache_enabled=body.cache_enabled,
        cache_threshold=body.cache_threshold,
        cache_ttl_seconds=body.cache_ttl_seconds,
    )
    out = serialize_team(team)
    out["api_key"] = raw_key
    out["key_id"] = api_key.id
    return out


@api_router.patch("/teams/{team_id}")
def update_team(team_id: str, body: TeamUpdateRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    team = db.query(Team).filter(Team.id == team_id).first()
    if not team:
        raise HTTPException(status_code=404, detail="Team not found")
    for field in (
        "rpm",
        "budget_inr",
        "budget_tokens",
        "routing_policy",
        "cache_enabled",
        "cache_threshold",
        "cache_ttl_seconds",
        "ab_enabled",
        "ab_split_ratio",
        "ab_candidate_provider",
    ):
        val = getattr(body, field)
        if val is not None:
            setattr(team, field, val)
    if body.blocked_topics is not None:
        team.blocked_topics_json = json.dumps(body.blocked_topics)
    db.commit()
    db.refresh(team)
    return serialize_team(team)


@api_router.post("/teams/{team_id}/keys")
def create_key_for_team(team_id: str, body: ApiKeyCreateRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    team = db.query(Team).filter(Team.id == team_id).first()
    if not team:
        raise HTTPException(status_code=404, detail="Team not found")
    raw_key = generate_api_key()
    key = ApiKey(
        id=new_id("key"),
        team_id=team.id,
        key_hash=hash_api_key(raw_key),
        key_prefix=raw_key[:14] + "...",
        label=body.label,
        rpm=body.rpm,
        is_active=True,
    )
    db.add(key)
    db.commit()
    return {"id": key.id, "key_prefix": key.key_prefix, "label": key.label, "api_key": raw_key}


# --- Prompt Registry (M6) ---

@api_router.get("/prompts")
def list_prompts(db: Session = Depends(get_db)) -> dict[str, Any]:
    prompts = db.query(PromptVersion).order_by(PromptVersion.name, desc(PromptVersion.version)).all()
    return {
        "prompts": [
            {
                "id": p.id,
                "name": p.name,
                "version": p.version,
                "template": p.template,
                "variables": json.loads(p.variables_json or "[]"),
                "description": p.description,
                "is_active": p.is_active,
                "created_at": p.created_at.isoformat() if p.created_at else None,
            }
            for p in prompts
        ]
    }


@api_router.post("/prompts")
def create_prompt_version(body: PromptCreateRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    latest = (
        db.query(PromptVersion)
        .filter(PromptVersion.name == body.name)
        .order_by(desc(PromptVersion.version))
        .first()
    )
    next_version = (latest.version + 1) if latest else 1
    variables = sorted(set(re.findall(r"\{\{(\w+)\}\}", body.template)))
    if body.activate:
        db.query(PromptVersion).filter(PromptVersion.name == body.name).update({"is_active": False})
    p = PromptVersion(
        id=new_id("prm"),
        name=body.name,
        version=next_version,
        template=body.template,
        variables_json=json.dumps(variables),
        description=body.description,
        is_active=body.activate or (latest is None),
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return {
        "id": p.id,
        "name": p.name,
        "version": p.version,
        "variables": variables,
        "is_active": p.is_active,
    }


@api_router.post("/prompts/{prompt_name}/promote/{version}")
def promote_prompt_version(prompt_name: str, version: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    target = (
        db.query(PromptVersion)
        .filter(PromptVersion.name == prompt_name, PromptVersion.version == version)
        .first()
    )
    if not target:
        raise HTTPException(status_code=404, detail="Prompt version not found")
    db.query(PromptVersion).filter(PromptVersion.name == prompt_name).update({"is_active": False})
    target.is_active = True
    db.commit()
    return {"status": "promoted", "name": prompt_name, "active_version": version}


# --- Eval Datasets & Runs (M6) ---

@api_router.get("/evals")
def list_eval_runs(db: Session = Depends(get_db)) -> dict[str, Any]:
    runs = db.query(EvalRun).order_by(desc(EvalRun.created_at)).limit(50).all()
    datasets = db.query(EvalDataset).all()
    return {
        "datasets": [
            {
                "id": d.id,
                "name": d.name,
                "description": d.description,
                "items_count": len(json.loads(d.items_json or "[]")),
            }
            for d in datasets
        ],
        "runs": [
            {
                "id": r.id,
                "prompt_name": r.prompt_name,
                "prompt_v1": r.prompt_v1,
                "prompt_v2": r.prompt_v2,
                "models": json.loads(r.models_json or "[]"),
                "status": r.status,
                "results": json.loads(r.results_json or "{}"),
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "completed_at": r.completed_at.isoformat() if r.completed_at else None,
            }
            for r in runs
        ],
    }


def _trigger_eval_bg(run_id: str) -> None:
    from services.eval_runner.runner import execute_eval_run

    asyncio.run(execute_eval_run(run_id))


@api_router.post("/evals/run")
def start_eval_run(body: EvalRunRequest, bg: BackgroundTasks, db: Session = Depends(get_db)) -> dict[str, Any]:
    dataset = db.query(EvalDataset).filter(EvalDataset.name == body.dataset_name).first()
    if not dataset:
        raise HTTPException(status_code=404, detail=f"Dataset '{body.dataset_name}' not found")
    in_flight = (
        db.query(EvalRun)
        .filter(
            EvalRun.dataset_id == dataset.id,
            EvalRun.prompt_name == body.prompt_name,
            EvalRun.prompt_v1 == body.prompt_v1,
            EvalRun.prompt_v2 == body.prompt_v2,
            EvalRun.status.in_(["pending", "running"]),
        )
        .first()
    )
    if in_flight:
        raise HTTPException(
            status_code=409,
            detail=f"Eval run '{in_flight.id}' is already {in_flight.status} for {body.prompt_name} v{body.prompt_v1} vs v{body.prompt_v2}.",
        )
    models = body.models
    if not models:
        enabled = set(get_settings().configured_providers())
        cat = [c for c in get_model_catalog() if c.provider in enabled]
        seen: set[str] = set()
        models = []
        for c in cat:
            if c.provider not in seen:
                models.append(c.model)
                seen.add(c.provider)
            if len(models) >= 2:
                break
    run = EvalRun(
        id=new_id("eval"),
        dataset_id=dataset.id,
        prompt_name=body.prompt_name,
        prompt_v1=body.prompt_v1,
        prompt_v2=body.prompt_v2,
        models_json=json.dumps(models),
        status="pending",
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    bg.add_task(_trigger_eval_bg, run.id)
    return {"run_id": run.id, "status": "pending", "models": models}


# --- Observability, Traces & Shadow Reports (M7 + G3) ---

@api_router.get("/metrics/summary")
def metrics_summary(db: Session = Depends(get_db)) -> dict[str, Any]:
    summary = compute_observability_summary(db)
    summary["providers"] = get_settings().configured_providers()
    summary["circuit_breakers"] = get_circuit_breaker().snapshot()
    return summary


@api_router.get("/traces")
def list_traces(
    limit: int = 100,
    team_id: str | None = None,
    include_shadow: bool = False,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    q = db.query(Trace)
    if team_id:
        q = q.filter(Trace.team_id == team_id)
    if not include_shadow:
        q = q.filter(Trace.is_shadow == False)  # noqa: E712
    rows = q.order_by(desc(Trace.created_at)).limit(min(limit, 500)).all()
    return {"traces": [serialize_trace(r) for r in rows]}


@api_router.get("/shadow/report")
def shadow_comparison_report(db: Session = Depends(get_db)) -> dict[str, Any]:
    shadows = db.query(Trace).filter(Trace.is_shadow == True).order_by(desc(Trace.created_at)).limit(200).all()  # noqa: E712
    primaries = db.query(Trace).filter(Trace.is_shadow == False).order_by(desc(Trace.created_at)).limit(200).all()  # noqa: E712
    p_avg = round(sum(t.latency_ms for t in primaries) / max(1, len(primaries)), 2) if primaries else 0.0
    s_avg = round(sum(t.latency_ms for t in shadows) / max(1, len(shadows)), 2) if shadows else 0.0
    return {
        "primary_count": len(primaries),
        "shadow_count": len(shadows),
        "primary_avg_latency_ms": p_avg,
        "shadow_avg_latency_ms": s_avg,
        "shadow_avg_cost_inr": round(sum(t.cost_inr for t in shadows) / max(1, len(shadows)), 6) if shadows else 0.0,
        "shadow_error_rate_pct": round(
            sum(1 for t in shadows if t.status_code >= 400) / max(1, len(shadows)) * 100.0, 2
        )
        if shadows
        else 0.0,
    }


@api_router.get("/orders")
def list_orders(db: Session = Depends(get_db)) -> dict[str, Any]:
    orders = db.query(Order).order_by(Order.order_id).all()
    return {
        "orders": [
            {
                "order_id": o.order_id,
                "customer_name": o.customer_name,
                "item": o.item,
                "amount_inr": o.amount_inr,
                "status": o.status,
                "issue_reported": o.issue_reported,
                "refund_eligible": o.refund_eligible,
                "refund_reason": o.refund_reason,
                "refunded": o.refunded,
            }
            for o in orders
        ]
    }
