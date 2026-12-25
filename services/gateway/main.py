from __future__ import annotations

import asyncio
import json
import random
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.orm import Session

from services.control_plane.routes import api_router, eval_router
from shared.config import get_settings
from shared.db import get_db, get_session_factory, init_db, new_id
from shared.guardrails import (
    build_schema_repair_messages,
    check_blocked_topics,
    extract_json_schema,
    redact_messages,
    validate_json_output,
)
from shared.providers import (
    ProviderError,
    ProviderModelSpec,
    call_provider_non_stream,
    call_provider_stream,
    compute_cost_inr,
    estimate_tokens,
    get_model_catalog,
)
from shared.redis_client import get_state_backend
from shared.routing import (
    get_circuit_breaker,
    parse_chaos_fail_provider,
    select_candidate_specs,
)
from shared.seed import seed_database
from shared.semantic_cache import extract_cache_key_text, lookup_semantic_cache, store_semantic_cache
from shared.store import (
    record_team_usage,
    render_active_prompt,
    resolve_team_by_api_key,
    write_trace,
)

_trace_worker_task: asyncio.Task[None] | None = None


async def _embedded_trace_consumer() -> None:
    """In-process async trace consumer draining Redis Stream / queue into Postgres/SQLite.

    Never runs on the request hot path. Keeps single-process deployments self-contained,
    while dedicated `services/trace-worker/worker.py` can scale independently.
    """
    backend = get_state_backend()
    while True:
        try:
            batch = await backend.dequeue_traces(max_items=50, timeout_ms=400)
            if batch:
                db = get_session_factory()()
                try:
                    for item in batch:
                        write_trace(db, item)
                finally:
                    db.close()
        except asyncio.CancelledError:
            break
        except Exception:
            await asyncio.sleep(0.25)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _trace_worker_task
    init_db()
    db = get_session_factory()()
    try:
        seed_database(db)
    finally:
        db.close()
    backend = get_state_backend()
    await backend.connect()
    _trace_worker_task = asyncio.create_task(_embedded_trace_consumer())
    yield
    if _trace_worker_task:
        _trace_worker_task.cancel()
        try:
            await _trace_worker_task
        except asyncio.CancelledError:
            pass
    await backend.close()


