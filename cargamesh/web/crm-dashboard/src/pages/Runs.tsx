import { useState } from 'react'
import { api } from '../api'
import RunTable from '../components/RunTable'
import { useApp, useEvents } from '../context'
import { useLoad, useThrottled } from '../hooks'
import { Card, ErrorBox } from '../ui'

const FILTERS = [
  { v: '', label: 'All' }, { v: 'completed', label: 'Completed' }, { v: 'awaiting_approval', label: 'Awaiting approval' },
  { v: 'held', label: 'Held' }, { v: 'failed', label: 'Failed' }, { v: 'running', label: 'Running' },
]

export default function Runs() {
  const { tenant } = useApp()
  const [status, setStatus] = useState('')
  const runs = useLoad(() => api.runs(tenant, status || undefined, undefined, 200), [tenant, status])
  const refresh = useThrottled(() => void runs.reload(), 2000)
  useEvents((ev) => { if (ev.type.startsWith('run_')) refresh() })
  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold">Agent runs</h1>
        <p className="text-sm text-ink-2">One run per warehouse scan. Open a run to see its trajectory through the agent graph.</p>
      </div>
      <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label="Status filter">
        {FILTERS.map((f) => (
          <button key={f.v} role="radio" aria-checked={status === f.v} onClick={() => setStatus(f.v)}
            className={`rounded-full border px-3 py-1 text-xs ${status === f.v ? 'border-accent bg-accent text-accent-ink' : 'border-line bg-surface text-ink-2 hover:text-ink'}`}>
            {f.label}
          </button>
        ))}
      </div>
      <ErrorBox error={runs.error} />
      <Card pad={false}><RunTable runs={runs.data?.items ?? []} empty="No runs match this filter." /></Card>
    </div>
  )
}
