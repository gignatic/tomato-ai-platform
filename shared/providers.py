from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import dataclass
from typing import Any, AsyncIterator

import httpx

from shared.config import get_settings


@dataclass(frozen=True)
class ProviderModelSpec:
    provider: str
    model: str
    base_url: str
    input_usd_per_1k: float
    output_usd_per_1k: float
    avg_latency_ms: float
    quality_score: float  # 0-100 relative quality score


def get_model_catalog() -> list[ProviderModelSpec]:
    s = get_settings()
    return [
        ProviderModelSpec(
            provider="groq",
            model=s.groq_default_model,
            base_url="https://api.groq.com/openai/v1/chat/completions",
            input_usd_per_1k=0.00005,
            output_usd_per_1k=0.00008,
            avg_latency_ms=220.0,
            quality_score=76.0,
        ),
        ProviderModelSpec(
            provider="groq",
            model=s.groq_quality_model,
            base_url="https://api.groq.com/openai/v1/chat/completions",
            input_usd_per_1k=0.00059,
            output_usd_per_1k=0.00079,
            avg_latency_ms=420.0,
            quality_score=91.0,
        ),
        ProviderModelSpec(
            provider="gemini",
            model=s.gemini_default_model,
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
            input_usd_per_1k=0.00010,
            output_usd_per_1k=0.00040,
            avg_latency_ms=520.0,
            quality_score=86.0,
        ),
        ProviderModelSpec(
            provider="gemini",
            model=s.gemini_quality_model,
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
            input_usd_per_1k=0.00125,
            output_usd_per_1k=0.00500,
            avg_latency_ms=950.0,
            quality_score=95.0,
        ),
        ProviderModelSpec(
            provider="openai",
            model=s.openai_default_model,
            base_url="https://api.openai.com/v1/chat/completions",
            input_usd_per_1k=0.00015,
            output_usd_per_1k=0.00060,
            avg_latency_ms=650.0,
            quality_score=88.0,
        ),
        ProviderModelSpec(
            provider="openrouter",
            model="meta-llama/llama-3.1-8b-instruct",
            base_url="https://openrouter.ai/api/v1/chat/completions",
            input_usd_per_1k=0.00006,
            output_usd_per_1k=0.00006,
            avg_latency_ms=580.0,
            quality_score=77.0,
        ),
    ]


def get_api_key_for_provider(provider: str) -> str:
    s = get_settings()
    return {
        "groq": s.groq_api_key,
        "gemini": s.gemini_api_key,
        "openai": s.openai_api_key,
        "openrouter": s.openrouter_api_key,
    }.get(provider, "")


def compute_cost_inr(provider: str, model: str, prompt_tokens: int, completion_tokens: int) -> float:
    s = get_settings()
    catalog = get_model_catalog()
    spec = next((c for c in catalog if c.provider == provider and c.model == model), None)
    if spec is None:
        spec = next((c for c in catalog if c.provider == provider), None)
    if spec is None:
        return 0.0
    usd = (prompt_tokens / 1000.0) * spec.input_usd_per_1k + (completion_tokens / 1000.0) * spec.output_usd_per_1k
    return round(usd * s.usd_to_inr, 6)


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, len(text) // 4)


class ProviderError(Exception):
    def __init__(self, provider: str, status_code: int, message: str) -> None:
        super().__init__(f"[{provider}] HTTP {status_code}: {message}")
        self.provider = provider
        self.status_code = status_code
        self.message = message


def _build_mock_response(payload: dict[str, Any], spec: ProviderModelSpec) -> dict[str, Any]:
    """Deterministic OpenAI-compatible mock response for local tests without external API keys."""
    messages = payload.get("messages", [])
    last_user = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            last_user = str(m.get("content", ""))
            break

    tools = payload.get("tools") or []
    response_format = payload.get("response_format") or {}
    prompt_text = " ".join(str(m.get("content", "")) for m in messages)
    prompt_tokens = estimate_tokens(prompt_text)

    # Check if caller requested a tool call and no tool result yet
    has_tool_result = any(m.get("role") == "tool" for m in messages)
    if tools and not has_tool_result and any(
        kw in last_user.lower() for kw in ("order", "refund", "ord-", "status")
    ):
        first_tool = tools[0].get("function", {})
        tool_name = first_tool.get("name", "get_order")
        order_id = "ORD-1001"
        import re

        match = re.search(r"ORD-\d+", last_user.upper())
        if match:
            order_id = match.group(0)
        args = {"order_id": order_id}
        if tool_name == "issue_refund":
            args["reason"] = "customer request"
        return {
            "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": spec.model,
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": f"call_{uuid.uuid4().hex[:10]}",
                                "type": "function",
                                "function": {"name": tool_name, "arguments": json.dumps(args)},
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": 18,
                "total_tokens": prompt_tokens + 18,
            },
        }

    # JSON schema output handling (demonstrate repair retry if prompt asks to simulate bad json once)
    if response_format.get("type") == "json_schema":
        schema = (response_format.get("json_schema") or {}).get("schema", {})
        if "Respond ONLY with valid JSON conforming strictly" in last_user:
            obj: dict[str, Any] = {}
            props = schema.get("properties", {})
            for k, v in props.items():
                t = v.get("type", "string")
                if t == "integer":
                    obj[k] = 1
                elif t == "number":
                    obj[k] = 1.0
                elif t == "boolean":
                    obj[k] = True
                elif t == "array":
                    obj[k] = []
                else:
                    obj[k] = "ok"
            content = json.dumps(obj)
        elif "simulate_invalid_json" in prompt_text.lower():
            content = "not valid json {"
        else:
            obj = {}
            props = schema.get("properties", {})
            for k, v in props.items():
                t = v.get("type", "string")
                if t == "integer":
                    obj[k] = 42
                elif t == "number":
                    obj[k] = 199.0
                elif t == "boolean":
                    obj[k] = True
                elif t == "array":
                    obj[k] = []
                else:
                    obj[k] = f"resolved by {spec.provider}"
            content = json.dumps(obj)
    elif has_tool_result:
        content = f"Your Tomato order request has been processed via {spec.provider} ({spec.model})."
    else:
        content = f"[Tomato AI Gateway · {spec.provider}/{spec.model}] Response to: {last_user[:160]}"

    completion_tokens = estimate_tokens(content)
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": spec.model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def _clean_outbound_payload(payload: dict[str, Any], model: str, stream: bool) -> dict[str, Any]:
    allowed = {
        "messages",
        "temperature",
        "max_tokens",
        "top_p",
        "stop",
        "tools",
        "tool_choice",
        "response_format",
    }
    clean = {k: v for k, v in payload.items() if k in allowed and v is not None}
    clean["model"] = model
    clean["stream"] = stream
    if stream:
        clean["stream_options"] = {"include_usage": True}
    return clean


