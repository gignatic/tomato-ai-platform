import React, { useEffect, useState } from 'react';
import {
  Activity,
  CheckCircle2,
  Copy,
  Database,
  Flame,
  KeyRound,
  Layers,
  Play,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  Users,
  Zap,
} from 'lucide-react';

const API_BASE = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '');

async function apiFetch(path, options = {}) {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || data?.error?.message || `HTTP ${res.status}`);
  return data;
}

function MetricCard({ label, value, sub, icon: Icon, accent = 'text-rose-400' }) {
  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
      <div className="flex items-center justify-between">
        <span className="text-xs font-medium uppercase tracking-wider text-slate-400">{label}</span>
        <Icon className={`h-4 w-4 ${accent}`} />
      </div>
      <div className="mt-2 text-2xl font-bold text-white">{value}</div>
      {sub && <div className="mt-1 text-xs text-slate-400">{sub}</div>}
    </div>
  );
}

function Badge({ children, tone = 'slate' }) {
  const styles = {
    slate: 'bg-slate-800 text-slate-300 border-slate-700',
    green: 'bg-emerald-950/70 text-emerald-300 border-emerald-800/70',
    red: 'bg-rose-950/70 text-rose-300 border-rose-800/70',
    amber: 'bg-amber-950/70 text-amber-300 border-amber-800/70',
    blue: 'bg-sky-950/70 text-sky-300 border-sky-800/70',
  };
  return (
    <span className={`inline-flex items-center rounded-md border px-2 py-0.5 text-[11px] font-medium ${styles[tone]}`}>
      {children}
    </span>
  );
}

