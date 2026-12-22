import { Check, ExternalLink, X } from 'lucide-react'
import { useState } from 'react'
import { type Approval, api } from '../api'
import { useApp, useEvents } from '../context'
import { useLoad, useThrottled } from '../hooks'
import { Button, Card, Chip, Empty, ErrorBox, StatusBadge, ago, human, usd } from '../ui'

const OVERRIDABLE = new Set(['value_discrepancy', 'low_invoice_confidence', 'split_shipment_suspected'])

export default function Approvals() {
  const { tenant } = useApp()
  const [tab, setTab] = useState<'pending' | ''>('pending')
  const list = useLoad(() => api.approvals(tenant, tab), [tenant, tab])
  const [reason, setReason] = useState('')
  const refresh = useThrottled(() => void list.reload(), 1500)
  useEvents((ev) => { if (ev.type.startsWith('approval_')) refresh() })

  const items = (list.data?.items ?? []).filter((a) => !reason || a.reasons.includes(reason))
  const reasons = [...new Set((list.data?.items ?? []).flatMap((a) => a.reasons))].sort()

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold">Approvals</h1>
        <p className="text-sm text-ink-2">
          Human-in-the-loop gate. Approving mints a signed, single-purpose token per CRM write (bound to this payload, approver and
          expiry). The write MCP server re-checks the policy and refuses writes without one.
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {(['pending', ''] as const).map((t) => (
          <button key={t} onClick={() => setTab(t)} aria-pressed={tab === t}
            className={`rounded-full border px-3 py-1 text-xs ${tab === t ? 'border-accent bg-accent text-accent-ink' : 'border-line bg-surface text-ink-2'}`}>
            {t === 'pending' ? 'Pending' : 'All (history)'}
          </button>
        ))}
        <select aria-label="Filter by reason" value={reason} onChange={(e) => setReason(e.target.value)}
          className="ml-2 rounded-lg border border-line bg-surface px-2 py-1 text-xs">
          <option value="">All reasons</option>
          {reasons.map((r) => <option key={r} value={r}>{human(r)}</option>)}
        </select>
        <span className="text-xs text-ink-2">{items.length} shown</span>
      </div>
      <ErrorBox error={list.error} />
      {!list.loading && items.length === 0 && <Card><Empty>Nothing waiting for review.</Empty></Card>}
      <div className="grid gap-4 xl:grid-cols-2">
        {items.map((a) => <ApprovalCard key={a.id} a={a} onDone={() => list.reload()} />)}
      </div>
    </div>
  )
}

