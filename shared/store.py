from __future__ import annotations

import datetime as dt
import hashlib
import json
import secrets
from typing import Any

import numpy as np
from sqlalchemy import desc
from sqlalchemy.orm import Session

from shared.db import ApiKey, EvalDataset, EvalRun, Order, PromptVersion, Team, Trace, new_id, utcnow


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def generate_api_key() -> str:
    return f"tm_live_{secrets.token_urlsafe(24)}"


def create_team_with_key(
    db: Session,
    name: str | None = None,
    rpm: int | None = None,
    budget_inr: float | None = None,
    budget_tokens: int | None = None,
    blocked_topics: list[str] | None = None,
    routing_policy: str = "cheapest",
    cache_enabled: bool = True,
    cache_threshold: float = 0.88,
    cache_ttl_seconds: int = 3600,
    key_label: str = "default",
) -> tuple[Team, ApiKey, str]:
    team_name = name or f"team-{secrets.token_hex(4)}"
    team = Team(
        id=new_id("team"),
        name=team_name,
        rpm=rpm if rpm is not None else 60,
        budget_inr=float(budget_inr) if budget_inr is not None else 500.0,
        budget_tokens=int(budget_tokens) if budget_tokens is not None else 500_000,
        routing_policy=routing_policy or "cheapest",
        blocked_topics_json=json.dumps(blocked_topics or []),
        cache_enabled=cache_enabled,
        cache_threshold=cache_threshold,
        cache_ttl_seconds=cache_ttl_seconds,
    )
    db.add(team)
    db.flush()

    raw_key = generate_api_key()
    api_key = ApiKey(
        id=new_id("key"),
        team_id=team.id,
        key_hash=hash_api_key(raw_key),
        key_prefix=raw_key[:14] + "...",
        label=key_label,
        rpm=rpm,
        is_active=True,
    )
    db.add(api_key)
    db.commit()
    db.refresh(team)
    db.refresh(api_key)
    return team, api_key, raw_key


def resolve_team_by_api_key(db: Session, raw_key: str) -> tuple[Team, ApiKey] | None:
    if not raw_key:
        return None
    kh = hash_api_key(raw_key)
    key = db.query(ApiKey).filter(ApiKey.key_hash == kh, ApiKey.is_active == True).first()  # noqa: E712
    if key is None:
        return None
    team = db.query(Team).filter(Team.id == key.team_id).first()
    if team is None:
        return None
    return team, key


def record_team_usage(db: Session, team_id: str, tokens: int, cost_inr: float) -> None:
    team = db.query(Team).filter(Team.id == team_id).first()
    if team is None:
        return
    team.spent_tokens += max(0, int(tokens))
    team.spent_inr = round(team.spent_inr + max(0.0, float(cost_inr)), 6)
    db.commit()


def write_trace(db: Session, data: dict[str, Any]) -> Trace:
    trace = Trace(
        id=data.get("id") or new_id("tr"),
        request_id=data.get("request_id") or new_id("req"),
        team_id=data.get("team_id", ""),
        team_name=data.get("team_name", ""),
        api_key_id=data.get("api_key_id", ""),
        requested_model=data.get("requested_model", "auto"),
        resolved_model=data.get("resolved_model", ""),
        provider=data.get("provider", ""),
        routing_policy=data.get("routing_policy", "cheapest"),
        fallback_used=bool(data.get("fallback_used", False)),
        fallback_from=data.get("fallback_from"),
        retry_count=int(data.get("retry_count", 0)),
        cache_hit=bool(data.get("cache_hit", False)),
        cache_similarity=float(data.get("cache_similarity", 0.0)),
        pii_redacted=bool(data.get("pii_redacted", False)),
        pii_types_json=json.dumps(data.get("pii_types", [])),
        blocked_topic=data.get("blocked_topic"),
        schema_repaired=bool(data.get("schema_repaired", False)),
        prompt_name=data.get("prompt_name"),
        prompt_version=data.get("prompt_version"),
        prompt_tokens=int(data.get("prompt_tokens", 0)),
        completion_tokens=int(data.get("completion_tokens", 0)),
        total_tokens=int(data.get("total_tokens", 0)),
        cost_inr=float(data.get("cost_inr", 0.0)),
        latency_ms=float(data.get("latency_ms", 0.0)),
        gateway_overhead_ms=float(data.get("gateway_overhead_ms", 0.0)),
        status_code=int(data.get("status_code", 200)),
        error_message=data.get("error_message"),
        is_stream=bool(data.get("is_stream", False)),
        is_shadow=bool(data.get("is_shadow", False)),
        ab_variant=data.get("ab_variant"),
        request_preview=str(data.get("request_preview", ""))[:300],
        response_preview=str(data.get("response_preview", ""))[:300],
    )
    db.add(trace)
    db.commit()
    return trace


