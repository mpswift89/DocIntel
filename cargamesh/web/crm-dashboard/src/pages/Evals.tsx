import { useState } from 'react'
import { api } from '../api'
import { useLoad } from '../hooks'
import { BarList, Card, Chip, ErrorBox, StatTile, StatusBadge, human, ms, pct } from '../ui'

export default function Evals() {
  const rep = useLoad(() => api.evals(), [])
  const [onlyFails, setOnlyFails] = useState(false)
  const [showAllTags, setShowAllTags] = useState(false)
  const r = rep.data
  if (rep.error) return (
    <div className="space-y-3">
      <h1 className="text-xl font-semibold">Evals</h1>
      <ErrorBox error={rep.error} />
      <p className="text-sm text-ink-2">Run <code>make evals</code> (rules profile) or <code>make bench</code> (rules vs Ollama), then reload.</p>
    </div>
  )
  if (!r) return null
  const s = r.summary
  const checks = Object.entries(r.checks as Record<string, { passed: number; total: number; accuracy: number }>)
    .map(([k, v]) => ({ key: k, label: human(k), value: v.accuracy, hint: `${v.passed}/${v.total}` }))
    .sort((a, b) => a.value - b.value)
  const tags = Object.entries(r.by_tag as Record<string, { passed: number; total: number; pass_rate: number }>)
    .map(([k, v]) => ({ key: k, label: human(k), value: v.pass_rate, hint: `${v.passed}/${v.total}` }))
    .sort((a, b) => a.value - b.value || a.label.localeCompare(b.label))
  const cases = (r.cases as any[]).filter((c) => !onlyFails || !c.passed)

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-semibold">Evals</h1>
        <p className="text-sm text-ink-2">
          {s.cases} golden DR-courier edge cases run through the full agent graph, the real MCP servers and the CRM API. Profile <Chip>{r.profile}</Chip> ·
          transport <Chip>{r.transport}</Chip> · rules <Chip>{r.rules_version}</Chip> · {new Date(r.created_at).toLocaleString()}
        </p>
      </div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7">
        <StatTile label="Pass rate" value={pct(s.pass_rate)} hint={`${s.passed}/${s.cases} cases`} />
        <StatTile label="HITL precision" value={pct(s.hitl_precision)} hint="flagged runs that should be" />
        <StatTile label="HITL recall" value={pct(s.hitl_recall)} hint="risky runs caught" />
        <StatTile label="Straight-through" value={pct(s.straight_through_rate)} hint="no human touch" />
        <StatTile label="Latency p50 / p95" value={ms(s.latency_p50_ms)} hint={`p95 ${ms(s.latency_p95_ms)}`} />
        <StatTile label="LLM fallback rate" value={pct(s.llm_fallback_rate)} hint={`${s.llm_calls} routed calls`} />
        <StatTile label="LLM spend" value={`US$${s.llm_cost_usd.toFixed(4)}`} hint={`${s.tool_calls} MCP calls`} />
      </div>

      {r.benchmark && (
        <Card title="Routing-profile benchmark" pad={false}>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-xs text-ink-2">
                <tr className="border-b border-line">
                  <th className="px-3 py-2 text-left font-medium">Profile</th>
                  {['Pass rate', 'HITL precision', 'HITL recall', 'Straight-through', 'p50', 'p95', 'Fallback', 'Spend'].map((h) => (
                    <th key={h} className="px-3 py-2 text-right font-medium">{h}</th>
                  ))}
                  <th className="px-3 py-2 text-left font-medium">Failed cases</th>
                </tr>
              </thead>
              <tbody>
                {r.benchmark.profiles.map((p: any) => (
                  <tr key={p.profile} className="border-b border-line last:border-0">
                    <td className="px-3 py-2"><Chip>{p.profile}</Chip></td>
                    <td className="tabular px-3 py-2 text-right">{pct(p.summary.pass_rate)}</td>
                    <td className="tabular px-3 py-2 text-right">{pct(p.summary.hitl_precision)}</td>
                    <td className="tabular px-3 py-2 text-right">{pct(p.summary.hitl_recall)}</td>
                    <td className="tabular px-3 py-2 text-right">{pct(p.summary.straight_through_rate)}</td>
                    <td className="tabular px-3 py-2 text-right">{ms(p.summary.latency_p50_ms)}</td>
                    <td className="tabular px-3 py-2 text-right">{ms(p.summary.latency_p95_ms)}</td>
                    <td className="tabular px-3 py-2 text-right">{pct(p.summary.llm_fallback_rate)}</td>
                    <td className="tabular px-3 py-2 text-right">US${p.summary.llm_cost_usd.toFixed(4)}</td>
                    <td className="px-3 py-2 text-xs">{p.failed_cases.length ? p.failed_cases.join(', ') : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      <div className="grid gap-5 lg:grid-cols-2">
        <Card title="Accuracy by check"><BarList data={checks} format={pct} domainMax={1} share={false} /></Card>
        <Card title="Pass rate by scenario tag">
          <BarList data={showAllTags ? tags : tags.filter((t) => t.value < 1)} format={pct} domainMax={1} share={false} empty="Every scenario tag passes 100%." />
          {tags.some((t) => t.value === 1) && (
            <button className="mt-2 text-xs text-ink-2 underline" onClick={() => setShowAllTags((v) => !v)}>
              {showAllTags ? 'Show only imperfect tags' : `+ ${tags.filter((t) => t.value === 1).length} tags at 100%`}
            </button>
          )}
        </Card>
      </div>

      <Card title="Cases" pad={false} actions={
        <label className="flex items-center gap-1.5 text-xs text-ink-2">
          <input type="checkbox" checked={onlyFails} onChange={(e) => setOnlyFails(e.target.checked)} /> failures only
        </label>}>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="text-xs text-ink-2">
              <tr className="border-b border-line">
                <th className="px-3 py-2 font-medium">Case</th><th className="px-3 py-2 font-medium">Scenario</th>
                <th className="px-3 py-2 font-medium">Result</th><th className="px-3 py-2 font-medium">Pipeline outcome</th>
                <th className="px-3 py-2 text-right font-medium">Checks</th><th className="px-3 py-2 text-right font-medium">Time</th>
              </tr>
            </thead>
            <tbody>
              {cases.map((c) => (
                <tr key={c.id} className="border-b border-line align-top last:border-0">
                  <td className="px-3 py-2 font-mono text-xs">{c.id}</td>
                  <td className="px-3 py-2 text-xs">{c.title}<div className="mt-1 flex flex-wrap gap-1">{c.tags.map((t: string) => <Chip key={t}>{t}</Chip>)}</div></td>
                  <td className="px-3 py-2">
                    <StatusBadge status={c.passed ? 'completed' : 'failed'} label={c.passed ? 'Pass' : 'Fail'} />
                    {c.failures.map((f: any, i: number) => (
                      <div key={i} className="mt-1 text-[11px] text-ink-2">{f.check}: expected <code>{JSON.stringify(f.expected)}</code>, got <code>{JSON.stringify(f.actual)}</code></div>
                    ))}
                    {c.error && <div className="mt-1 text-[11px] text-ink-2">{c.error}</div>}
                  </td>
                  <td className="px-3 py-2 text-xs">
                    {human(c.actual.status)}{c.after_decision ? ` → ${human(c.after_decision.status)} (${human(c.after_decision.outcome)})` : ''}
                    {c.actual.hold_reason && <div className="text-ink-2">{human(c.actual.hold_reason)}</div>}
                    {c.actual.review_reasons.length > 0 && <div className="text-ink-2">{c.actual.review_reasons.map(human).join(', ')}</div>}
                  </td>
                  <td className="tabular px-3 py-2 text-right text-xs">{c.checks}</td>
                  <td className="tabular px-3 py-2 text-right text-xs text-ink-2">{ms(c.duration_ms)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  )
}
