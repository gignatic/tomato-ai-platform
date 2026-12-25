from __future__ import annotations

import json
import time
from typing import Any

from shared.db import EvalDataset, EvalRun, PromptVersion, get_session_factory, utcnow
from shared.providers import call_provider_non_stream, compute_cost_inr, get_model_catalog


def _score_keyword_accuracy(response_text: str, expected_keywords: list[str]) -> float:
    if not expected_keywords:
        return 1.0
    lower = (response_text or "").lower()
    hits = sum(1 for kw in expected_keywords if kw.lower() in lower)
    return round(hits / len(expected_keywords), 4)


def _render_template(template: str, variables: dict[str, Any]) -> str:
    out = template
    for k, v in variables.items():
        out = out.replace(f"{{{{{k}}}}}", str(v))
    return out


async def execute_eval_run(run_id: str) -> dict[str, Any]:
    """Compare prompt v1 vs v2 across 2 models on accuracy, latency, and cost."""
    db = get_session_factory()()
    try:
        run = db.query(EvalRun).filter(EvalRun.id == run_id).first()
        if not run:
            return {"error": "Eval run not found"}

        run.status = "running"
        db.commit()

        dataset = db.query(EvalDataset).filter(EvalDataset.id == run.dataset_id).first()
        p1 = (
            db.query(PromptVersion)
            .filter(PromptVersion.name == run.prompt_name, PromptVersion.version == run.prompt_v1)
            .first()
        )
        p2 = (
            db.query(PromptVersion)
            .filter(PromptVersion.name == run.prompt_name, PromptVersion.version == run.prompt_v2)
            .first()
        )
        if not dataset or not p1 or not p2:
            run.status = "failed"
            run.results_json = json.dumps({"error": "Missing dataset or prompt versions"})
            db.commit()
            return {"error": "Missing dataset or prompt versions"}

        items: list[dict[str, Any]] = json.loads(dataset.items_json or "[]")
        model_names: list[str] = json.loads(run.models_json or "[]")
        catalog = get_model_catalog()
        specs = [next((c for c in catalog if c.model == m), None) for m in model_names]
        specs = [s for s in specs if s is not None]

        matrix: list[dict[str, Any]] = []
        for pv in (p1, p2):
            for spec in specs:
                accuracies: list[float] = []
                latencies: list[float] = []
                total_cost = 0.0
                samples: list[dict[str, Any]] = []

                for item in items:
                    rendered = _render_template(pv.template, item.get("input", {}))
                    t0 = time.perf_counter()
                    try:
                        resp = await call_provider_non_stream(
                            spec,
                            {"messages": [{"role": "user", "content": rendered}], "temperature": 0.2},
                            timeout_s=20.0,
                        )
                        content = str(((resp.get("choices") or [{}])[0].get("message") or {}).get("content", ""))
                        usage = resp.get("usage") or {}
                        cost = compute_cost_inr(
                            spec.provider,
                            spec.model,
                            int(usage.get("prompt_tokens", 0)),
                            int(usage.get("completion_tokens", 0)),
                        )
                    except Exception as exc:
                        content = f"ERROR: {exc}"
                        cost = 0.0
                    lat_ms = (time.perf_counter() - t0) * 1000.0
                    acc = _score_keyword_accuracy(content, item.get("expected_keywords", []))
                    accuracies.append(acc)
                    latencies.append(lat_ms)
                    total_cost += cost
                    samples.append(
                        {
                            "input": item.get("input", {}),
                            "accuracy": acc,
                            "latency_ms": round(lat_ms, 2),
                            "output_preview": content[:160],
                        }
                    )

                matrix.append(
                    {
                        "prompt_version": f"v{pv.version}",
                        "provider": spec.provider,
                        "model": spec.model,
                        "avg_accuracy": round(sum(accuracies) / max(1, len(accuracies)), 4),
                        "avg_latency_ms": round(sum(latencies) / max(1, len(latencies)), 2),
                        "total_cost_inr": round(total_cost, 6),
                        "samples": samples,
                    }
                )

        best = max(matrix, key=lambda r: (r["avg_accuracy"], -r["total_cost_inr"])) if matrix else None
        results = {
            "prompt_name": run.prompt_name,
            "comparisons": matrix,
            "winner": best,
        }
        run.status = "completed"
        run.results_json = json.dumps(results)
        run.completed_at = utcnow()
        db.commit()
        return results
    finally:
        db.close()
