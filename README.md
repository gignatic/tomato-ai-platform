# Tomato AI Platform — Internal LLM Gateway & Control Plane

> OpenAI-compatible internal AI gateway serving 40 product teams with routing, automatic fallbacks, circuit breakers, team-isolated semantic caching, English + Hindi PII guardrails, ₹ budgets, versioned prompt registry, evals, async tracing, a reference refund-resolution agent, and an MCP server.

---

## Architecture

```mermaid
flowchart LR
    Client["40 Product Teams / Refund Agent"] -->|"POST /v1/chat/completions\nAuthorization: Bearer <key>"| GW["Gateway (Data Plane)\nFastAPI + Async Streaming"]
    GW --> RL["Rate Limit & Budget Check\nRedis Sliding Window"]
    GW --> GR["Guardrails\nEnglish + Hindi PII / Blocked Topics"]
    GW --> SC["Semantic Cache\nTeam-Isolated Vector Lookup"]
    GW --> RT["Router + Circuit Breaker\ncheapest / fastest / best_quality"]
    RT --> P1["Groq API"]
    RT --> P2["Google Gemini API"]
    RT --> P3["OpenAI / OpenRouter"]
    GW -.->|"Async XADD (never blocks)"| Q["Redis Streams\n(tomato:traces)"]
    Q -.-> TW["Trace Worker"]
    TW -.-> DB[("PostgreSQL + pgvector")]
    CP["Control Plane API\n+ Admin UI (React)"] --> DB
    ER["Eval Runner\n(v1 vs v2 across 2 models)"] --> DB
    MCP["MCP Server\n(Platform Analytics)"] --> DB
```

---

## Feature Coverage

### Mandatory (M1–M8)
- **M1 Gateway:** OpenAI-compatible `POST /v1/chat/completions` with SSE streaming (`stream: true`), tool calling, and per-team API keys across ≥ 2 providers (`groq`, `gemini`, optional `openai`/`openrouter`).
- **M2 Routing & Resilience:** Per-team policy (`cheapest`, `fastest`, `best_quality`), unknown model names (e.g. `"model": "auto"`) route by policy. Automatic fallback on 429/5xx/timeouts with retries, exponential backoff, and per-provider circuit breaker (`CLOSED -> OPEN -> HALF_OPEN`). Passes `X-Tomato-Chaos: fail-provider=<name>` tests seamlessly.
- **M3 Budgets & Rate Limits:** Per-team token & ₹ budgets, per-key sliding-window RPM limiting returning HTTP `429` with `Retry-After`.
- **M4 Semantic Cache:** Embedding-based cosine similarity cache strictly isolated by `team_id`, configurable similarity threshold and TTL, hit-rate metric.
- **M5 Guardrails:** Redacts phone, email, Aadhaar, PAN, and **Hindi/Devanagari PII (Bonus)** before calling providers and before logging traces. Enforces per-team `blocked_topics` and JSON-schema output validation with **1 automatic repair retry**.
- **M6 Prompt Registry & Evals:** Versioned prompts with `{{variable}}` interpolation, live promotion without redeploy, and background eval runner comparing v1 vs v2 across 2 models on accuracy, latency, and cost.
- **M7 Observability:** Non-blocking async trace pipeline (`gateway -> Redis Stream -> trace-worker -> Postgres`). Dashboard displays p50/p95 latency, gateway overhead, error rate, cache hit rate, fallback rate, and spend by team (₹).
- **M8 Reference Agent:** `services/refund_agent/agent.py` — Tomato refund-resolution agent with tool calls (`get_order`, `issue_refund`) over the mock orders DB, talking strictly through the gateway.

### Good to Have (G1–G3)
- **G1 Admin UI:** React + Vite + Tailwind dashboard (`apps/admin-ui/`) for teams, API keys, budgets, policies, prompts, evals, traces, and live playground with chaos toggle.
- **G2 Load Test:** `tests/load_test.py` benchmarks 50 concurrent SSE streams.
- **G3 Shadow Traffic:** Configurable non-blocking shadow requests (`SHADOW_TRAFFIC_ENABLED=true`) with `/api/shadow/report`.

### Bonus (+30 pts)
- **MCP Server:** `services/mcp_server/server.py` exposes `top_spending_team`, `get_platform_metrics`, and `get_recent_traces`.
- **A/B Routing:** Per-team configurable `ab_enabled`, `ab_split_ratio`, `ab_candidate_provider` with online metrics in `/api/metrics/summary`.
- **Hindi PII Detection:** Redacts Devanagari digits (`०-९`) phone/Aadhaar numbers and Hindi contextual patterns (`मेरा नाम ... है`, `फोन नंबर`, `आधार संख्या`).

---

## Required Contract / Evaluation Hooks

Enable with `ENABLE_EVAL_HOOKS=true`:

