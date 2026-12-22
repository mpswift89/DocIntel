import type { RunSummary } from '../api'
import { Chip, Empty, StatusBadge, ago, human, ms, usd } from '../ui'

export default function RunTable({ runs, empty = 'No runs' }: { runs: RunSummary[]; empty?: string }) {
  if (!runs.length) return <Empty>{empty}</Empty>
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-sm">
        <thead className="text-xs text-ink-2">
          <tr className="border-b border-line">
            <th className="px-3 py-2 font-medium">Tracking</th>
            <th className="px-3 py-2 font-medium">Casillero</th>
            <th className="px-3 py-2 font-medium">Status</th>
            <th className="px-3 py-2 font-medium">Why</th>
            <th className="px-3 py-2 text-right font-medium">Customs</th>
            <th className="px-3 py-2 text-right font-medium">Bill</th>
            <th className="px-3 py-2 text-right font-medium">Run time</th>
            <th className="px-3 py-2 text-right font-medium">Updated</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => (
            <tr key={r.id} className="cursor-pointer border-b border-line last:border-0 hover:bg-surface-2"
              onClick={() => { location.hash = `/run/${r.id}` }}>
              <td className="px-3 py-2">
                <a href={`#/run/${r.id}`} className="font-mono text-xs text-ink hover:underline">{r.tracking}</a>
              </td>
              <td className="px-3 py-2 text-xs">
                {r.casillero ?? <span className="text-ink-2">—</span>}
                {r.client_name && <div className="text-[11px] text-ink-2">{r.client_name}</div>}
              </td>
              <td className="px-3 py-2"><StatusBadge status={r.status} /></td>
              <td className="px-3 py-2">
                <div className="flex flex-wrap gap-1">
                  {r.hold_reason && <Chip>{human(r.hold_reason)}</Chip>}
                  {r.review_reasons.map((x) => <Chip key={x}>{human(x)}</Chip>)}
                  {r.status === 'completed' && !r.review_reasons.length && <span className="text-xs text-ink-2">{human(r.outcome)}</span>}
                  {r.error && <span className="text-xs text-ink-2" title={r.error}>{r.error.slice(0, 60)}</span>}
                </div>
              </td>
              <td className="tabular px-3 py-2 text-right text-xs">{usd(r.customs_value_usd)}</td>
              <td className="tabular px-3 py-2 text-right text-xs">{usd(r.billing_total_usd)}</td>
              <td className="tabular px-3 py-2 text-right text-xs text-ink-2">{ms(r.duration_ms)}</td>
              <td className="px-3 py-2 text-right text-xs text-ink-2">{ago(r.updated_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