def render_active_prompt(db: Session, prompt_name: str, variables: dict[str, Any] | None = None) -> tuple[str | None, int | None]:
    prompt = (
        db.query(PromptVersion)
        .filter(PromptVersion.name == prompt_name, PromptVersion.is_active == True)  # noqa: E712
        .order_by(desc(PromptVersion.version))
        .first()
    )
    if prompt is None:
        return None, None
    rendered = prompt.template
    for k, v in (variables or {}).items():
        rendered = rendered.replace(f"{{{{{k}}}}}", str(v))
    return rendered, prompt.version


def compute_observability_summary(db: Session, limit_recent: int = 2000) -> dict[str, Any]:
    traces = (
        db.query(Trace)
        .filter(Trace.is_shadow == False)  # noqa: E712
        .order_by(desc(Trace.created_at))
        .limit(limit_recent)
        .all()
    )
    total = len(traces)
    if total == 0:
        return {
            "total_requests": 0,
            "error_rate_pct": 0.0,
            "cache_hit_rate_pct": 0.0,
            "fallback_rate_pct": 0.0,
            "pii_redacted_count": 0,
            "p50_latency_ms": 0.0,
            "p95_latency_ms": 0.0,
            "p50_overhead_ms": 0.0,
            "p95_overhead_ms": 0.0,
            "total_spend_inr": 0.0,
            "total_tokens": 0,
            "spend_by_team": [],
            "requests_by_provider": {},
            "ab_metrics": {},
        }

    latencies = [t.latency_ms for t in traces if t.latency_ms >= 0]
    overheads = [t.gateway_overhead_ms for t in traces if t.gateway_overhead_ms >= 0]
    errors = sum(1 for t in traces if t.status_code >= 400)
    cache_hits = sum(1 for t in traces if t.cache_hit)
    fallbacks = sum(1 for t in traces if t.fallback_used)
    pii_count = sum(1 for t in traces if t.pii_redacted)
    total_spend = sum(t.cost_inr for t in traces)
    total_tokens = sum(t.total_tokens for t in traces)

    by_team: dict[str, dict[str, Any]] = {}
    by_provider: dict[str, int] = {}
    ab_stats: dict[str, dict[str, Any]] = {}

    for t in traces:
        tk = t.team_name or t.team_id or "unknown"
        if tk not in by_team:
            by_team[tk] = {"team": tk, "spend_inr": 0.0, "tokens": 0, "requests": 0, "errors": 0}
        by_team[tk]["spend_inr"] = round(by_team[tk]["spend_inr"] + t.cost_inr, 6)
        by_team[tk]["tokens"] += t.total_tokens
        by_team[tk]["requests"] += 1
        if t.status_code >= 400:
            by_team[tk]["errors"] += 1

        if t.provider:
            by_provider[t.provider] = by_provider.get(t.provider, 0) + 1

        if t.ab_variant:
            v = ab_stats.setdefault(t.ab_variant, {"requests": 0, "avg_latency_ms": 0.0, "total_cost_inr": 0.0, "_lat_sum": 0.0})
            v["requests"] += 1
            v["_lat_sum"] += t.latency_ms
            v["total_cost_inr"] = round(v["total_cost_inr"] + t.cost_inr, 6)

    for v in ab_stats.values():
        v["avg_latency_ms"] = round(v["_lat_sum"] / max(1, v["requests"]), 2)
        del v["_lat_sum"]

    return {
        "total_requests": total,
        "error_rate_pct": round((errors / total) * 100.0, 2),
        "cache_hit_rate_pct": round((cache_hits / total) * 100.0, 2),
        "fallback_rate_pct": round((fallbacks / total) * 100.0, 2),
        "pii_redacted_count": pii_count,
        "p50_latency_ms": round(float(np.percentile(latencies, 50)), 2) if latencies else 0.0,
        "p95_latency_ms": round(float(np.percentile(latencies, 95)), 2) if latencies else 0.0,
        "p50_overhead_ms": round(float(np.percentile(overheads, 50)), 2) if overheads else 0.0,
        "p95_overhead_ms": round(float(np.percentile(overheads, 95)), 2) if overheads else 0.0,
        "total_spend_inr": round(total_spend, 6),
        "total_tokens": total_tokens,
        "spend_by_team": sorted(by_team.values(), key=lambda x: x["spend_inr"], reverse=True),
        "requests_by_provider": by_provider,
        "ab_metrics": ab_stats,
    }


