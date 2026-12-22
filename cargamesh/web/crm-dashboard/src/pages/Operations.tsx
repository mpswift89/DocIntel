import { Banknote, ClipboardCheck, Cpu, PackageCheck, PauseCircle, Timer } from 'lucide-react'
import { useState } from 'react'
import { type AgentEvent, api } from '../api'
import RunTable from '../components/RunTable'
import { useApp, useEvents } from '../context'
import { useLoad, useThrottled } from '../hooks'
import { BarList, Card, ErrorBox, StatTile, StatusMeter, StatusBadge, ago, human, ms, num, usd } from '../ui'

const FEED_TYPES = new Set(['run_completed', 'run_interrupted', 'run_failed', 'approval_requested', 'approval_decided', 'batch_created'])

function describe(ev: AgentEvent): { status: string; text: string } {
  const d = ev.data
  switch (ev.type) {
    case 'run_completed':
      return d.status === 'held'
        ? { status: 'held', text: `${d.tracking} held — ${human(d.hold_reason)}` }
        : { status: 'completed', text: `${d.tracking} ${human(d.outcome)}${d.billing_total_usd ? ` · ${usd(d.billing_total_usd)}` : ''}` }
    case 'run_interrupted':
      return { status: 'awaiting_approval', text: `Run needs review: ${(d.reasons ?? []).map(human).join(', ')}` }
    case 'run_failed':
      return { status: 'failed', text: `Run failed at ${d.node}: ${String(d.error).slice(0, 80)}` }
    case 'approval_requested':
      return { status: 'pending', text: `${d.tracking} sent to approvals (${(d.reasons ?? []).map(human).join(', ')})` }
    case 'approval_decided':
      return { status: d.decision === 'approve' ? 'approved' : 'rejected', text: `${d.approver} ${d.decision === 'approve' ? 'approved' : 'rejected'} ${d.approval_id}` }
    case 'batch_created':
      return { status: 'queued', text: `Batch ${d.batch_id} started — ${d.total} scans (${human(d.source)})` }
    default:
      return { status: 'queued', text: ev.type }
  }
}

export default function Operations() {
  const { tenant } = useApp()
  const metrics = useLoad(() => api.metrics(tenant), [tenant])
  const stats = useLoad(() => api.crmStats(tenant), [tenant])
  const recent = useLoad(() => api.runs(tenant, undefined, undefined, 12), [tenant])
  const [feed, setFeed] = useState<AgentEvent[]>([])
  const refresh = useThrottled(() => { void metrics.reload(); void stats.reload(); void recent.reload() }, 1500)

  useEvents((ev) => {
    if (!FEED_TYPES.has(ev.type)) return
    setFeed((f) => [ev, ...f].slice(0, 60))
    refresh()
  })

  const m = metrics.data
  const s = stats.data
  const outcomes = Object.entries(m?.by_outcome ?? {}).filter(([k]) => k !== 'pending')
    .map(([k, v]) => ({ key: k, label: human(k), value: v })).sort((a, b) => b.value - a.value)
  const holds = Object.entries(s?.holds_by_reason ?? {}).map(([k, v]) => ({ key: k, label: human(k), value: v })).sort((a, b) => b.value - a.value)

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-semibold">Operations</h1>
        <p className="text-sm text-ink-2">Miami warehouse → pre-alerta match → invoice → customs → billing, live.</p>
      </div>
      <ErrorBox error={metrics.error || stats.error} />
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
        <StatTile icon={PackageCheck} label="Received (24h)" value={num(s?.received_24h)} hint={`${num(s?.invoices_24h)} with invoice`} />
        <StatTile icon={ClipboardCheck} label="Awaiting approval" value={num(s?.by_status.awaiting_approval ?? 0)} hint={<a className="underline" href="#/approvals">Open queue</a>} />
        <StatTile icon={PauseCircle} label="On hold" value={num(s?.by_status.on_hold ?? 0)} hint="client action needed" />
        <StatTile icon={Banknote} label="Billed (24h)" value={s ? usd(s.billed_usd_24h) : '—'} hint={`${num(s?.by_status.ready_for_dispatch ?? 0)} ready for dispatch`} />
        <StatTile icon={Timer} label="Avg agent run" value={ms(m?.avg_duration_ms)} hint={`${num(m?.total)} runs`} />
        <StatTile icon={Cpu} label="Tool calls (MCP)" value={num(m?.tool_calls)} hint={`LLM spend ${m ? `US$${m.llm_cost_usd.toFixed(4)}` : '—'}`} />
      </div>

      <div className="grid gap-5 lg:grid-cols-3">
        <Card title="Agent run status" className="lg:col-span-2">
          <StatusMeter byStatus={m?.by_status ?? {}} total={m?.total ?? 0} />
          <div className="mt-5 grid gap-6 md:grid-cols-2">
            <div>
              <h3 className="mb-2 text-xs font-medium text-ink-2">Outcomes (runs)</h3>
              <BarList data={outcomes} />
            </div>
            <div>
              <h3 className="mb-2 text-xs font-medium text-ink-2">Packages on hold by reason (CRM)</h3>
              <BarList data={holds} empty="Nothing on hold" />
            </div>
          </div>
        </Card>
        <Card title="Live feed" pad={false}>
          <ul className="max-h-[340px] divide-y divide-line overflow-auto" aria-live="polite">
            {feed.length === 0 && <li className="px-4 py-8 text-center text-sm text-ink-2">Waiting for events… start a batch.</li>}
            {feed.map((ev, i) => {
              const d = describe(ev)
              return (
                <li key={`${ev.ts}-${i}`} className="flex items-start gap-2 px-4 py-2">
                  <StatusBadge status={d.status} label=" " />
                  <div className="min-w-0 flex-1">
                    {ev.run_id ? <a className="block truncate text-xs text-ink hover:underline" href={`#/run/${ev.run_id}`}>{d.text}</a>
                      : <span className="block truncate text-xs text-ink">{d.text}</span>}
                    <span className="text-[11px] text-ink-2">{ago(ev.ts)}</span>
                  </div>
                </li>
              )
            })}
          </ul>
        </Card>
      </div>

      <Card title="Latest runs" pad={false} actions={<a href="#/runs" className="text-xs text-ink-2 hover:text-ink">All runs →</a>}>
        <RunTable runs={recent.data?.items ?? []} empty="No runs yet — go to Batch ingest to process the demo manifest." />
      </Card>
    </div>
  )
}
