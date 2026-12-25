from __future__ import annotations

import os
import tempfile

os.environ["USE_MOCK_PROVIDERS"] = "true"
os.environ["ENABLE_EVAL_HOOKS"] = "true"
_tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp_db.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp_db.name}"

from fastapi.testclient import TestClient

from services.gateway.main import app
from shared.config import get_settings
from shared.db import get_session_factory, init_db
from shared.semantic_cache import lookup_semantic_cache, store_semantic_cache

get_settings.cache_clear()


def test_semantic_cache_team_isolation():
    init_db()
    db = get_session_factory()()
    try:
        store_semantic_cache(
            db,
            team_id="team_alpha",
            query_text="user: Where is my refund for order ORD-1001?",
            response_payload={"choices": [{"message": {"content": "secret alpha answer"}}]},
            model="test-model",
            provider="groq",
            ttl_seconds=3600,
        )
        # Same team gets HIT
        hit, score, _ = lookup_semantic_cache(
            db, team_id="team_alpha", query_text="user: Where is my refund for order ORD-1001?", threshold=0.85
        )
        assert hit is not None
        assert score >= 0.99

        # Different team MUST get MISS (strict isolation!)
        miss, _s2, _ = lookup_semantic_cache(
            db, team_id="team_beta", query_text="user: Where is my refund for order ORD-1001?", threshold=0.50
        )
        assert miss is None
    finally:
        db.close()


def test_required_contract_end_to_end():
    with TestClient(app) as client:
        # 1. GET /api/eval/providers
        p_resp = client.get("/api/eval/providers")
        assert p_resp.status_code == 200
        providers = p_resp.json()["providers"]
        assert len(providers) >= 2
        assert "groq" in providers and "gemini" in providers

        # 2. POST /api/eval/team
        t_resp = client.post(
            "/api/eval/team",
            json={"rpm": 20, "budget_inr": 100.0, "blocked_topics": ["politics"]},
        )
        assert t_resp.status_code == 200
        api_key = t_resp.json()["api_key"]
        headers = {"Authorization": f"Bearer {api_key}"}

        # 3. POST /v1/chat/completions (unknown model "auto" -> routes by policy)
        r1 = client.post(
            "/v1/chat/completions",
            headers=headers,
            json={"model": "auto", "messages": [{"role": "user", "content": "Hello Tomato gateway"}]},
        )
        assert r1.status_code == 200
        assert r1.headers.get("X-Tomato-Cache") == "MISS"
        first_provider = r1.headers.get("X-Tomato-Provider")
        assert first_provider in providers

        # 4. Semantic cache HIT on repeated identical query
        r2 = client.post(
            "/v1/chat/completions",
            headers=headers,
            json={"model": "auto", "messages": [{"role": "user", "content": "Hello Tomato gateway"}]},
        )
        assert r2.status_code == 200
        assert r2.headers.get("X-Tomato-Cache") == "HIT"

        # 5. Chaos hook MUST succeed via automatic fallback
        chaos_headers = {**headers, "X-Tomato-Chaos": f"fail-provider={first_provider}"}
        r3 = client.post(
            "/v1/chat/completions",
            headers=chaos_headers,
            json={"model": "auto", "messages": [{"role": "user", "content": "Chaos resilience test"}]},
        )
        assert r3.status_code == 200
        assert r3.headers.get("X-Tomato-Fallback") == "true"
        assert r3.headers.get("X-Tomato-Provider") != first_provider

        # 6. Streaming SSE support
        r_stream = client.post(
            "/v1/chat/completions",
            headers=headers,
            json={
                "model": "auto",
                "stream": True,
                "messages": [{"role": "user", "content": "Stream test message"}],
            },
        )
        assert r_stream.status_code == 200
        assert "data: [DONE]" in r_stream.text

        # 7. Tool call support
        r_tool = client.post(
            "/v1/chat/completions",
            headers=headers,
            json={
                "model": "auto",
                "messages": [{"role": "user", "content": "Check status of order ORD-1001"}],
                "tools": [
                    {
                        "type": "function",
                        "function": {
                            "name": "get_order",
                            "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}}},
                        },
                    }
                ],
            },
        )
        assert r_tool.status_code == 200
        msg = r_tool.json()["choices"][0]["message"]
        assert msg.get("tool_calls") and msg["tool_calls"][0]["function"]["name"] == "get_order"

        # 8. Blocked topic guardrail
        r_blocked = client.post(
            "/v1/chat/completions",
            headers=headers,
            json={"model": "auto", "messages": [{"role": "user", "content": "Let us discuss politics"}]},
        )
        assert r_blocked.status_code == 400

        # 9. PII redaction header
        r_pii = client.post(
            "/v1/chat/completions",
            headers=headers,
            json={"model": "auto", "messages": [{"role": "user", "content": "My phone is 9876543210"}]},
        )
        assert r_pii.status_code == 200
        assert r_pii.headers.get("X-Tomato-PII-Redacted") == "true"

        # 10. JSON schema repair retry
        r_json = client.post(
            "/v1/chat/completions",
            headers=headers,
            json={
                "model": "auto",
                "messages": [{"role": "user", "content": "simulate_invalid_json please"}],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "refund_decision",
                        "schema": {
                            "type": "object",
                            "properties": {"status": {"type": "string"}},
                            "required": ["status"],
                        },
                    },
                },
            },
        )
        assert r_json.status_code == 200
        import json as _json

        parsed = _json.loads(r_json.json()["choices"][0]["message"]["content"])
        assert "status" in parsed

        # 11. Tight RPM enforcement returns 429
        rpm_team = client.post("/api/eval/team", json={"rpm": 2, "budget_inr": 50.0}).json()
        rh = {"Authorization": f"Bearer {rpm_team['api_key']}"}
        assert client.post("/v1/chat/completions", headers=rh, json={"model": "auto", "messages": [{"role": "user", "content": "req 1"}]}).status_code == 200
        assert client.post("/v1/chat/completions", headers=rh, json={"model": "auto", "messages": [{"role": "user", "content": "req 2"}]}).status_code == 200
        assert client.post("/v1/chat/completions", headers=rh, json={"model": "auto", "messages": [{"role": "user", "content": "req 3"}]}).status_code == 429