def serialize_team(team: Team) -> dict[str, Any]:
    return {
        "id": team.id,
        "name": team.name,
        "rpm": team.rpm,
        "budget_inr": team.budget_inr,
        "budget_tokens": team.budget_tokens,
        "spent_inr": round(team.spent_inr, 6),
        "spent_tokens": team.spent_tokens,
        "routing_policy": team.routing_policy,
        "blocked_topics": team.blocked_topics,
        "cache_enabled": team.cache_enabled,
        "cache_threshold": team.cache_threshold,
        "cache_ttl_seconds": team.cache_ttl_seconds,
        "ab_enabled": team.ab_enabled,
        "ab_split_ratio": team.ab_split_ratio,
        "ab_candidate_provider": team.ab_candidate_provider,
        "created_at": team.created_at.isoformat() if team.created_at else None,
    }


def serialize_trace(t: Trace) -> dict[str, Any]:
    try:
        pii_types = json.loads(t.pii_types_json or "[]")
    except json.JSONDecodeError:
        pii_types = []
    return {
        "id": t.id,
        "request_id": t.request_id,
        "team_id": t.team_id,
        "team_name": t.team_name,
        "requested_model": t.requested_model,
        "resolved_model": t.resolved_model,
        "provider": t.provider,
        "routing_policy": t.routing_policy,
        "fallback_used": t.fallback_used,
        "fallback_from": t.fallback_from,
        "retry_count": t.retry_count,
        "cache_hit": t.cache_hit,
        "cache_similarity": t.cache_similarity,
        "pii_redacted": t.pii_redacted,
        "pii_types": pii_types,
        "blocked_topic": t.blocked_topic,
        "schema_repaired": t.schema_repaired,
        "prompt_name": t.prompt_name,
        "prompt_version": t.prompt_version,
        "prompt_tokens": t.prompt_tokens,
        "completion_tokens": t.completion_tokens,
        "total_tokens": t.total_tokens,
        "cost_inr": round(t.cost_inr, 6),
        "latency_ms": round(t.latency_ms, 2),
        "gateway_overhead_ms": round(t.gateway_overhead_ms, 2),
        "status_code": t.status_code,
        "error_message": t.error_message,
        "is_stream": t.is_stream,
        "is_shadow": t.is_shadow,
        "ab_variant": t.ab_variant,
        "request_preview": t.request_preview,
        "response_preview": t.response_preview,
        "created_at": t.created_at.isoformat() if t.created_at else None,
    }
