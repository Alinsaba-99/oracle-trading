import { useEffect, useState } from 'react'
import { PageShell } from '@/components/ui/page-shell'
import { request, setIntelApiKey } from '@/lib/api'

interface Health { status: string; components: Record<string, string>; questdb?: Record<string, number | null>; intel_shadow?: { decisions: number | null; quarantine: { count: number | null } }; nats?: Record<string, number | null> }
interface Funnel { window: string; post_dedup: Record<string, number> | null; attention: string[] | null; questdb: Array<Record<string, unknown>> | null; quarantine_count: number | null; error: string | null }
interface Signal { signal_id: string; revision: number; cluster_id: string; event_type: string; verify_state: string; verify_score: number; novelty_score: number; assets: Array<Record<string, unknown>>; quote_synthetic: boolean | null }
interface Signals { items: Signal[]; error: string | null }
type MarkoutStats = {
  n: number; measured: number; candidate_rows: number; eligible: number | null;
  gross_mean: number | null; net_mean: number | null; hit_rate: number | null;
}
type MarkoutView = { summary: Record<string, MarkoutStats> }
interface Markout {
  status: string;
  report?: {
    study?: MarkoutView; executable?: MarkoutView; total_measured?: number;
    survivorship_bias_status?: 'UNVERIFIED_OBSERVED_BASKET_ONLY';
  } | null;
}

type Tab = 'health' | 'funnel' | 'markout' | 'gates'
const card = 'rounded-lg border border-border bg-card p-4'

export default function IntelPage() {
  const [tab, setTab] = useState<Tab>('health')
  const [health, setHealth] = useState<Health | null>(null)
  const [funnel, setFunnel] = useState<Funnel | null>(null)
  const [signals, setSignals] = useState<Signals | null>(null)
  const [markout, setMarkout] = useState<Markout | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [apiKey, setApiKey] = useState('')
  const [keyDraft, setKeyDraft] = useState('')

  async function refresh() {
    try {
      const [h, f, s, m] = await Promise.all([
        request<Health>('/intel/health'),
        request<Funnel>('/intel/funnel?window=24h'),
        request<Signals>('/intel/signals?limit=50'),
        request<Markout>('/intel/markout'),
      ])
      setHealth(h); setFunnel(f); setSignals(s); setMarkout(m); setError(null)
    } catch (exc) { setError(exc instanceof Error ? exc.message : 'Intel API unavailable') }
  }
  useEffect(() => {
    setIntelApiKey(apiKey)
    void refresh()
    const id = window.setInterval(() => void refresh(), 30_000)
    return () => { window.clearInterval(id); setIntelApiKey(undefined) }
  }, [apiKey])

  const quarantine = health?.intel_shadow?.quarantine?.count ?? null
  const quoteStates = new Set(signals?.items?.map(item => item.quote_synthetic) ?? [])
  const quoteLabel = quoteStates.size === 1 && quoteStates.has(true) ? 'SYNTHETIC QUOTES'
    : quoteStates.size === 1 && quoteStates.has(false) ? 'REAL QUOTES REPORTED'
    : 'QUOTE PROVENANCE UNKNOWN / MIXED'
  return (
    <PageShell title="Intel Bridge" description="Passive Intel observation · read-only control plane · advisory_multiplier=1.0">
      <div className="flex flex-wrap items-center gap-2 text-xs font-mono">
        <form className="ml-auto flex gap-1" onSubmit={(event) => { event.preventDefault(); setApiKey(keyDraft); setKeyDraft('') }}><input aria-label="Intel read-only API key" type="password" value={keyDraft} onChange={(event) => setKeyDraft(event.target.value)} placeholder="X-API-Key" className="w-28 rounded border border-border bg-background px-2 py-1" /><button className="rounded border border-border px-2 py-1" type="submit">Use key</button>{apiKey && <button type="button" className="rounded border border-border px-2 py-1" onClick={() => setApiKey('')}>Clear</button>}</form>
        <span className="rounded border border-amber-500/50 bg-amber-500/10 px-2 py-1 text-amber-300">OBSERVATION · m=1.0</span>
        <span className="rounded border border-yellow-500/50 bg-yellow-500/10 px-2 py-1 text-yellow-300">{quoteLabel}</span>
        <span className={`rounded border px-2 py-1 ${quarantine === null ? 'border-yellow-500/50 text-yellow-300' : quarantine ? 'border-red-500 bg-red-500/20 text-red-300' : 'border-green-500/50 text-green-300'}`}>QUARANTINE {quarantine ?? '—'}</span>
        <span className={`rounded border px-2 py-1 ${health?.status === 'ok' ? 'border-green-500/50 text-green-300' : 'border-yellow-500/50 text-yellow-300'}`}>WATCHDOG {health?.status ?? 'loading'}</span>
        <button onClick={() => void refresh()} className="rounded border border-border px-2 py-1 hover:bg-accent">Refresh</button>
      </div>
      {error && <div role="alert" className="rounded border border-red-500/50 bg-red-500/10 p-3 text-sm text-red-300">{error}</div>}
      <nav className="flex flex-wrap gap-1 border-b border-border" aria-label="Intel tabs">
        {([['health', 'Pipeline & Health'], ['funnel', 'Funnel & X-Ray'], ['markout', 'Markout Lab'], ['gates', 'Gates & Ladder']] as const).map(([key, label]) => (
          <button key={key} onClick={() => setTab(key)} className={`px-3 py-2 text-sm ${tab === key ? 'border-b-2 border-primary text-foreground' : 'text-muted-foreground'}`}>{label}</button>
        ))}
      </nav>
      {tab === 'health' && <HealthPanel health={health} />}
      {tab === 'funnel' && <FunnelPanel funnel={funnel} signals={signals} />}
      {tab === 'markout' && <MarkoutPanel markout={markout} />}
      {tab === 'gates' && <GatesPanel />}
    </PageShell>
  )
}

