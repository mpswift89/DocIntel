import { Search } from 'lucide-react'
import { useState } from 'react'
import { api } from '../api'
import { useApp, useEvents } from '../context'
import { useLoad, useThrottled } from '../hooks'
import { Card, Chip, Empty, ErrorBox, StatusBadge, ago, human, usd } from '../ui'

const STATUSES = ['', 'received_mia', 'awaiting_approval', 'on_hold', 'valued', 'ready_for_dispatch']

export default function Packages() {
  const { tenant } = useApp()
  const [status, setStatus] = useState('')
  const [q, setQ] = useState('')
  const [query, setQuery] = useState('')
  const pk = useLoad(() => api.packages(tenant, status || undefined, query || undefined, 200), [tenant, status, query])
  const refresh = useThrottled(() => void pk.reload(), 3000)
  useEvents((ev) => { if (ev.type === 'run_completed' || ev.type === 'run_interrupted') refresh() })
  const rows = pk.data?.items ?? []

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold">Packages</h1>
        <p className="text-sm text-ink-2">Read through the <code>mcp-crm-read</code> server, against whichever CRM adapter is configured.</p>
      </div>
      <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); setQuery(q.trim()) }}>
        <label className="relative">
          <span className="sr-only">Search</span>
          <Search size={14} className="absolute left-2 top-2 text-ink-2" aria-hidden />
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Tracking, casillero, merchant…"
            className="w-72 rounded-lg border border-line bg-surface py-1.5 pl-7 pr-2 text-sm" />
        </label>
        <select aria-label="Status" value={status} onChange={(e) => setStatus(e.target.value)}
          className="rounded-lg border border-line bg-surface px-2 py-1.5 text-sm">
          {STATUSES.map((s) => <option key={s} value={s}>{s ? human(s) : 'All statuses'}</option>)}
        </select>
        <span className="text-xs text-ink-2">{rows.length} packages</span>
      </form>
      <ErrorBox error={pk.error} />
      <Card pad={false}>
        {rows.length === 0 ? <Empty>{pk.loading ? 'Loading…' : 'No packages'}</Empty> : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="text-xs text-ink-2">
                <tr className="border-b border-line">
                  {['Tracking', 'Casillero', 'Status', 'Merchant / categories', 'Weight', 'Customs', 'Duties', 'Bill', 'Received'].map((h, i) => (
                    <th key={h} className={`px-3 py-2 font-medium ${i >= 4 && i <= 7 ? 'text-right' : ''}`}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.map((p) => (
                  <tr key={p.id} className="border-b border-line last:border-0">
                    <td className="px-3 py-2 font-mono text-xs">{p.tracking}<div className="font-sans text-[11px] text-ink-2">{p.carrier}</div></td>
                    <td className="px-3 py-2 text-xs">{p.casillero ?? '—'}</td>
                    <td className="px-3 py-2"><StatusBadge status={p.status} />{p.hold_reason && <div className="mt-1"><Chip>{human(p.hold_reason)}</Chip></div>}</td>
                    <td className="px-3 py-2 text-xs">{p.merchant}<div className="flex flex-wrap gap-1">{p.categories.map((c) => <Chip key={c}>{human(c)}</Chip>)}</div></td>
                    <td className="tabular px-3 py-2 text-right text-xs">{p.weight_lb} lb{p.billable_lb ? <div className="text-ink-2">bill {p.billable_lb} lb</div> : null}</td>
                    <td className="tabular px-3 py-2 text-right text-xs">{usd(p.customs_value_usd)}</td>
                    <td className="tabular px-3 py-2 text-right text-xs">{usd(p.duties_usd)}</td>
                    <td className="tabular px-3 py-2 text-right text-xs font-medium">{usd(p.billing_total_usd)}</td>
                    <td className="px-3 py-2 text-xs text-ink-2">{ago(p.received_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  )
}
