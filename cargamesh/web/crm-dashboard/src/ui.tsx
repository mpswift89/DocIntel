import {
  AlertOctagon, CheckCircle2, CircleDashed, Hourglass, Loader2, PauseCircle, XCircle, type LucideIcon,
} from 'lucide-react'
import { type ReactNode, useState } from 'react'

// ----------------------------------------------------------------------------- formatting
export const usd = (v: number | null | undefined) =>
  v === null || v === undefined ? '—' : `US$${v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
export const num = (v: number | null | undefined) => (v === null || v === undefined ? '—' : v.toLocaleString('en-US'))
export const pct = (v: number) => `${(v * 100).toFixed(v === 1 || v === 0 ? 0 : 1)}%`
export const human = (s: string | null | undefined) => (s ? s.replace(/_/g, ' ') : '—')
export const ago = (iso: string) => {
  const s = (Date.now() - new Date(iso).getTime()) / 1000
  if (s < 60) return `${Math.max(0, Math.round(s))}s ago`
  if (s < 3600) return `${Math.round(s / 60)}m ago`
  if (s < 86400) return `${Math.round(s / 3600)}h ago`
  return new Date(iso).toLocaleDateString()
}
export const ms = (v: number | null | undefined) => (v === null || v === undefined ? '—' : v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${Math.round(v)} ms`)

// ----------------------------------------------------------------------------- status (icon + label, never color alone)
type Tone = 'good' | 'warning' | 'serious' | 'critical' | 'neutral' | 'active'
const TONE: Record<Tone, { icon: LucideIcon; color: string }> = {
  good: { icon: CheckCircle2, color: 'var(--good)' },
  warning: { icon: Hourglass, color: 'var(--warning)' },
  serious: { icon: PauseCircle, color: 'var(--serious)' },
  critical: { icon: XCircle, color: 'var(--critical)' },
  neutral: { icon: CircleDashed, color: 'var(--ink-3)' },
  active: { icon: Loader2, color: 'var(--accent)' },
}
export const STATUS_TONE: Record<string, Tone> = {
  completed: 'good', ready_for_dispatch: 'good', billed: 'good', billed_with_approval: 'good', approved: 'good', ok: 'good',
  awaiting_approval: 'warning', pending: 'warning', interrupt: 'warning',
  held: 'serious', on_hold: 'serious', hold: 'serious', rejected: 'serious',
  failed: 'critical', error: 'critical', blocked: 'critical',
  running: 'active', queued: 'neutral', received_mia: 'neutral', prealert_matched: 'neutral', invoice_verified: 'neutral',
  classified: 'neutral', valued: 'neutral',
}
export const STATUS_LABEL: Record<string, string> = {
  completed: 'Completed', awaiting_approval: 'Awaiting approval', held: 'Held', failed: 'Failed', running: 'Running',
  queued: 'Queued', ready_for_dispatch: 'Ready for dispatch', on_hold: 'On hold', received_mia: 'Received (MIA)', valued: 'Valued',
  pending: 'Pending', approved: 'Approved', rejected: 'Rejected',
}

export function StatusBadge({ status, label }: { status: string; label?: string }) {
  const tone = STATUS_TONE[status] ?? 'neutral'
  const { icon: Icon, color } = TONE[tone]
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border border-line bg-surface px-2 py-0.5 text-xs text-ink">
      <Icon size={13} strokeWidth={2.4} style={{ color }} className={tone === 'active' ? 'animate-spin' : ''} aria-hidden />
      {label ?? STATUS_LABEL[status] ?? human(status)}
    </span>
  )
}

export function Chip({ children, title }: { children: ReactNode; title?: string }) {
  return <span title={title} className="inline-flex items-center rounded-md bg-surface-2 px-1.5 py-0.5 text-[11px] text-ink-2">{children}</span>
}

// ----------------------------------------------------------------------------- layout primitives
export function Card({ title, actions, children, className = '', pad = true }: {
  title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; pad?: boolean
}) {
  return (
    <section className={`rounded-xl border border-line bg-surface ${className}`}>
      {(title || actions) && (
        <header className="flex items-center justify-between gap-3 border-b border-line px-4 py-2.5">
          <h2 className="text-sm font-semibold text-ink">{title}</h2>
          <div className="flex items-center gap-2">{actions}</div>
        </header>
      )}
      <div className={pad ? 'p-4' : ''}>{children}</div>
    </section>
  )
}

export function StatTile({ label, value, hint, icon: Icon }: { label: string; value: ReactNode; hint?: ReactNode; icon?: LucideIcon }) {
  return (
    <div className="rounded-xl border border-line bg-surface px-4 py-3">
      <div className="flex items-center gap-1.5 text-xs text-ink-2">{Icon && <Icon size={14} aria-hidden />}{label}</div>
      <div className="mt-1 text-2xl font-semibold text-ink">{value}</div>
      {hint && <div className="mt-0.5 text-xs text-ink-2">{hint}</div>}
    </div>
  )
}