function HealthPanel({ health }: { health: Health | null }) {
  return <div className="grid gap-4 lg:grid-cols-2">
    <section className={card}><h2 className="mb-3 font-semibold">Pipeline</h2><div className="flex flex-wrap items-center gap-2 text-xs font-mono"><Node label="COLLECTORS" /><Arrow /><Node label="INTEL_RAW" /><Arrow /><Node label="TRIAGE" /><Arrow /><Node label="INTEL_SIGNALS" /><Arrow /><Node label="OBSERVER" /><Arrow /><Node label="POSTGRESQL" /></div></section>
    <section className={card}><h2 className="mb-3 font-semibold">Components</h2><div className="grid gap-2 text-sm">{Object.entries(health?.components ?? {}).map(([name, status]) => <div key={name} className="flex justify-between border-b border-border/50 py-1"><span className="font-mono">{name}</span><span className={status === 'ok' ? 'text-green-400' : 'text-yellow-400'}>{status}</span></div>)}</div></section>
    <section className={`${card} lg:col-span-2`}><h2 className="mb-3 font-semibold">Observed counters</h2><div className="grid grid-cols-2 gap-3 sm:grid-cols-4 font-mono text-sm">{Object.entries(health?.questdb ?? {}).map(([key, value]) => <div key={key}><div className="text-2xl">{value ?? '—'}</div><div className="text-xs text-muted-foreground">{key}</div></div>)}</div></section>
  </div>
}
function Node({ label }: { label: string }) { return <span className="rounded border border-border bg-background px-2 py-1">{label}</span> }
function Arrow() { return <span className="text-muted-foreground">→</span> }
function FunnelPanel({ funnel, signals }: { funnel: Funnel | null; signals: Signals | null }) {
  return <div className="grid gap-4 lg:grid-cols-2"><section className={card}><h2 className="mb-3 font-semibold">24h funnel</h2>{Object.entries(funnel?.post_dedup ?? {}).map(([key, value]) => <div key={key} className="mb-2"><div className="flex justify-between text-xs font-mono"><span>{key}</span><span>{value}</span></div><div className="mt-1 h-2 rounded bg-muted"><div className="h-2 rounded bg-primary" style={{ width: `${Math.min(100, value * 10)}%` }} /></div></div>)}</section><section className={`${card} overflow-x-auto`}><h2 className="mb-3 font-semibold">Signal X-Ray</h2><table className="w-full text-left text-xs"><thead><tr><th>event</th><th>verify</th><th>novelty</th><th>assets</th></tr></thead><tbody>{(signals?.items ?? []).map(signal => <tr key={`${signal.signal_id}:${signal.revision}`} className="border-t border-border"><td className="py-2 font-mono">{signal.event_type}</td><td>{signal.verify_state} · {signal.verify_score}</td><td>{signal.novelty_score}</td><td>{signal.assets?.map((asset, i) => <div key={i}>{String(asset.ticker)} {String(asset.expected_sign)}×{String(asset.edge_weight)} · {String(asset.session_state)}</div>)}</td></tr>)}</tbody></table></section></div>
}
function MarkoutPanel({ markout }: { markout: Markout | null }) {
  const { status, report } = markout ?? {}
  const note = status === 'unmeasured' ? 'Report available; no markouts measured.'
    : status === 'study_only' ? 'Study only; no executable markouts measured.'
    : status === 'historical' ? 'Historical report; not current evidence.'
    : status === 'ok' ? null : 'Report unavailable.'
  const currentReport = status === 'ok' || status === 'study_only' || status === 'unmeasured'
    ? report : null
  return <section className={`${card} space-y-4`}>
    <div className="flex justify-between"><h2 className="font-semibold">Markout Lab</h2><span className="text-xs text-muted-foreground">precomputed · 15m / 1h / 4h / 1d / 5d</span></div>
    {note && <p className="text-sm text-muted-foreground">{note}</p>}
    {currentReport?.survivorship_bias_status && <p className="text-xs text-muted-foreground">Observed basket only; survivorship bias unverified.</p>}
    {currentReport?.study && <MarkoutTable title="Study · publication" view={currentReport.study} />}
    {currentReport?.executable && <MarkoutTable title="Executable · after decision" view={currentReport.executable} />}
  </section>
}

