import { ArrowLeft, RotateCcw } from 'lucide-react'
import { useEffect, useState } from 'react'
import { type RunDetail as Run, type Step, api, sseUrl } from '../api'
import Trajectory, { type GraphSpec } from '../components/Trajectory'
import { useLoad, useThrottled } from '../hooks'
import { Button, Card, Chip, ErrorBox, JsonView, StatusBadge, human, ms, usd } from '../ui'

let graphCache: GraphSpec | null = null
const loadGraph = async () => (graphCache ??= (await api.system()).graph as GraphSpec)

interface TimelineItem { ts: string; type: string; node: string | null; text: string }

function eventText(type: string, data: Record<string, any>): string {
  switch (type) {
    case 'node_started': return `${data.label ?? ''} started`
    case 'node_completed': return `${data.status}: ${data.summary ?? ''}`
    case 'tool_call': return `MCP ${data.server}.${data.tool} ${data.ok ? 'ok' : data.code ?? 'error'} (${ms(data.latency_ms)})`
    case 'llm_call': return `LLM ${data.task} → ${data.provider}:${data.model}${data.fallback ? ' (fallback)' : ''} ${ms(data.latency_ms)}`
    case 'approval_requested': return `approval requested: ${(data.reasons ?? []).map(human).join(', ')}`
    case 'approval_decided': return `${data.approver} → ${data.decision}${data.customs_value_override_usd ? ` (override ${usd(data.customs_value_override_usd)})` : ''}`
    case 'run_completed': return `run ${data.status} · ${human(data.outcome)}`
    case 'run_interrupted': return 'paused for human review'
    case 'run_failed': return `failed: ${data.error}`
    case 'run_started': return 'run started'
    default: return type
  }
}

