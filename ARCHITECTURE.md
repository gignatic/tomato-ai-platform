# Tomato AI Platform — Architecture

## 1. System Architecture

```mermaid
flowchart LR
    Client["40 Product Teams / Refund Agent"] -->|"POST /v1/chat/completions\nAuthorization: Bearer <key>"| GW["Gateway (Data Plane)\nFastAPI + Async Streaming"]
    GW --> RL["Sliding-Window RPM & Budget\nRedis + DB"]
    GW --> GR["Guardrails\nEnglish + Hindi PII / Blocked Topics / Schema Repair"]
    GW --> SC["Semantic Cache\nTeam-Isolated Vector Similarity"]
    GW --> RT["Policy Router + Circuit Breaker\ncheapest / fastest / best_quality"]
    RT --> P1["Groq (openai/gpt-oss-20b)"]
    RT --> P2["Gemini (gemini-3.5-flash-lite)"]
    GW -.->|"Non-blocking XADD"| Q["Redis Streams\n(tomato:traces)"]
    Q -.-> TW["Async Trace Worker"]
    TW -.-> DB[("PostgreSQL + pgvector\n(Neon)")]
    CP["Control Plane API\n+ Admin UI (Vercel)"] --> DB
    ER["Eval Runner\n(v1 vs v2 across 2 models)"] --> DB
    MCP["MCP Server\n(Analytics Tools)"] --> DB
```

## 2. Services & Responsibilities

| Service | Path | Role |
|---|---|---|
| **Gateway (Data Plane)** | `services/gateway/main.py` | Hot path: OpenAI-compatible `/v1/chat/completions`, SSE streaming, tool calling, chaos hook (`X-Tomato-Chaos`), eval hooks (`/api/eval/*`). |
| **Control Plane API** | `services/control_plane/` | Teams, API keys, ₹/token budgets, routing policies, prompt registry & live promotion, eval triggers, observability metrics. |
| **Async Trace Worker** | `services/trace_worker/worker.py` | Drains `tomato:traces` from Redis Streams and batch-persists traces to Postgres. Never blocks a client request. |
| **Eval Runner** | `services/eval_runner/runner.py` | Runs prompt v1 vs v2 across 2 models on golden datasets measuring accuracy, latency, and ₹ cost. |
| **Refund Agent (M8)** | `services/refund_agent/agent.py` | Reference Tomato food-order refund agent with `get_order` and `issue_refund` tools talking exclusively through the Gateway. |
| **MCP Server (Bonus)** | `services/mcp_server/server.py` | Exposes live platform analytics (`top_spending_team`, `get_platform_metrics`, `get_recent_traces`). |
| **Admin UI (G1 + M7)** | `apps/admin-ui/` | React + Vite + Tailwind dashboard deployed on Vercel. |

## 3. Data Model

- **`teams`**: `id`, `name`, `rpm`, `budget_inr`, `budget_tokens`, `spent_inr`, `spent_tokens`, `routing_policy`, `blocked_topics_json`, `cache_enabled`, `cache_threshold`, `cache_ttl_seconds`, `ab_enabled`, `ab_split_ratio`, `ab_candidate_provider`.
- **`api_keys`**: `id`, `team_id` (FK), `key_hash` (SHA-256), `key_prefix`, `label`, `rpm` override, `is_active`.
- **`prompts`**: `id`, `name`, `version`, `template`, `variables_json`, `description`, `is_active` (live promote without redeploy).
- **`eval_datasets` / `eval_runs`**: golden test cases and comparison matrices (`v1` vs `v2` × 2 models).
- **`traces`**: `request_id`, `team_id`, `requested_model`, `resolved_model`, `provider`, `routing_policy`, `fallback_used`, `fallback_from`, `retry_count`, `cache_hit`, `cache_similarity`, `pii_redacted`, `pii_types_json`, `blocked_topic`, `schema_repaired`, token counts, `cost_inr`, `latency_ms`, `gateway_overhead_ms`, `status_code`, `is_stream`, `is_shadow`, `ab_variant`.
- **`semantic_cache_entries`**: `team_id` (strict isolation), `prompt_hash`, `normalized_query`, `embedding_json` (128-dim), `response_json`, `ttl_seconds`, `expires_at`, `hit_count`.
- **`orders`**: mock Tomato orders DB for the M8 refund-resolution agent (`ORD-1001` .. `ORD-1004`).

## 4. Key Engineering Flows

- **Where the hot path ends:** Immediately after sending/streaming the LLM response (or semantic cache HIT) and issuing a non-blocking `XADD` / `put_nowait` onto the trace queue (`tomato:traces`). Trace DB writes, shadow requests, and eval runs never block user latency.
- **Circuit Breaker (`CLOSED -> OPEN -> HALF_OPEN`):** Opens after `CB_FAILURE_THRESHOLD` (3) consecutive failures (429/5xx/timeout) so failing providers are skipped with 0 ms wait. After `CB_RECOVERY_TIMEOUT_SECONDS` (30s), transitions to `HALF_OPEN` for a single probe request; success resets to `CLOSED`, failure re-opens.
- **Preventing wrong semantic cache answers:** Mandatory `team_id` filter on every lookup, configurable similarity threshold (default `0.88`), TTL expiry, PII redaction *before* embedding, and cache bypass for streaming, tool-calling, and chaos requests.

## 5. Trade-offs & What Breaks First at 10x Traffic

| Current Trade-off | Reason | 10x Traffic Fix |
|---|---|---|
| Deterministic 128-dim n-gram/token hashing embeddings | Zero cold-start, <1 ms CPU, works offline & on free tier | Migrate to `pgvector` HNSW index with dedicated embedding model (e.g., `text-embedding-3-small`). |
| Synchronous `record_team_usage` DB write per request | Exact immediate budget enforcement on single instance | Atomic Redis Lua script for RPM + ₹ budget deduction; batch-flush usage to Postgres asynchronously via trace worker. |
| In-process circuit breaker state | Simple, zero network hop for single container | Share circuit breaker state in Redis across horizontally autoscaled stateless Gateway replicas. |
| Embedded trace consumer inside Gateway | Runs free on single Render web service | Run `services/trace_worker/worker.py` as independent scaled worker replicas consuming Redis Streams consumer groups (`XREADGROUP`). |