| Endpoint | Purpose |
|---|---|
| `POST /v1/chat/completions` | OpenAI-compatible chat completions (streaming + tools + `Authorization: Bearer <key>`) |
| `POST /api/eval/team` | Creates a team with optional `{"rpm", "budget_inr", "blocked_topics"}` and returns `{"api_key": "..."}` |
| `GET /api/eval/providers` | Returns `{"providers": ["groq", "gemini"]}` accepted by `X-Tomato-Chaos: fail-provider=<name>` |

---

## Walkthrough Answers

1. **Where does the hot path end?**
   Right after the gateway receives/streams the provider response (or returns a semantic cache hit) and executes a non-blocking `XADD` / `put_nowait` onto the trace queue (`tomato:traces`). Trace persistence, shadow comparison calls, and eval runs never block a user request.
2. **How does the circuit breaker open and close?**
   Each provider starts `CLOSED`. After `CB_FAILURE_THRESHOLD` consecutive failures (timeouts, 429, 5xx), it transitions to `OPEN` and the router skips it immediately with zero added latency. After `CB_RECOVERY_TIMEOUT_SECONDS`, it transitions to `HALF_OPEN` and sends a single probe request: success resets to `CLOSED`, failure re-opens it.
3. **How do you stop the semantic cache from serving a wrong answer?**
   - Strict `team_id` isolation on every lookup (team A can never read team B's cached response).
   - High similarity threshold (default `0.88`, configurable per team) and per-team TTL expiration.
   - Cache is skipped for tool-calling requests, streaming requests, and chaos-header requests.
   - PII redaction runs *before* hashing/embedding so secrets are never stored in cache keys.
4. **What breaks first at 10x traffic?**
   First bottleneck is single-process synchronous SQLite/Postgres writes for per-request usage accounting (`record_team_usage`) and in-process Python GIL/circuit-breaker state. Fix at 10x: move atomic budget/RPM checks to a single Redis Lua script, batch-flush usage counters asynchronously via the trace worker, share circuit-breaker state in Redis, and horizontally autoscale stateless Gateway replicas behind a load balancer.

---

## Live URLs

- **Gateway API (for automated tests):** `https://tomato-ai-platform-kjpo.onrender.com`
- **Admin & Observability Dashboard (Vercel):** `https://tomato-ai-platform-blue.vercel.app`
- **Architecture & Data Model:** [ARCHITECTURE.md](./ARCHITECTURE.md)

## AI Usage Log

- Built with AI-assisted development (Google Antigravity) for rapid scaffolding of FastAPI services, React/Vite Admin UI, guardrails, tests, and deployment configs. All architecture decisions, required evaluation contracts, live debugging (Render `psycopg2` driver, active 2026 Groq/Gemini model IDs, streaming DB session concurrency fix), and end-to-end verification were reviewed and tested live against production.

## Quick Start (Local)

```powershell
# 1. Copy env and configure your 2 provider keys (or USE_MOCK_PROVIDERS=true for local tests)
Copy-Item .env.example .env

# 2. Install Python dependencies
pip install -r requirements.txt

# 3. Run unit + end-to-end contract tests
pytest -v

# 4. Start Gateway (includes eval hooks & control plane routes)
uvicorn services.gateway.main:app --reload --port 8000

# 5. Start Admin UI (separate terminal)
cd apps/admin-ui
npm install
npm run dev
```

## Production Deployment

1. **Database:** Create a free **Neon** or **Supabase** PostgreSQL database (with `pgvector` enabled) → copy `DATABASE_URL`.
2. **Redis:** Create a free **Upstash Redis** instance → copy `REDIS_URL`.
3. **Backend (Gateway + Trace Worker):** Deploy this repo to **Render** (uses `render.yaml`) or **Railway** (uses `Dockerfile`). Set `ENABLE_EVAL_HOOKS=true`, `USE_MOCK_PROVIDERS=false`, `DATABASE_URL`, `REDIS_URL`, `GROQ_API_KEY`, `GEMINI_API_KEY`.
4. **Frontend (Admin UI):** Deploy `apps/admin-ui` to **Vercel** and set `VITE_API_BASE_URL` to your live Gateway URL.

## Load Test (G2)

```powershell
python tests/load_test.py
```

Verified local benchmark (`USE_MOCK_PROVIDERS=true`, 50 concurrent SSE streams, Python 3.10 + FastAPI):

| Metric | Result | Target |
|---|---|---|
| Concurrent SSE Streams | `50 / 50 succeeded (0% error)` | `50` |
| Total Wall Time | `1564.4 ms` | — |
| Gateway Overhead **p50** | **`3.46 ms`** | — |
| Gateway Overhead **p95** | **`5.01 ms`** | **`< 50 ms`** |
| Refund Agent E2E (`ORD-1001`) | `PASS (tool call get_order via gateway)` | `PASS` |
| Unit & Contract Suite (`pytest -v`) | **`10 / 10 PASSED`** | `PASS` |
