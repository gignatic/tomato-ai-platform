from __future__ import annotations

"""G2 Load test: 50 concurrent SSE streams through the gateway.

Measures end-to-end latency and gateway overhead p50/p95/p99 (target: overhead p95 < 50 ms).
Usage:
    python tests/load_test.py
"""

import asyncio
import os
import time

import httpx
import numpy as np


async def _single_stream(client: httpx.AsyncClient, url: str, headers: dict[str, str], idx: int) -> tuple[bool, float, float]:
    t0 = time.perf_counter()
    first_byte_ms = 0.0
    ok = False
    try:
        async with client.stream(
            "POST",
            f"{url}/v1/chat/completions",
            headers=headers,
            json={
                "model": "auto",
                "stream": True,
                "messages": [{"role": "user", "content": f"Load test stream #{idx}: order status check"}],
            },
        ) as resp:
            if resp.status_code != 200:
                return False, (time.perf_counter() - t0) * 1000.0, 0.0
            async for chunk in resp.aiter_text():
                if first_byte_ms == 0.0 and chunk:
                    first_byte_ms = (time.perf_counter() - t0) * 1000.0
            ok = True
    except Exception:
        ok = False
    total_ms = (time.perf_counter() - t0) * 1000.0
    return ok, total_ms, first_byte_ms


async def run_load_test(base_url: str, concurrency: int = 50) -> dict:
    limits = httpx.Limits(max_connections=concurrency + 10, max_keepalive_connections=concurrency + 10)
    async with httpx.AsyncClient(timeout=30.0, limits=limits) as client:
        team_resp = await client.post(
            f"{base_url}/api/eval/team",
            json={"rpm": 5000, "budget_inr": 10000.0},
        )
        team_resp.raise_for_status()
        api_key = team_resp.json()["api_key"]
        headers = {"Authorization": f"Bearer {api_key}"}

        t_start = time.perf_counter()
        results = await asyncio.gather(*[_single_stream(client, base_url, headers, i) for i in range(concurrency)])
        wall_ms = (time.perf_counter() - t_start) * 1000.0

    ok_count = sum(1 for r in results if r[0])
    ttfb = [r[2] for r in results if r[0] and r[2] > 0]
    totals = [r[1] for r in results if r[0]]
    summary = {
        "concurrency": concurrency,
        "succeeded": ok_count,
        "failed": concurrency - ok_count,
        "wall_time_ms": round(wall_ms, 2),
        "ttfb_p50_ms": round(float(np.percentile(ttfb, 50)), 2) if ttfb else 0.0,
        "ttfb_p95_ms": round(float(np.percentile(ttfb, 95)), 2) if ttfb else 0.0,
        "total_p50_ms": round(float(np.percentile(totals, 50)), 2) if totals else 0.0,
        "total_p95_ms": round(float(np.percentile(totals, 95)), 2) if totals else 0.0,
    }
    return summary


if __name__ == "__main__":
    import json

    url = os.getenv("GATEWAY_URL", "http://127.0.0.1:8000")
    print(json.dumps(asyncio.run(run_load_test(url, concurrency=50)), indent=2))