app = FastAPI(title="Tomato AI Platform — Gateway", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount required eval hooks + control-plane routes so a single deployed URL works end-to-end
app.include_router(eval_router)
app.include_router(api_router)


def _extract_bearer_token(authorization: str | None) -> str:
    if not authorization:
        return ""
    parts = authorization.strip().split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return ""


async def _fire_shadow_request(
    shadow_spec: ProviderModelSpec,
    payload: dict[str, Any],
    team_id: str,
    team_name: str,
    api_key_id: str,
    request_id: str,
) -> None:
    start = time.perf_counter()
    status_code = 200
    error_msg = None
    prompt_tokens = 0
    completion_tokens = 0
    cost_inr = 0.0
    try:
        resp = await call_provider_non_stream(shadow_spec, {**payload, "stream": False}, timeout_s=15.0)
        usage = resp.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens", 0))
        completion_tokens = int(usage.get("completion_tokens", 0))
        cost_inr = compute_cost_inr(shadow_spec.provider, shadow_spec.model, prompt_tokens, completion_tokens)
    except Exception as exc:
        status_code = 502
        error_msg = str(exc)[:200]
    latency_ms = (time.perf_counter() - start) * 1000.0
    await get_state_backend().enqueue_trace(
        {
            "request_id": f"{request_id}-shadow",
            "team_id": team_id,
            "team_name": team_name,
            "api_key_id": api_key_id,
            "requested_model": payload.get("model", "auto"),
            "resolved_model": shadow_spec.model,
            "provider": shadow_spec.provider,
            "routing_policy": "shadow",
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
            "cost_inr": cost_inr,
            "latency_ms": latency_ms,
            "status_code": status_code,
            "error_message": error_msg,
            "is_shadow": True,
        }
    )


@app.get("/")
def root() -> dict[str, Any]:
    return {
        "service": "Tomato AI Platform Gateway",
        "status": "ok",
        "docs": "/docs",
        "health": "/health",
        "chat_endpoint": "POST /v1/chat/completions",
    }


@app.get("/health")
def health() -> dict[str, Any]:
    s = get_settings()
    return {
        "status": "ok",
        "service": "gateway",
        "providers": s.configured_providers(),
        "redis_connected": get_state_backend().using_redis,
        "mock_mode": s.use_mock_providers,
    }


@app.get("/v1/models")
def list_models() -> dict[str, Any]:
    enabled = set(get_settings().configured_providers())
    models = [
        {"id": "auto", "object": "model", "owned_by": "tomato-ai-gateway"},
    ]
    for spec in get_model_catalog():
        if spec.provider in enabled:
            models.append({"id": spec.model, "object": "model", "owned_by": spec.provider})
    return {"object": "list", "data": models}


@app.post("/v1/chat/completions")
async def chat_completions(
    request: Request,
    authorization: str | None = Header(default=None),
    x_tomato_chaos: str | None = Header(default=None, alias="X-Tomato-Chaos"),
    x_tomato_prompt_name: str | None = Header(default=None, alias="X-Tomato-Prompt-Name"),
    db: Session = Depends(get_db),
):
    req_start = time.perf_counter()
    request_id = new_id("req")
    backend = get_state_backend()
    settings = get_settings()

    # 1. Authenticate per-team API key
    raw_key = _extract_bearer_token(authorization)
    resolved = resolve_team_by_api_key(db, raw_key)
    if resolved is None:
        raise HTTPException(status_code=401, detail="Invalid or missing Bearer API key")
    team, api_key = resolved

    # 2. Enforce per-key RPM rate limit (sliding window)
    rpm_limit = api_key.rpm if api_key.rpm is not None else team.rpm
    allowed, _current_rpm, retry_after = await backend.check_and_increment_rpm(api_key.id, rpm_limit)
    if not allowed:
        await backend.enqueue_trace(
            {
                "request_id": request_id,
                "team_id": team.id,
                "team_name": team.name,
                "api_key_id": api_key.id,
                "status_code": 429,
                "error_message": f"Rate limit exceeded ({rpm_limit} RPM)",
                "latency_ms": (time.perf_counter() - req_start) * 1000.0,
            }
        )
        return JSONResponse(
            status_code=429,
            headers={"Retry-After": str(retry_after)},
            content={
                "error": {
                    "message": f"Rate limit exceeded: {rpm_limit} requests per minute.",
                    "type": "rate_limit_error",
                    "code": "rate_limit_exceeded",
                }
            },
        )

    # 3. Enforce per-team INR & token budget
    if team.spent_inr >= team.budget_inr or team.spent_tokens >= team.budget_tokens:
        await backend.enqueue_trace(
            {
                "request_id": request_id,
                "team_id": team.id,
                "team_name": team.name,
                "api_key_id": api_key.id,
                "status_code": 429,
                "error_message": "Team budget exhausted",
                "latency_ms": (time.perf_counter() - req_start) * 1000.0,
            }
        )
        return JSONResponse(
            status_code=429,
            content={
                "error": {
                    "message": f"Team budget exhausted (spent ₹{team.spent_inr:.4f} / ₹{team.budget_inr:.2f}).",
                    "type": "insufficient_quota",
                    "code": "budget_exceeded",
                }
            },
        )

    # 4. Parse request body
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON request body")

    messages = payload.get("messages")
    if not isinstance(messages, list) or not messages:
        raise HTTPException(status_code=400, detail="'messages' must be a non-empty list")

    requested_model = str(payload.get("model") or "auto")
    is_stream = bool(payload.get("stream", False))
    prompt_name = x_tomato_prompt_name or payload.get("prompt_name")
    prompt_version: int | None = None

    if prompt_name:
        rendered, prompt_version = render_active_prompt(db, prompt_name, payload.get("prompt_variables"))
        if rendered:
            messages = [{"role": "system", "content": rendered}] + messages

    # 5. Guardrails: blocked topics + English/Hindi PII redaction before provider & logs
    blocked_hit = check_blocked_topics(messages, team.blocked_topics)
    if blocked_hit:
        await backend.enqueue_trace(
            {
                "request_id": request_id,
                "team_id": team.id,
                "team_name": team.name,
                "api_key_id": api_key.id,
                "requested_model": requested_model,
                "blocked_topic": blocked_hit,
                "status_code": 400,
                "error_message": f"Blocked topic: {blocked_hit}",
                "latency_ms": (time.perf_counter() - req_start) * 1000.0,
            }
        )
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "message": f"Request blocked by team content policy (topic: {blocked_hit}).",
                    "type": "policy_violation",
                    "code": "blocked_topic",
                }
            },
        )

    sanitized_messages, pii_redacted, pii_types = redact_messages(messages)
    outbound_payload = {**payload, "messages": sanitized_messages}
    request_preview = extract_cache_key_text(sanitized_messages)[-280:]

    # 6. Semantic cache check (strictly per-team isolated; skip for tool-call or forced chaos requests)
    chaos_fail = parse_chaos_fail_provider(x_tomato_chaos)
    has_tools = bool(payload.get("tools"))
    cache_query = extract_cache_key_text(sanitized_messages)
    can_use_cache = (
        settings.cache_enabled
        and team.cache_enabled
        and not is_stream
        and not has_tools
        and not chaos_fail
    )

    best_similarity = 0.0
    if can_use_cache:
        cached_resp, best_similarity, _entry_id = lookup_semantic_cache(
            db,
            team_id=team.id,
            query_text=cache_query,
            threshold=team.cache_threshold,
        )
        if cached_resp is not None:
            latency_ms = (time.perf_counter() - req_start) * 1000.0
            await backend.incr_metric("cache_hits", 1)
            await backend.enqueue_trace(
                {
                    "request_id": request_id,
                    "team_id": team.id,
                    "team_name": team.name,
                    "api_key_id": api_key.id,
                    "requested_model": requested_model,
                    "resolved_model": cached_resp.get("model", ""),
                    "provider": "semantic_cache",
                    "routing_policy": team.routing_policy,
                    "cache_hit": True,
                    "cache_similarity": best_similarity,
                    "pii_redacted": pii_redacted,
                    "pii_types": pii_types,
                    "prompt_name": prompt_name,
                    "prompt_version": prompt_version,
                    "latency_ms": latency_ms,
                    "gateway_overhead_ms": latency_ms,
                    "status_code": 200,
                    "request_preview": request_preview,
                    "response_preview": str(
                        ((cached_resp.get("choices") or [{}])[0].get("message") or {}).get("content", "")
                    )[:250],
                }
            )
            return JSONResponse(
                content=cached_resp,
                headers={"X-Tomato-Cache": "HIT", "X-Tomato-Cache-Similarity": str(best_similarity)},
            )

    # 7. Routing policy + optional A/B routing + candidate fallback chain
    candidates = select_candidate_specs(
        requested_model=requested_model,
        policy=team.routing_policy,
        chaos_fail_provider=chaos_fail,
    )
    if not candidates:
        raise HTTPException(
            status_code=503,
            detail="No LLM providers configured. Set GROQ_API_KEY / GEMINI_API_KEY or USE_MOCK_PROVIDERS=true.",
        )

    ab_variant: str | None = None
    if team.ab_enabled and team.ab_candidate_provider and len(candidates) > 1:
        if random.random() < team.ab_split_ratio:
            cand = [c for c in candidates if c.provider == team.ab_candidate_provider]
            others = [c for c in candidates if c.provider != team.ab_candidate_provider]
            if cand:
                candidates = cand + others
                ab_variant = f"B:{team.ab_candidate_provider}"
        else:
            ab_variant = f"A:{candidates[0].provider}"

    cb = get_circuit_breaker()
    pre_provider_ms = (time.perf_counter() - req_start) * 1000.0

    # 8a. Streaming SSE hot path
    if is_stream:
        team_id_str = team.id
        team_name_str = team.name
        api_key_id_str = api_key.id
        team_policy_str = team.routing_policy
        # Release request-scoped DB session before starting long-lived SSE stream
        db.close()

        chosen_spec: ProviderModelSpec | None = None
        fallback_used = False
        fallback_from: str | None = None
        retry_count = 0

        async def _sse_generator() -> AsyncIterator[str]:
            nonlocal chosen_spec, fallback_used, fallback_from, retry_count
            provider_time_ms = 0.0
            total_prompt_tokens = estimate_tokens(cache_query)
            total_completion_tokens = 0
            collected_preview: list[str] = []
            last_error = ""
            succeeded = False

            for idx, spec in enumerate(candidates):
                if chaos_fail and spec.provider == chaos_fail:
                    fallback_used = True
                    fallback_from = spec.provider
                    last_error = f"Chaos injected failure for provider '{spec.provider}'"
                    continue
                if not cb.can_attempt(spec.provider):
                    fallback_used = True
                    fallback_from = fallback_from or spec.provider
                    last_error = f"Circuit breaker OPEN for '{spec.provider}'"
                    continue

                try:
                    p_start = time.perf_counter()
                    async for sse_line in call_provider_stream(
                        spec, outbound_payload, timeout_s=settings.provider_timeout_seconds
                    ):
                        if sse_line.startswith("data: ") and not sse_line.startswith("data: [DONE]"):
                            try:
                                chunk_obj = json.loads(sse_line[6:].strip())
                                usage = chunk_obj.get("usage")
                                if usage:
                                    total_prompt_tokens = int(usage.get("prompt_tokens", total_prompt_tokens))
                                    total_completion_tokens = int(usage.get("completion_tokens", total_completion_tokens))
                                delta = ((chunk_obj.get("choices") or [{}])[0].get("delta") or {})
                                if delta.get("content"):
                                    collected_preview.append(delta["content"])
                            except Exception:
                                pass
                        yield sse_line
                    provider_time_ms = (time.perf_counter() - p_start) * 1000.0
                    cb.record_success(spec.provider)
                    chosen_spec = spec
                    if idx > 0:
                        fallback_used = True
                    succeeded = True
                    break
                except ProviderError as exc:
                    print(f"[gateway] provider error (stream): {exc}", flush=True)
                    cb.record_failure(spec.provider)
                    last_error = str(exc)
                    fallback_used = True
                    fallback_from = fallback_from or spec.provider
                    retry_count += 1
                    continue

            total_ms = (time.perf_counter() - req_start) * 1000.0
            overhead_ms = max(0.0, total_ms - provider_time_ms)
            if not total_completion_tokens:
                total_completion_tokens = estimate_tokens("".join(collected_preview))
            total_tokens = total_prompt_tokens + total_completion_tokens
            cost_inr = (
                compute_cost_inr(chosen_spec.provider, chosen_spec.model, total_prompt_tokens, total_completion_tokens)
                if chosen_spec
                else 0.0
            )
            if succeeded and chosen_spec:
                wdb = get_session_factory()()
                try:
                    record_team_usage(wdb, team_id_str, total_tokens, cost_inr)
                finally:
                    wdb.close()
            else:
                err_payload = {"error": {"message": last_error or "All providers failed", "type": "provider_error"}}
                yield f"data: {json.dumps(err_payload)}\n\n"
                yield "data: [DONE]\n\n"

            await backend.enqueue_trace(
                {
                    "request_id": request_id,
                    "team_id": team_id_str,
                    "team_name": team_name_str,
                    "api_key_id": api_key_id_str,
                    "requested_model": requested_model,
                    "resolved_model": chosen_spec.model if chosen_spec else "",
                    "provider": chosen_spec.provider if chosen_spec else "",
                    "routing_policy": team_policy_str,
                    "fallback_used": fallback_used,
                    "fallback_from": fallback_from,
                    "retry_count": retry_count,
                    "pii_redacted": pii_redacted,
                    "pii_types": pii_types,
                    "prompt_name": prompt_name,
                    "prompt_version": prompt_version,
                    "prompt_tokens": total_prompt_tokens,
                    "completion_tokens": total_completion_tokens,
                    "total_tokens": total_tokens,
                    "cost_inr": cost_inr,
                    "latency_ms": total_ms,
                    "gateway_overhead_ms": round(min(overhead_ms, pre_provider_ms + 2.0), 2),
                    "status_code": 200 if succeeded else 502,
                    "error_message": None if succeeded else last_error,
                    "is_stream": True,
                    "ab_variant": ab_variant,
                    "request_preview": request_preview,
                    "response_preview": "".join(collected_preview)[:250],
                }
            )

        return StreamingResponse(
            _sse_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Tomato-Request-Id": request_id},
        )

    # 8b. Non-streaming path with retries, backoff, circuit breaker, fallback & JSON-schema repair
    response_json: dict[str, Any] | None = None
    chosen_spec = None
    fallback_used = False
    fallback_from = None
    retry_count = 0
    provider_ms = 0.0
    last_error = ""

    for idx, spec in enumerate(candidates):
        if chaos_fail and spec.provider == chaos_fail:
            fallback_used = True
            fallback_from = spec.provider
            last_error = f"Chaos injected failure for provider '{spec.provider}'"
            continue
        if not cb.can_attempt(spec.provider):
            fallback_used = True
            fallback_from = fallback_from or spec.provider
            last_error = f"Circuit breaker OPEN for '{spec.provider}'"
            continue

        for attempt in range(settings.max_retries_per_provider):
            try:
                p_start = time.perf_counter()
                response_json = await call_provider_non_stream(
                    spec, outbound_payload, timeout_s=settings.provider_timeout_seconds
                )
                provider_ms += (time.perf_counter() - p_start) * 1000.0
                cb.record_success(spec.provider)
                chosen_spec = spec
                if idx > 0:
                    fallback_used = True
                break
            except ProviderError as exc:
                print(f"[gateway] provider error (attempt {attempt + 1}): {exc}", flush=True)
                last_error = str(exc)
                retry_count += 1
                retryable = exc.status_code in (429, 500, 502, 503, 504)
                if not retryable or attempt == settings.max_retries_per_provider - 1:
                    cb.record_failure(spec.provider)
                    fallback_used = True
                    fallback_from = fallback_from or spec.provider
                    break
                await asyncio.sleep(settings.retry_backoff_base_seconds * (2 ** attempt))

        if response_json is not None:
            break

    if response_json is None or chosen_spec is None:
        latency_ms = (time.perf_counter() - req_start) * 1000.0
        await backend.enqueue_trace(
            {
                "request_id": request_id,
                "team_id": team.id,
                "team_name": team.name,
                "api_key_id": api_key.id,
                "requested_model": requested_model,
                "fallback_used": fallback_used,
                "fallback_from": fallback_from,
                "retry_count": retry_count,
                "pii_redacted": pii_redacted,
                "pii_types": pii_types,
                "latency_ms": latency_ms,
                "status_code": 502,
                "error_message": last_error or "All providers failed",
            }
        )
        raise HTTPException(status_code=502, detail=last_error or "All LLM providers failed")

    # 9. M5: JSON-schema output validation with ONE automatic repair retry
    schema_repaired = False
    schema = extract_json_schema(payload.get("response_format"))
    if schema is not None:
        msg_obj = ((response_json.get("choices") or [{}])[0].get("message") or {})
        raw_content = msg_obj.get("content") or ""
        valid, err_reason = validate_json_output(raw_content, schema)
        if not valid:
            repair_msgs = build_schema_repair_messages(
                sanitized_messages, raw_content, err_reason or "invalid json", schema
            )
            try:
                repair_resp = await call_provider_non_stream(
                    chosen_spec,
                    {**outbound_payload, "messages": repair_msgs},
                    timeout_s=settings.provider_timeout_seconds,
                )
                repaired_content = ((repair_resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                ok2, _ = validate_json_output(repaired_content, schema)
                if ok2:
                    response_json = repair_resp
                    schema_repaired = True
            except Exception:
                pass

    # 10. Usage accounting & semantic cache write
    usage = response_json.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens", estimate_tokens(cache_query)))
    resp_text = str(((response_json.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
    completion_tokens = int(usage.get("completion_tokens", estimate_tokens(resp_text)))
    total_tokens = int(usage.get("total_tokens", prompt_tokens + completion_tokens))
    cost_inr = compute_cost_inr(chosen_spec.provider, chosen_spec.model, prompt_tokens, completion_tokens)
    record_team_usage(db, team.id, total_tokens, cost_inr)

    if can_use_cache and not ((response_json.get("choices") or [{}])[0].get("message") or {}).get("tool_calls"):
        store_semantic_cache(
            db,
            team_id=team.id,
            query_text=cache_query,
            response_payload=response_json,
            model=chosen_spec.model,
            provider=chosen_spec.provider,
            ttl_seconds=team.cache_ttl_seconds,
        )

    # 11. G3: Optional shadow traffic (non-blocking background task)
    if settings.shadow_traffic_enabled and random.random() < settings.shadow_sample_rate:
        shadow_specs = [c for c in candidates if c.provider == settings.shadow_provider and c.provider != chosen_spec.provider]
        if shadow_specs:
            asyncio.create_task(
                _fire_shadow_request(shadow_specs[0], outbound_payload, team.id, team.name, api_key.id, request_id)
            )

    total_ms = (time.perf_counter() - req_start) * 1000.0
    overhead_ms = max(0.0, total_ms - provider_ms)

    await backend.enqueue_trace(
        {
            "request_id": request_id,
            "team_id": team.id,
            "team_name": team.name,
            "api_key_id": api_key.id,
            "requested_model": requested_model,
            "resolved_model": chosen_spec.model,
            "provider": chosen_spec.provider,
            "routing_policy": team.routing_policy,
            "fallback_used": fallback_used,
            "fallback_from": fallback_from,
            "retry_count": retry_count,
            "cache_hit": False,
            "cache_similarity": best_similarity,
            "pii_redacted": pii_redacted,
            "pii_types": pii_types,
            "schema_repaired": schema_repaired,
            "prompt_name": prompt_name,
            "prompt_version": prompt_version,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "cost_inr": cost_inr,
            "latency_ms": total_ms,
            "gateway_overhead_ms": round(overhead_ms, 2),
            "status_code": 200,
            "is_stream": False,
            "ab_variant": ab_variant,
            "request_preview": request_preview,
            "response_preview": resp_text[:250],
        }
    )

    return JSONResponse(
        content=response_json,
        headers={
            "X-Tomato-Request-Id": request_id,
            "X-Tomato-Provider": chosen_spec.provider,
            "X-Tomato-Cache": "MISS",
            "X-Tomato-Fallback": "true" if fallback_used else "false",
            "X-Tomato-PII-Redacted": "true" if pii_redacted else "false",
        },
    )