async def call_provider_non_stream(
    spec: ProviderModelSpec,
    payload: dict[str, Any],
    timeout_s: float = 25.0,
) -> dict[str, Any]:
    s = get_settings()
    if s.use_mock_providers:
        await asyncio.sleep(0.002)
        return _build_mock_response(payload, spec)

    api_key = get_api_key_for_provider(spec.provider)
    if not api_key:
        raise ProviderError(spec.provider, 503, f"API key missing for provider {spec.provider}")

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    outbound = _clean_outbound_payload(payload, spec.model, stream=False)

    async with httpx.AsyncClient(timeout=timeout_s) as client:
        try:
            resp = await client.post(spec.base_url, headers=headers, json=outbound)
        except httpx.TimeoutException as exc:
            raise ProviderError(spec.provider, 504, f"Timeout: {exc}") from exc
        except httpx.RequestError as exc:
            raise ProviderError(spec.provider, 502, f"Network error: {exc}") from exc

    if resp.status_code >= 400:
        raise ProviderError(spec.provider, resp.status_code, resp.text[:400])
    return resp.json()


async def call_provider_stream(
    spec: ProviderModelSpec,
    payload: dict[str, Any],
    timeout_s: float = 25.0,
) -> AsyncIterator[str]:
    """Yield raw OpenAI-compatible SSE lines (`data: {...}\n\n`)."""
    s = get_settings()
    if s.use_mock_providers:
        mock = _build_mock_response(payload, spec)
        choice = mock["choices"][0]
        msg = choice["message"]
        cid = mock["id"]
        created = mock["created"]

        if msg.get("tool_calls"):
            chunk = {
                "id": cid,
                "object": "chat.completion.chunk",
                "created": created,
                "model": spec.model,
                "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": msg["tool_calls"]}, "finish_reason": None}],
            }
            yield f"data: {json.dumps(chunk)}\n\n"
        else:
            words = (msg.get("content") or "").split(" ")
            for i, word in enumerate(words):
                piece = word if i == 0 else " " + word
                chunk = {
                    "id": cid,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": spec.model,
                    "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}],
                }
                yield f"data: {json.dumps(chunk)}\n\n"
                await asyncio.sleep(0.001)

        final_chunk = {
            "id": cid,
            "object": "chat.completion.chunk",
            "created": created,
            "model": spec.model,
            "choices": [{"index": 0, "delta": {}, "finish_reason": choice["finish_reason"]}],
            "usage": mock["usage"],
        }
        yield f"data: {json.dumps(final_chunk)}\n\n"
        yield "data: [DONE]\n\n"
        return

    api_key = get_api_key_for_provider(spec.provider)
    if not api_key:
        raise ProviderError(spec.provider, 503, f"API key missing for provider {spec.provider}")

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    outbound = _clean_outbound_payload(payload, spec.model, stream=True)

    async with httpx.AsyncClient(timeout=timeout_s) as client:
        try:
            async with client.stream("POST", spec.base_url, headers=headers, json=outbound) as resp:
                if resp.status_code >= 400:
                    body = await resp.aread()
                    raise ProviderError(spec.provider, resp.status_code, body.decode("utf-8", errors="ignore")[:400])
                async for line in resp.aiter_lines():
                    if line:
                        yield f"{line}\n\n"
        except httpx.TimeoutException as exc:
            raise ProviderError(spec.provider, 504, f"Timeout: {exc}") from exc
        except httpx.RequestError as exc:
            raise ProviderError(spec.provider, 502, f"Network error: {exc}") from exc