export function Button({ children, onClick, kind = 'secondary', disabled, type = 'button', title }: {
  children: ReactNode; onClick?: () => void; kind?: 'primary' | 'secondary' | 'danger' | 'ghost'; disabled?: boolean
  type?: 'button' | 'submit'; title?: string
}) {
  const styles = {
    primary: 'bg-accent text-accent-ink hover:opacity-90',
    secondary: 'border border-line bg-surface text-ink hover:bg-surface-2',
    danger: 'border border-line bg-surface text-ink hover:bg-surface-2',
    ghost: 'text-ink-2 hover:bg-surface-2 hover:text-ink',
  }[kind]
  return (
    <button type={type} title={title} disabled={disabled} onClick={onClick}
      className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium transition disabled:cursor-not-allowed disabled:opacity-50 ${styles}`}>
      {children}
    </button>
  )
}

export function ErrorBox({ error }: { error: string | null }) {
  if (!error) return null
  return (
    <div role="alert" className="flex items-start gap-2 rounded-lg border border-line bg-surface p-3 text-sm text-ink">
      <AlertOctagon size={16} style={{ color: 'var(--critical)' }} className="mt-0.5 shrink-0" aria-hidden />
      <span><strong>Error:</strong> {error}</span>
    </div>
  )
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="py-8 text-center text-sm text-ink-2">{children}</div>
}

export function JsonView({ value, max = 320 }: { value: unknown; max?: number }) {
  return (
    <pre className="overflow-auto rounded-lg bg-surface-2 p-3 text-[11px] leading-relaxed text-ink" style={{ maxHeight: max }}>
      {JSON.stringify(value, null, 2)}
    </pre>
  )
}

// ----------------------------------------------------------------------------- charts
// Single-series magnitude bars (one hue, no legend), thin marks with a rounded data end,
// value labels in text ink, a per-row hover tooltip with share of total.
export function BarList({ data, format = num, empty = 'No data yet', domainMax, share = true }: {
  data: { key: string; label: string; value: number; hint?: string }[]; format?: (v: number) => string; empty?: string
  domainMax?: number; share?: boolean
}) {
  const [hover, setHover] = useState<string | null>(null)
  const total = data.reduce((a, d) => a + d.value, 0)
  const max = domainMax ?? Math.max(1, ...data.map((d) => d.value))
  if (!data.length) return <Empty>{empty}</Empty>
  return (
    <ul className="space-y-1" role="list">
      {data.map((d) => (
        <li key={d.key} onMouseEnter={() => setHover(d.key)} onMouseLeave={() => setHover(null)}
          className={`relative grid grid-cols-[minmax(7rem,11rem)_1fr_auto] items-center gap-3 rounded-md px-1.5 py-1 ${hover === d.key ? 'bg-surface-2' : ''}`}>
          <span className="truncate text-xs text-ink-2" title={d.label}>{d.label}</span>
          <span className="h-2.5" aria-hidden>
            <span className="block h-full rounded-r-[4px]" style={{ width: `${Math.max(1.5, (d.value / max) * 100)}%`, background: 'var(--series-1)' }} />
          </span>
          <span className="tabular text-right text-xs font-medium text-ink">{format(d.value)}</span>
          {hover === d.key && (
            <span role="tooltip" className="pointer-events-none absolute -top-8 left-1/2 z-10 whitespace-nowrap rounded-md border border-line bg-surface px-2 py-1 text-xs text-ink shadow-sm">
              {d.label}: <strong>{format(d.value)}</strong>{d.hint ? ` · ${d.hint}` : ''}{share ? ` · ${total ? pct(d.value / total) : '0%'} of total` : ''}
            </span>
          )}
        </li>
      ))}
    </ul>
  )
}

const METER_ORDER: { key: string; tone: Tone; label: string }[] = [
  { key: 'completed', tone: 'good', label: 'Completed' },
  { key: 'awaiting_approval', tone: 'warning', label: 'Awaiting approval' },
  { key: 'held', tone: 'serious', label: 'Held' },
  { key: 'failed', tone: 'critical', label: 'Failed' },
  { key: 'running', tone: 'active', label: 'In progress' },
]

/** Run-status composition: status colors (reserved), 2px gaps, legend with icon + label + count. */
export function StatusMeter({ byStatus, total }: { byStatus: Record<string, number>; total: number }) {
  const [hover, setHover] = useState<string | null>(null)
  const counts = METER_ORDER.map((m) => ({
    ...m, value: m.key === 'running' ? (byStatus.running ?? 0) + (byStatus.queued ?? 0) : byStatus[m.key] ?? 0,
  })).filter((m) => m.value > 0)
  if (!total) return <Empty>No runs yet — start a batch.</Empty>
  return (
    <div>
      <div className="relative flex h-3 w-full gap-[2px]" role="img"
        aria-label={counts.map((c) => `${c.label} ${c.value}`).join(', ')}>
        {counts.map((c) => (
          <div key={c.key} onMouseEnter={() => setHover(c.key)} onMouseLeave={() => setHover(null)}
            className="h-full first:rounded-l-[4px] last:rounded-r-[4px]"
            style={{ width: `${(c.value / total) * 100}%`, minWidth: 3, background: TONE[c.tone].color, opacity: hover && hover !== c.key ? 0.45 : 1 }} />
        ))}
        {hover && (() => {
          const c = counts.find((x) => x.key === hover)!
          return (
            <span role="tooltip" className="pointer-events-none absolute -top-9 left-0 z-10 whitespace-nowrap rounded-md border border-line bg-surface px-2 py-1 text-xs text-ink shadow-sm">
              {c.label}: <strong>{num(c.value)}</strong> · {pct(c.value / total)}
            </span>
          )
        })()}
      </div>
      <ul className="mt-3 flex flex-wrap gap-x-4 gap-y-1.5">
        {counts.map((c) => {
          const Icon = TONE[c.tone].icon
          return (
            <li key={c.key} className="flex items-center gap-1.5 text-xs text-ink-2">
              <Icon size={13} strokeWidth={2.4} style={{ color: TONE[c.tone].color }} aria-hidden />
              {c.label} <span className="tabular font-medium text-ink">{num(c.value)}</span>
            </li>
          )
        })}
      </ul>
    </div>
  )
}
