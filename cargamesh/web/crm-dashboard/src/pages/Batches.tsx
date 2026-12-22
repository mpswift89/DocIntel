import { FileStack, Play, ScanLine, Sparkles } from 'lucide-react'
import { useState } from 'react'
import { api } from '../api'
import { useApp, useEvents } from '../context'
import { useLoad, useThrottled } from '../hooks'
import { Button, Card, Chip, Empty, ErrorBox, StatusMeter, ago, human, ms, num, pct } from '../ui'

export default function Batches() {
  const { tenant } = useApp()
  const batches = useLoad(() => api.batches(tenant), [tenant])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [count, setCount] = useState(40)
  const [limit, setLimit] = useState(250)
  const refresh = useThrottled(() => void batches.reload(), 800)
  useEvents((ev) => { if (ev.batch_id) refresh() })

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true)
    setError(null)
    try { await fn(); await batches.reload() } catch (e) { setError(e instanceof Error ? e.message : String(e)) } finally { setBusy(false) }
  }

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold">Batch ingest</h1>
        <p className="text-sm text-ink-2">
          Each scan is published to the <code>package.ingest</code> topic (in-memory locally, Pub/Sub on GCP) and processed
          concurrently by the agent graph. Progress streams back over the WebSocket.
        </p>
      </div>
      <div className="grid gap-4 lg:grid-cols-3">
        <Card title={<span className="inline-flex items-center gap-1.5"><FileStack size={15} /> Demo manifest</span>}>
          <p className="text-xs text-ink-2">The Miami warehouse scan file from <code>data/seed/batches/demo_batch.jsonl</code>: 250 scans with clean, messy, restricted, prohibited and unidentified cases mixed in.</p>
          <div className="mt-3 flex items-center gap-2">
            <label className="text-xs text-ink-2">Scans <input type="number" min={1} max={250} value={limit} onChange={(e) => setLimit(Number(e.target.value))}
              className="ml-1 w-20 rounded-lg border border-line bg-surface px-2 py-1 text-sm text-ink" /></label>
            <Button kind="primary" disabled={busy} onClick={() => run(() => api.demoBatch(tenant, limit))}><Play size={14} /> Process</Button>
          </div>
          <p className="mt-2 text-[11px] text-ink-2">Demo scans carry Ruta Azul casilleros. Under other tenants most of them end up as unidentified-consignee holds, which is the expected result.</p>
        </Card>
        <Card title={<span className="inline-flex items-center gap-1.5"><Sparkles size={15} /> Synthetic arrivals</span>}>
          <p className="text-xs text-ink-2">Generates fresh pre-alertas (with clean or messy invoices) for this tenant's clients through the CRM adapter, then the matching warehouse scans.</p>
          <div className="mt-3 flex items-center gap-2">
            <label className="text-xs text-ink-2">Packages <input type="number" min={1} max={500} value={count} onChange={(e) => setCount(Number(e.target.value))}
              className="ml-1 w-20 rounded-lg border border-line bg-surface px-2 py-1 text-sm text-ink" /></label>
            <Button kind="primary" disabled={busy} onClick={() => run(() => api.syntheticBatch(tenant, count))}><Play size={14} /> Generate & process</Button>
          </div>
        </Card>
        <SingleScan />
      </div>
      <ErrorBox error={error || batches.error} />
      <Card title="Batches" pad={false}>
        {(batches.data?.items ?? []).length === 0 ? <Empty>No batches yet for this tenant.</Empty> : (
          <ul className="divide-y divide-line">
            {batches.data!.items.map((b) => (
              <li key={b.id} className="grid gap-3 px-4 py-3 md:grid-cols-[220px_1fr_260px]">
                <div>
                  <a href={`#/runs`} className="font-mono text-xs">{b.id}</a>
                  <div className="text-xs text-ink-2">{human(b.source)} · {ago(b.created_at)}</div>
                  <div className="mt-1 text-xs"><span className="tabular font-medium">{num(b.finished)}</span> / {num(b.total)} done · {pct(b.progress)}</div>
                </div>
                <StatusMeter byStatus={b.by_status} total={b.total} />
                <div className="flex flex-wrap content-start gap-1 text-[11px]">
                  <Chip>avg {ms(b.avg_duration_ms)}/run</Chip>
                  <Chip>{num(b.tool_calls)} MCP calls</Chip>
                  <Chip>LLM US${b.llm_cost_usd.toFixed(4)}</Chip>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  )
}

function SingleScan() {
  const { tenant, session, go } = useApp()
  const prefix = session.tenant.casillero_prefix
  const [tracking, setTracking] = useState('')
  const [label, setLabel] = useState(`${prefix} 10001 / 8400 NW 25TH ST DORAL FL`)
  const [weight, setWeight] = useState('2.4')
  const [error, setError] = useState<string | null>(null)
  return (
    <Card title={<span className="inline-flex items-center gap-1.5"><ScanLine size={15} /> Single scan</span>}>
      <form className="space-y-2" onSubmit={async (e) => {
        e.preventDefault()
        setError(null)
        try {
          const { run_id } = await api.submitScan({ tenant_id: tenant, tracking, consignee_label: label, weight_lb: Number(weight), length_in: 12, width_in: 9, height_in: 4 })
          go(`/run/${run_id}`)
        } catch (err) { setError(err instanceof Error ? err.message : String(err)) }
      }}>
        <input required value={tracking} onChange={(e) => setTracking(e.target.value)} placeholder="Tracking (e.g. 1Z999AA10123456784)"
          aria-label="Tracking" className="w-full rounded-lg border border-line bg-surface px-2 py-1 font-mono text-xs" />
        <input required value={label} onChange={(e) => setLabel(e.target.value)} aria-label="Consignee label"
          className="w-full rounded-lg border border-line bg-surface px-2 py-1 text-xs" />
        <div className="flex items-center gap-2">
          <label className="text-xs text-ink-2">lb <input value={weight} onChange={(e) => setWeight(e.target.value)} inputMode="decimal"
            className="ml-1 w-16 rounded-lg border border-line bg-surface px-2 py-1 text-sm text-ink" /></label>
          <Button type="submit">Scan & watch</Button>
        </div>
        <ErrorBox error={error} />
      </form>
    </Card>
  )
}