export default function App() {
  const [tab, setTab] = useState('overview');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  const [metrics, setMetrics] = useState(null);
  const [teams, setTeams] = useState([]);
  const [prompts, setPrompts] = useState([]);
  const [evals, setEvals] = useState({ datasets: [], runs: [] });
  const [traces, setTraces] = useState([]);

  // Create team form
  const [newTeam, setNewTeam] = useState({
    name: '',
    rpm: 60,
    budget_inr: 500,
    routing_policy: 'cheapest',
    blocked_topics: 'politics, gambling',
  });
  const [createdKey, setCreatedKey] = useState('');

  // Create prompt form
  const [newPrompt, setNewPrompt] = useState({
    name: 'refund-assistant',
    template: 'You are a polite Tomato support agent. Help with: {{issue}}',
    description: 'Updated version',
    activate: false,
  });

  // Playground state
  const [pgKey, setPgKey] = useState('');
  const [pgPrompt, setPgPrompt] = useState(
    'My order ORD-1001 is missing garlic naan. My phone is 9876543210 and email is test@tomato.in.'
  );
  const [pgModel, setPgModel] = useState('auto');
  const [pgChaos, setPgChaos] = useState('');
  const [pgResult, setPgResult] = useState(null);

  const loadAll = async () => {
    setLoading(true);
    setError('');
    try {
      const [m, t, p, e, tr] = await Promise.all([
        apiFetch('/api/metrics/summary'),
        apiFetch('/api/teams'),
        apiFetch('/api/prompts'),
        apiFetch('/api/evals'),
        apiFetch('/api/traces?limit=80'),
      ]);
      setMetrics(m);
      setTeams(t.teams || []);
      setPrompts(p.prompts || []);
      setEvals(e);
      setTraces(tr.traces || []);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  const hasActiveEval = (evals.runs || []).some((r) => r.status === 'pending' || r.status === 'running');

  useEffect(() => {
    loadAll();
  }, []);

  useEffect(() => {
    if (!hasActiveEval) return undefined;
    const timer = setInterval(loadAll, 3000);
    return () => clearInterval(timer);
  }, [hasActiveEval]);

  const handleCreateTeam = async (e) => {
    e.preventDefault();
    setError('');
    try {
      const res = await apiFetch('/api/teams', {
        method: 'POST',
        body: JSON.stringify({
          name: newTeam.name.trim(),
          rpm: Number(newTeam.rpm),
          budget_inr: Number(newTeam.budget_inr),
          routing_policy: newTeam.routing_policy,
          blocked_topics: newTeam.blocked_topics
            .split(',')
            .map((s) => s.trim())
            .filter(Boolean),
        }),
      });
      setCreatedKey(res.api_key);
      setPgKey(res.api_key);
      setNewTeam({ ...newTeam, name: '' });
      await loadAll();
    } catch (err) {
      setError(err.message);
    }
  };

  const handlePromotePrompt = async (name, version) => {
    setError('');
    try {
      await apiFetch(`/api/prompts/${name}/promote/${version}`, { method: 'POST' });
      await loadAll();
    } catch (err) {
      setError(err.message);
    }
  };

  const handleCreatePrompt = async (e) => {
    e.preventDefault();
    setError('');
    try {
      await apiFetch('/api/prompts', { method: 'POST', body: JSON.stringify(newPrompt) });
      await loadAll();
    } catch (err) {
      setError(err.message);
    }
  };

  const handleRunEval = async () => {
    setError('');
    try {
      await apiFetch('/api/evals/run', {
        method: 'POST',
        body: JSON.stringify({
          dataset_name: 'refund-golden-v1',
          prompt_name: 'refund-assistant',
          prompt_v1: 1,
          prompt_v2: 2,
        }),
      });
      setTimeout(loadAll, 1200);
    } catch (err) {
      setError(err.message);
    }
  };

  const handlePlaygroundSend = async (e) => {
    e.preventDefault();
    setError('');
    setPgResult(null);
    try {
      const headers = {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${pgKey.trim()}`,
      };
      if (pgChaos.trim()) headers['X-Tomato-Chaos'] = pgChaos.trim();
      const res = await fetch(`${API_BASE}/v1/chat/completions`, {
        method: 'POST',
        headers,
        body: JSON.stringify({
          model: pgModel,
          messages: [{ role: 'user', content: pgPrompt }],
        }),
      });
      const body = await res.json();
      setPgResult({
        status: res.status,
        provider: res.headers.get('X-Tomato-Provider'),
        cache: res.headers.get('X-Tomato-Cache'),
        fallback: res.headers.get('X-Tomato-Fallback'),
        piiRedacted: res.headers.get('X-Tomato-PII-Redacted'),
        body,
      });
      await loadAll();
    } catch (err) {
      setError(err.message);
    }
  };

  const tabs = [
    { id: 'overview', label: 'Overview', icon: Activity },
    { id: 'teams', label: 'Teams & Keys', icon: Users },
    { id: 'prompts', label: 'Prompts & Evals', icon: Layers },
    { id: 'traces', label: 'Traces', icon: Database },
    { id: 'playground', label: 'Playground', icon: Play },
  ];

  const maxSpend = Math.max(0.0001, ...((metrics?.spend_by_team || []).map((t) => t.spend_inr) || [0]));

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <header className="sticky top-0 z-10 border-b border-slate-800 bg-slate-950/90 backdrop-blur">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-6 py-4">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-rose-600 font-bold text-white shadow">
              T
            </div>
            <div>
              <h1 className="text-lg font-bold tracking-tight text-white">Tomato AI Platform</h1>
              <p className="text-xs text-slate-400">OpenAI-Compatible LLM Gateway · 40 Teams · Control Plane & Traces</p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            {(metrics?.providers || []).map((p) => (
              <Badge key={p} tone="green">
                {p}
              </Badge>
            ))}
            <button
              onClick={loadAll}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
              Refresh
            </button>
          </div>
        </div>

        <div className="mx-auto flex max-w-7xl gap-1 overflow-x-auto px-6">
          {tabs.map((t) => {
            const Icon = t.icon;
            const active = tab === t.id;
            return (
              <button
                key={t.id}
                onClick={() => setTab(t.id)}
                className={`inline-flex items-center gap-2 border-b-2 px-4 py-2.5 text-sm font-medium transition ${
                  active
                    ? 'border-rose-500 text-white'
                    : 'border-transparent text-slate-400 hover:text-slate-200'
                }`}
              >
                <Icon className="h-4 w-4" />
                {t.label}
              </button>
            );
          })}
        </div>
      </header>

      <main className="mx-auto max-w-7xl px-6 py-6">
        {error && (
          <div className="mb-4 rounded-lg border border-rose-800 bg-rose-950/60 px-4 py-3 text-sm text-rose-200">
            {error}
          </div>
        )}

        {tab === 'overview' && metrics && (
          <div className="space-y-6">
            <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
              <MetricCard label="Total Requests" value={metrics.total_requests} sub={`${metrics.total_tokens} tokens`} icon={Zap} />
              <MetricCard
                label="Latency (p50 / p95)"
                value={`${metrics.p50_latency_ms} / ${metrics.p95_latency_ms} ms`}
                sub={`Overhead p95: ${metrics.p95_overhead_ms} ms`}
                icon={Activity}
                accent="text-sky-400"
              />
              <MetricCard
                label="Total Spend"
                value={`₹${metrics.total_spend_inr.toFixed(4)}`}
                sub={`Error rate: ${metrics.error_rate_pct}%`}
                icon={Flame}
                accent="text-amber-400"
              />
              <MetricCard
                label="Cache Hit / PII"
                value={`${metrics.cache_hit_rate_pct}%`}
                sub={`${metrics.pii_redacted_count} redacted · ${metrics.fallback_rate_pct}% fallback`}
                icon={ShieldAlert}
                accent="text-emerald-400"
              />
            </div>

            <div className="grid gap-6 md:grid-cols-2">
              <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
                <h2 className="text-sm font-semibold text-white">Spend by Team (₹)</h2>
                <div className="mt-4 space-y-3">
                  {(metrics.spend_by_team || []).length === 0 ? (
                    <p className="text-sm text-slate-400">No requests recorded yet. Send one from Playground.</p>
                  ) : (
                    metrics.spend_by_team.map((row) => (
                      <div key={row.team}>
                        <div className="mb-1 flex justify-between text-xs">
                          <span className="font-medium text-slate-200">{row.team}</span>
                          <span className="text-slate-400">
                            ₹{row.spend_inr.toFixed(4)} · {row.requests} reqs
                          </span>
                        </div>
                        <div className="h-2 overflow-hidden rounded-full bg-slate-800">
                          <div
                            className="h-full rounded-full bg-rose-500"
                            style={{ width: `${Math.max(4, (row.spend_inr / maxSpend) * 100)}%` }}
                          />
                        </div>
                      </div>
                    ))
                  )}
                </div>
              </div>

              <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
                <h2 className="text-sm font-semibold text-white">Provider Health & Circuit Breakers</h2>
                <div className="mt-4 space-y-2">
                  {(metrics.providers || []).map((p) => {
                    const cb = (metrics.circuit_breakers || {})[p] || { state: 'CLOSED', failure_count: 0 };
                    const reqs = (metrics.requests_by_provider || {})[p] || 0;
                    return (
                      <div key={p} className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2.5">
                        <div>
                          <div className="text-sm font-medium capitalize text-white">{p}</div>
                          <div className="text-xs text-slate-400">{reqs} handled · {cb.failure_count} consecutive failures</div>
                        </div>
                        <Badge tone={cb.state === 'CLOSED' ? 'green' : cb.state === 'HALF_OPEN' ? 'amber' : 'red'}>
                          {cb.state}
                        </Badge>
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          </div>
        )}

        {tab === 'teams' && (
          <div className="grid gap-6 lg:grid-cols-3">
            <form onSubmit={handleCreateTeam} className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/70 p-5">
              <h2 className="flex items-center gap-2 text-sm font-semibold text-white">
                <KeyRound className="h-4 w-4 text-rose-400" />
                Create Team & API Key
              </h2>
              <input
                required
                placeholder="Team name (e.g. checkout-ai)"
                value={newTeam.name}
                onChange={(e) => setNewTeam({ ...newTeam, name: e.target.value })}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
              />
              <div className="grid grid-cols-2 gap-2">
                <input
                  type="number"
                  placeholder="RPM"
                  value={newTeam.rpm}
                  onChange={(e) => setNewTeam({ ...newTeam, rpm: e.target.value })}
                  className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
                />
                <input
                  type="number"
                  placeholder="Budget ₹"
                  value={newTeam.budget_inr}
                  onChange={(e) => setNewTeam({ ...newTeam, budget_inr: e.target.value })}
                  className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
                />
              </div>
              <select
                value={newTeam.routing_policy}
                onChange={(e) => setNewTeam({ ...newTeam, routing_policy: e.target.value })}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
              >
                <option value="cheapest">cheapest</option>
                <option value="fastest">fastest</option>
                <option value="best_quality">best_quality</option>
              </select>
              <input
                placeholder="Blocked topics (comma separated)"
                value={newTeam.blocked_topics}
                onChange={(e) => setNewTeam({ ...newTeam, blocked_topics: e.target.value })}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
              />
              <button
                type="submit"
                className="w-full rounded-lg bg-rose-600 px-4 py-2 text-sm font-semibold text-white hover:bg-rose-500"
              >
                Create Team
              </button>
              {createdKey && (
                <div className="rounded-lg border border-emerald-800 bg-emerald-950/50 p-3 text-xs">
                  <div className="font-semibold text-emerald-300">API Key Created (copy now):</div>
                  <div className="mt-1 flex items-center justify-between gap-2 break-all font-mono text-emerald-200">
                    <span>{createdKey}</span>
                    <button
                      type="button"
                      onClick={() => navigator.clipboard.writeText(createdKey)}
                      className="shrink-0 rounded p-1 hover:bg-emerald-900"
                    >
                      <Copy className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>
              )}
            </form>

            <div className="space-y-3 lg:col-span-2">
              {teams.map((t) => (
                <div key={t.id} className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <h3 className="text-sm font-bold text-white">{t.name}</h3>
                      <p className="text-xs text-slate-400">
                        RPM: {t.rpm} · Budget: ₹{t.spent_inr.toFixed(4)} / ₹{t.budget_inr} · Policy: {t.routing_policy}
                      </p>
                    </div>
                    <div className="flex flex-wrap gap-1">
                      <Badge tone="blue">{t.routing_policy}</Badge>
                      {(t.blocked_topics || []).map((bt) => (
                        <Badge key={bt} tone="red">
                          block: {bt}
                        </Badge>
                      ))}
                    </div>
                  </div>
                  <div className="mt-2 flex flex-wrap gap-2 text-xs text-slate-400">
                    {(t.keys || []).map((k) => (
                      <span key={k.id} className="rounded bg-slate-950 px-2 py-1 font-mono text-slate-300">
                        {k.key_prefix} ({k.label})
                      </span>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {tab === 'prompts' && (
          <div className="space-y-6">
            <div className="grid gap-6 lg:grid-cols-3">
              <form onSubmit={handleCreatePrompt} className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/70 p-5">
                <h2 className="text-sm font-semibold text-white">New Prompt Version</h2>
                <input
                  value={newPrompt.name}
                  onChange={(e) => setNewPrompt({ ...newPrompt, name: e.target.value })}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
                  placeholder="Prompt name"
                />
                <textarea
                  rows={4}
                  value={newPrompt.template}
                  onChange={(e) => setNewPrompt({ ...newPrompt, template: e.target.value })}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
                />
                <button type="submit" className="w-full rounded-lg bg-rose-600 px-4 py-2 text-sm font-semibold text-white hover:bg-rose-500">
                  Save Version
                </button>
              </form>

              <div className="space-y-3 lg:col-span-2">
                <div className="flex items-center justify-between">
                  <h2 className="text-sm font-semibold text-white">Registry Versions</h2>
                  <button
                    onClick={handleRunEval}
                    disabled={hasActiveEval}
                    className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold text-white transition ${
                      hasActiveEval
                        ? 'cursor-not-allowed bg-slate-700 text-slate-300'
                        : 'bg-sky-600 hover:bg-sky-500'
                    }`}
                  >
                    <Sparkles className={`h-3.5 w-3.5 ${hasActiveEval ? 'animate-pulse' : ''}`} />
                    {hasActiveEval ? 'Eval Running...' : 'Run v1 vs v2 Eval'}
                  </button>
                </div>
                {prompts.map((p) => (
                  <div key={p.id} className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="font-semibold text-white">
                          {p.name} <span className="text-slate-400">v{p.version}</span>
                        </span>
                        {p.is_active && (
                          <Badge tone="green">
                            <CheckCircle2 className="mr-1 h-3 w-3" />
                            LIVE
                          </Badge>
                        )}
                      </div>
                      {!p.is_active && (
                        <button
                          onClick={() => handlePromotePrompt(p.name, p.version)}
                          className="rounded border border-emerald-700 bg-emerald-950/60 px-2.5 py-1 text-xs font-medium text-emerald-300 hover:bg-emerald-900"
                        >
                          Promote Live
                        </button>
                      )}
                    </div>
                    <p className="mt-2 font-mono text-xs text-slate-300">{p.template}</p>
                  </div>
                ))}
              </div>
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
              <h2 className="text-sm font-semibold text-white">Eval Runs (v1 vs v2 across 2 models)</h2>
              <div className="mt-3 space-y-3">
                {(evals.runs || []).length === 0 ? (
                  <p className="text-sm text-slate-400">No eval runs yet. Click "Run v1 vs v2 Eval".</p>
                ) : (
                  evals.runs.map((r) => (
                    <div key={r.id} className="rounded-lg border border-slate-800 bg-slate-950/70 p-4">
                      <div className="mb-2 flex items-center justify-between">
                        <span className="text-sm font-semibold text-white">
                          {r.prompt_name}: v{r.prompt_v1} vs v{r.prompt_v2}
                        </span>
                        <Badge tone={r.status === 'completed' ? 'green' : 'amber'}>{r.status}</Badge>
                      </div>
                      {r.results?.comparisons && (
                        <div className="overflow-x-auto">
                          <table className="w-full text-left text-xs">
                            <thead className="text-slate-400">
                              <tr>
                                <th className="py-1">Version</th>
                                <th>Provider / Model</th>
                                <th>Accuracy</th>
                                <th>Avg Latency</th>
                                <th>Total Cost</th>
                              </tr>
                            </thead>
                            <tbody className="text-slate-200">
                              {r.results.comparisons.map((c, idx) => (
                                <tr key={idx} className="border-t border-slate-800">
                                  <td className="py-1.5 font-mono">{c.prompt_version}</td>
                                  <td>
                                    {c.provider} / {c.model}
                                  </td>
                                  <td>{(c.avg_accuracy * 100).toFixed(1)}%</td>
                                  <td>{c.avg_latency_ms} ms</td>
                                  <td>₹{c.total_cost_inr.toFixed(5)}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      )}
                    </div>
                  ))
                )}
              </div>
            </div>
          </div>
        )}

        {tab === 'traces' && (
          <div className="overflow-x-auto rounded-xl border border-slate-800 bg-slate-900/70">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 bg-slate-950 text-slate-400">
                <tr>
                  <th className="px-4 py-3">Team</th>
                  <th>Provider / Model</th>
                  <th>Tokens</th>
                  <th>Cost (₹)</th>
                  <th>Latency</th>
                  <th>Flags</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800">
                {traces.map((tr) => (
                  <tr key={tr.id} className="hover:bg-slate-800/40">
                    <td className="px-4 py-2.5 font-medium text-white">{tr.team_name || tr.team_id}</td>
                    <td>
                      <div className="text-slate-200">{tr.provider || '-'}</div>
                      <div className="font-mono text-[10px] text-slate-400">{tr.resolved_model || tr.requested_model}</div>
                    </td>
                    <td>{tr.total_tokens}</td>
                    <td>₹{tr.cost_inr.toFixed(5)}</td>
                    <td>
                      <div>{tr.latency_ms} ms</div>
                      <div className="text-[10px] text-slate-400">ovh {tr.gateway_overhead_ms}ms</div>
                    </td>
                    <td className="space-x-1">
                      {tr.cache_hit && <Badge tone="green">CACHE</Badge>}
                      {tr.fallback_used && <Badge tone="amber">FALLBACK</Badge>}
                      {tr.pii_redacted && <Badge tone="blue">PII</Badge>}
                      {tr.blocked_topic && <Badge tone="red">BLOCKED</Badge>}
                    </td>
                    <td>
                      <Badge tone={tr.status_code < 400 ? 'green' : 'red'}>{tr.status_code}</Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {tab === 'playground' && (
          <div className="grid gap-6 lg:grid-cols-2">
            <form onSubmit={handlePlaygroundSend} className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/70 p-5">
              <h2 className="text-sm font-semibold text-white">Gateway Playground (`POST /v1/chat/completions`)</h2>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Team API Key (create one in Teams tab)</label>
                <input
                  required
                  value={pgKey}
                  onChange={(e) => setPgKey(e.target.value)}
                  placeholder="tm_live_..."
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-white"
                />
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="mb-1 block text-xs text-slate-400">Model</label>
                  <input
                    value={pgModel}
                    onChange={(e) => setPgModel(e.target.value)}
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs text-slate-400">Chaos Header</label>
                  <input
                    value={pgChaos}
                    onChange={(e) => setPgChaos(e.target.value)}
                    placeholder="fail-provider=groq"
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-white"
                  />
                </div>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Prompt</label>
                <textarea
                  rows={4}
                  value={pgPrompt}
                  onChange={(e) => setPgPrompt(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
                />
              </div>
              <div className="flex flex-wrap gap-2">
                <button type="submit" className="rounded-lg bg-rose-600 px-5 py-2 text-sm font-semibold text-white hover:bg-rose-500">
                  Send Request
                </button>
                <button
                  type="button"
                  onClick={() => setPgChaos(pgChaos ? '' : 'fail-provider=groq')}
                  className="rounded-lg border border-amber-700 bg-amber-950/50 px-3 py-2 text-xs text-amber-300"
                >
                  Toggle Chaos (fail-provider=groq)
                </button>
              </div>
            </form>

            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
              <h2 className="text-sm font-semibold text-white">Response & Gateway Headers</h2>
              {!pgResult ? (
                <p className="mt-4 text-sm text-slate-400">Send a request to inspect routing, fallback, cache & PII redaction headers.</p>
              ) : (
                <div className="mt-3 space-y-3">
                  <div className="flex flex-wrap gap-2">
                    <Badge tone={pgResult.status < 400 ? 'green' : 'red'}>HTTP {pgResult.status}</Badge>
                    {pgResult.provider && <Badge tone="blue">provider: {pgResult.provider}</Badge>}
                    {pgResult.cache && <Badge tone="green">cache: {pgResult.cache}</Badge>}
                    {pgResult.fallback === 'true' && <Badge tone="amber">FALLBACK USED</Badge>}
                    {pgResult.piiRedacted === 'true' && <Badge tone="blue">PII REDACTED</Badge>}
                  </div>
                  <pre className="max-h-96 overflow-auto rounded-lg bg-slate-950 p-3 text-xs text-slate-200">
                    {JSON.stringify(pgResult.body, null, 2)}
                  </pre>
                </div>
              )}
            </div>
          </div>
        )}
      </main>
    </div>
  );
}