export default function RunDetail({ runId }: { runId: string }) {
  const run = useLoad<Run>(() => api.run(runId), [runId])
  const graph = useLoad<GraphSpec>(loadGraph, [])
  const [selected, setSelected] = useState<string | null>(null)
  const [runningNode, setRunningNode] = useState<string | null>(null)
  const [timeline, setTimeline] = useState<TimelineItem[]>([])
  const [streamState, setStreamState] = useState<'connecting' | 'live' | 'closed'>('connecting')
  const refetch = useThrottled(() => void run.reload(), 400)

  // SSE: the server replays recorded steps, then streams live node/tool/LLM events for this run
  useEffect(() => {
    const es = new EventSource(sseUrl(`/v1/runs/${runId}/events`))
    const add = (type: string) => (m: MessageEvent) => {
      const ev = JSON.parse(m.data)
      const data = ev.data ?? {}
      if (type === 'step') {
        setTimeline((t) => [...t, { ts: data.started_at, type: 'step', node: data.node, text: `#${data.index + 1} ${data.label}: ${data.summary}` }])
        return
      }
      if (type === 'node_started') setRunningNode(ev.node)
      if (type === 'node_completed' || type.startsWith('run_')) setRunningNode(null)
      setTimeline((t) => [...t, { ts: ev.ts, type, node: ev.node, text: eventText(type, data) }])
      if (type !== 'tool_call' && type !== 'llm_call') refetch()
    }
    es.addEventListener('hello', () => setStreamState('live'))
    for (const t of ['step', 'node_started', 'node_completed', 'tool_call', 'llm_call', 'approval_requested', 'approval_decided',
      'run_started', 'run_completed', 'run_interrupted', 'run_failed']) es.addEventListener(t, add(t) as EventListener)
    es.onerror = () => setStreamState(es.readyState === EventSource.CLOSED ? 'closed' : 'connecting')
    return () => es.close()
  }, [runId, refetch])

  const r = run.data
  const steps = r?.steps ?? []
  // follow the newest step until the user picks a node
  const current = selected ?? steps[steps.length - 1]?.node ?? null

  const nodeSteps = steps.filter((s) => s.node === current)
  const st = r?.state ?? {}

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <a href="#/runs" className="inline-flex items-center gap-1 text-sm text-ink-2 hover:text-ink"><ArrowLeft size={15} /> Runs</a>
        <h1 className="font-mono text-lg font-semibold">{r?.tracking ?? runId}</h1>
        {r && <StatusBadge status={r.status} />}
        {r?.outcome && <Chip>{human(r.outcome)}</Chip>}
        <span className="text-xs text-ink-2">{runId} · SSE {streamState}</span>
        <div className="ml-auto flex gap-2">
          {r?.status === 'awaiting_approval' && <a href="#/approvals"><Button kind="primary">Review in approvals</Button></a>}
          {r?.status === 'failed' && (
            <Button onClick={async () => { await api.retry(runId); refetch() }}><RotateCcw size={14} /> Retry from checkpoint</Button>
          )}
        </div>
      </div>
      <ErrorBox error={run.error || graph.error} />

      <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_420px]">
        <Card title="Trajectory" pad={false}
          actions={<span className="text-[11px] text-ink-2">solid = path taken · dashed boxes = MCP tool calls · click a node</span>}>
          {graph.data ? (
            <Trajectory graph={graph.data} steps={steps} runningNode={runningNode} selected={current} onSelect={setSelected} />
          ) : <div className="h-[760px]" />}
        </Card>

        <div className="space-y-4">
          <Card title={current ? `Agent: ${graph.data?.nodes.find((n) => n.id === current)?.label ?? current}` : 'Agent'}>
            {current && <p className="mb-3 text-xs text-ink-2">{graph.data?.nodes.find((n) => n.id === current)?.description}</p>}
            {nodeSteps.length === 0 && <p className="text-sm text-ink-2">This agent was not visited in this run.</p>}
            {nodeSteps.map((s) => <StepDetail key={s.id} step={s} />)}
          </Card>
          <Card title="Package facts">
            <dl className="grid grid-cols-2 gap-x-3 gap-y-2 text-xs">
              <dt className="text-ink-2">Consignee</dt><dd>{st.client ? `${st.client.casillero} · ${st.client.name}` : '—'}</dd>
              <dt className="text-ink-2">Carrier</dt><dd>{st.carrier ?? '—'}</dd>
              <dt className="text-ink-2">Declared</dt><dd className="tabular">{usd(st.declared_value_usd)}</dd>
              <dt className="text-ink-2">Invoice</dt><dd className="tabular">{usd(st.invoice_value_usd)}{st.invoice ? ` · conf ${st.invoice.confidence}` : ''}</dd>
              <dt className="text-ink-2">Customs value</dt><dd className="tabular font-medium">{usd(st.customs_value_usd)} <span className="text-ink-2">({st.value_source ?? '—'})</span></dd>
              <dt className="text-ink-2">Duties</dt><dd className="tabular">{usd(st.duties?.total_duties_usd)}{st.duties?.de_minimis_applied ? ' · de minimis' : ''}</dd>
              <dt className="text-ink-2">Bill</dt><dd className="tabular font-medium">{usd(st.billing?.total_usd)}{st.billing ? ` · RD$${st.billing.total_dop?.toLocaleString()}` : ''}</dd>
              {st.billing_invoice && (<><dt className="text-ink-2">Charge sheet</dt><dd>{st.billing_invoice.number}</dd></>)}
              {st.hold && (<><dt className="text-ink-2">Hold</dt><dd>{human(st.hold.reason)} — {st.hold.note}</dd></>)}
            </dl>
            {st.items?.length > 0 && (
              <table className="mt-3 w-full text-xs">
                <thead className="text-ink-2"><tr><th className="py-1 text-left font-medium">Item</th><th className="text-left font-medium">Category</th><th className="text-right font-medium">Value</th></tr></thead>
                <tbody>
                  {st.items.map((it: any, i: number) => (
                    <tr key={i} className="border-t border-line">
                      <td className="py-1 pr-2">{it.qty}× {it.description}</td>
                      <td className="pr-2">{human(it.category)} <span className="text-ink-2">{it.hs_code} · {(it.confidence * 100).toFixed(0)}%</span>{it.restriction !== 'none' && <> · <Chip>{it.restriction}</Chip></>}</td>
                      <td className="tabular text-right">{usd(it.value_usd)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {st.notification && <p className="mt-3 rounded-lg bg-surface-2 p-2 text-xs"><span className="text-ink-2">Client notification (es-DO): </span>{st.notification}</p>}
          </Card>
          <Card title="Event timeline" pad={false}>
            <ol className="max-h-[300px] divide-y divide-line overflow-auto text-[11px]">
              {timeline.map((t, i) => (
                <li key={i} className="flex gap-2 px-3 py-1.5">
                  <span className="tabular shrink-0 text-ink-2">{new Date(t.ts).toLocaleTimeString()}</span>
                  <span className="shrink-0 font-mono text-ink-2">{t.type}</span>
                  <span className="min-w-0 break-words text-ink">{t.text}</span>
                </li>
              ))}
            </ol>
          </Card>
        </div>
      </div>
    </div>
  )
}

function StepDetail({ step }: { step: Step }) {
  return (
    <div className="mb-4 space-y-2 border-b border-line pb-4 last:mb-0 last:border-0 last:pb-0">
      <div className="flex items-center gap-2 text-xs">
        <span className="tabular text-ink-2">#{step.index + 1}</span>
        <StatusBadge status={step.status} label={step.status === 'interrupt' ? 'Human review' : step.status === 'hold' ? 'Hold' : 'OK'} />
        <span className="tabular text-ink-2">{ms(step.duration_ms)}</span>
        {step.next && <span className="text-ink-2">→ {step.next}</span>}
      </div>
      <p className="text-sm">{step.summary}</p>
      {step.tool_calls.length > 0 && (
        <div>
          <h4 className="mb-1 text-[11px] font-medium text-ink-2">MCP tool calls</h4>
          <ul className="space-y-1">
            {step.tool_calls.map((c, i) => (
              <li key={i} className="rounded-md bg-surface-2 px-2 py-1 text-[11px]">
                <div className="flex justify-between gap-2">
                  <span className="font-mono">{c.server}.{c.tool}</span>
                  <span className="tabular text-ink-2">{c.ok ? 'ok' : c.code ?? 'error'} · {ms(c.latency_ms)}</span>
                </div>
                <div className="truncate text-ink-2" title={JSON.stringify(c.args)}>{JSON.stringify(c.args)}</div>
              </li>
            ))}
          </ul>
        </div>
      )}
      {step.llm_calls.length > 0 && (
        <div>
          <h4 className="mb-1 text-[11px] font-medium text-ink-2">Model router</h4>
          <ul className="space-y-1">
            {step.llm_calls.map((c, i) => (
              <li key={i} className="rounded-md bg-surface-2 px-2 py-1 text-[11px]">
                <div className="flex justify-between gap-2">
                  <span>{c.task} → <strong>{c.provider}:{c.model}</strong>{c.fallback ? ' (fallback)' : ''}</span>
                  <span className="tabular text-ink-2">{ms(c.latency_ms)} · ${c.cost_usd.toFixed(5)}</span>
                </div>
                {c.attempts.length > 1 && (
                  <div className="text-ink-2">{c.attempts.map((a) => `${a.provider}${a.ok ? ' ✓' : ` ✗ ${a.error ?? ''}`}`).join(' → ')}</div>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
      <details>
        <summary className="cursor-pointer text-[11px] text-ink-2">Output</summary>
        <JsonView value={step.output} max={220} />
      </details>
    </div>
  )
}