function MarkoutTable({ title, view }: { title: string; view: MarkoutView }) {
  const entries = Object.entries(view.summary)
  return <div className="overflow-x-auto">
    <h3 className="mb-2 text-sm font-semibold">{title}</h3>
    {entries.length > 0 ? <table aria-label={title} className="w-full text-left text-xs">
      <thead><tr><th>lane</th><th>measured / candidates</th><th>eligible rows</th><th>gross mean</th><th>net mean</th><th>hit rate</th></tr></thead>
      <tbody>{entries.map(([key, value]) => <tr key={key} className="border-t border-border">
        <td className="py-2 font-mono">{key}</td><td>{value.measured} / {value.candidate_rows}</td>
        <td>{value.eligible ?? '—'}</td><td>{value.gross_mean ?? '—'}</td><td>{value.net_mean ?? '—'}</td><td>{value.hit_rate ?? '—'}</td>
      </tr>)}</tbody>
    </table> : <p className="text-xs text-muted-foreground">No rows in this report.</p>}
  </div>
}

function GatesPanel() { const gates = ['G0 Contract', 'G1 Data', 'G2 Replay', 'G3 Attribution', 'G4 Markout', 'G5 Promotion', 'G6 Risk', 'G7 OOS', 'G8 Shadow', 'G9 Alpha']; return <div className="grid gap-4 lg:grid-cols-2"><section className={card}><h2 className="mb-3 font-semibold">Promotion ladder</h2><div className="space-y-2 font-mono text-sm"><div className="rounded border border-amber-500/50 bg-amber-500/10 p-2">● Passive observation · m=1.0</div><div className="rounded border border-border p-2">○ SHADOW trading · disabled</div><div className="rounded border border-border p-2">○ EVALUATION / FUNDED / LIVE · disabled</div></div></section><section className={card}><h2 className="mb-3 font-semibold">G0–G9</h2><div className="grid grid-cols-2 gap-2 text-xs font-mono">{gates.map(gate => <div key={gate} className="rounded border border-border px-2 py-2">{gate}<span className="float-right text-yellow-400">{/^G[56] /.test(gate) ? 'REJECTED' : 'pending'}</span></div>)}</div></section></div> }