function ApprovalCard({ a, onDone }: { a: Approval; onDone: () => void }) {
  const p = a.proposal
  const { session, can } = useApp()
  const [comment, setComment] = useState('')
  const [override, setOverride] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const canOverride = a.reasons.some((r) => OVERRIDABLE.has(r))

  const decide = async (decision: 'approve' | 'reject') => {
    setBusy(true)
    setError(null)
    try {
      const body: Record<string, unknown> = { decision, comment }
      if (decision === 'approve' && override) body.customs_value_override_usd = Number(override)
      await api.decide(a.id, body)
      onDone()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card title={<span className="font-mono">{a.tracking}</span>}
      actions={<>
        <StatusBadge status={a.status} />
        <a href={`#/run/${a.run_id}`} className="inline-flex items-center gap-1 text-xs text-ink-2 hover:text-ink">Trajectory <ExternalLink size={12} /></a>
      </>}>
      <div className="flex flex-wrap gap-1.5">{a.reasons.map((r) => <Chip key={r}>{human(r)}</Chip>)}<span className="text-[11px] text-ink-2">{ago(a.created_at)}</span></div>
      <pre className="mt-3 whitespace-pre-wrap rounded-lg bg-surface-2 p-3 font-sans text-xs leading-relaxed">{a.summary}</pre>
      {p.review_notes?.length > 0 && (
        <ul className="mt-2 list-disc pl-5 text-xs text-ink-2">{p.review_notes.map((n: string, i: number) => <li key={i}>{n}</li>)}</ul>
      )}
      <dl className="mt-3 grid grid-cols-3 gap-2 text-xs">
        <div><dt className="text-ink-2">Consignee</dt><dd>{p.client ? `${p.client.casillero} · ${p.client.name}` : '—'}</dd></div>
        <div><dt className="text-ink-2">Declared / invoice</dt><dd className="tabular">{usd(p.declared_value_usd)} / {usd(p.invoice_value_usd)}</dd></div>
        <div><dt className="text-ink-2">Customs value</dt><dd className="tabular font-medium">{usd(p.customs_value_usd)}</dd></div>
        <div><dt className="text-ink-2">Duties</dt><dd className="tabular">{usd(p.duties?.total_duties_usd)}{p.duties?.de_minimis_applied ? ' (de minimis)' : ''}</dd></div>
        <div><dt className="text-ink-2">Billable weight</dt><dd className="tabular">{p.billing ? `${p.billing.billable_lb} lb` : '—'}</dd></div>
        <div><dt className="text-ink-2">Bill</dt><dd className="tabular font-medium">{usd(p.billing?.total_usd)}{p.billing ? ` · RD$${p.billing.total_dop.toLocaleString()}` : ''}</dd></div>
      </dl>
      {p.items?.length > 0 && (
        <table className="mt-3 w-full text-xs">
          <tbody>
            {p.items.map((it: any, i: number) => (
              <tr key={i} className="border-t border-line">
                <td className="py-1 pr-2">{it.qty}× {it.description}</td>
                <td className="pr-2 text-ink-2">{human(it.category)} · {it.hs_code} · {(it.confidence * 100).toFixed(0)}%{it.restriction !== 'none' ? ` · ${it.restriction}` : ''}</td>
                <td className="tabular text-right">{usd(it.value_usd)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {p.invoice_text && (
        <details className="mt-2">
          <summary className="cursor-pointer text-[11px] text-ink-2">Invoice as received</summary>
          <pre className="mt-1 max-h-48 overflow-auto rounded-lg bg-surface-2 p-2 text-[11px]">{p.invoice_text}</pre>
        </details>
      )}

      {a.status === 'pending' && !can('ai.approve') ? (
        <p className="mt-3 border-t border-line pt-3 text-xs text-ink-2">Your role can see this but not decide it.</p>
      ) : a.status === 'pending' ? (
        <form className="mt-4 grid grid-cols-2 gap-2 border-t border-line pt-3" onSubmit={(e) => { e.preventDefault(); void decide('approve') }}>
          <div className="text-[11px] text-ink-2">Signed by
            <div className="mt-0.5 py-1 text-sm text-ink">{session.user.full_name}</div>
          </div>
          <label className="text-[11px] text-ink-2">Customs value override (US$)
            <input value={override} onChange={(e) => setOverride(e.target.value)} disabled={!canOverride} inputMode="decimal"
              placeholder={canOverride ? String(p.customs_value_usd ?? '') : 'n/a for these reasons'} pattern="^\d+(\.\d{1,2})?$"
              className="mt-0.5 block w-full rounded-lg border border-line bg-surface px-2 py-1 text-sm text-ink disabled:opacity-50" />
          </label>
          <label className="col-span-2 text-[11px] text-ink-2">Comment (audit trail)
            <input value={comment} onChange={(e) => setComment(e.target.value)} placeholder="e.g. client sent the corrected invoice"
              className="mt-0.5 block w-full rounded-lg border border-line bg-surface px-2 py-1 text-sm text-ink" />
          </label>
          <div className="col-span-2 flex items-center gap-2">
            <Button type="submit" kind="primary" disabled={busy}><Check size={14} /> {override ? 'Approve with override' : 'Approve & bill'}</Button>
            <Button kind="danger" disabled={busy} onClick={() => void decide('reject')}><X size={14} /> Reject (hold)</Button>
          </div>
          <div className="col-span-2"><ErrorBox error={error} /></div>
        </form>
      ) : a.decision ? (
        <p className="mt-3 border-t border-line pt-3 text-xs text-ink-2">
          {String(a.decision.approver)} → <strong className="text-ink">{String(a.decision.decision)}</strong>
          {a.decision.comment ? ` — “${String(a.decision.comment)}”` : ''} · {a.decided_at && ago(a.decided_at)}
        </p>
      ) : null}
    </Card>
  )
}
