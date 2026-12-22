import { useState } from 'react'
import { api } from '../api'
import { useLoad } from '../hooks'
import { Button, Card, Chip, ErrorBox, JsonView, StatusBadge } from '../ui'

export default function System() {
  const sys = useLoad(() => api.system(), [])
  const ready = useLoad(() => api.ready(), [])
  const s = sys.data
  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-semibold">System</h1>
        <p className="text-sm text-ink-2">Every boundary is an interface chosen by configuration. Switching to GCP or another CRM changes env vars, not agent code.</p>
      </div>
      <ErrorBox error={sys.error} />
      {s && (
        <>
          <div className="grid gap-5 lg:grid-cols-3">
            <Card title="Adapters (APP_ENV)">
              <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm">
                {[['APP_ENV', s.app_env], ['CRM_ADAPTER (BaseCRMAdapter)', s.crm_adapter], ['Event bus (BaseEventBus)', s.event_bus],
                  ['Vector store (BaseVectorStore)', s.vector_store], ['Secrets (BaseSecretProvider)', s.secret_provider],
                  ['MCP transport', s.mcp_transport], ['Batch concurrency', s.batch_concurrency]].map(([k, v]) => (
                  <div key={k} className="contents"><dt className="text-xs text-ink-2">{k}</dt><dd><Chip>{String(v)}</Chip></dd></div>
                ))}
              </dl>
              <div className="mt-3 flex items-center gap-2 text-xs">
                Readiness: {ready.data ? <StatusBadge status="ok" label="All MCP servers reachable" /> : <StatusBadge status="failed" label={ready.error ?? 'checking'} />}
              </div>
            </Card>
            <Card title={`LLM router (BaseLLMRouter): ${s.llm.profile}`}>
              <ul className="space-y-1.5 text-xs">
                {Object.entries(s.llm.routes as Record<string, string[]>).map(([task, chain]) => (
                  <li key={task}><span className="font-mono">{task}</span>: <span className="text-ink-2">{chain.join(' → ')}</span></li>
                ))}
              </ul>
              <p className="mt-3 text-xs text-ink-2">Copilot: {s.copilot.framework} · model {s.copilot.model}</p>
            </Card>
            <Card title="Tariff rules">
              <p className="text-sm"><Chip>{s.rules_version}</Chip></p>
              <p className="mt-2 text-xs text-ink-2">{s.rules_disclaimer}</p>
              <ClassifyProbe />
            </Card>
          </div>
          <Card title="MCP servers & tools (Streamable HTTP)">
            <div className="grid gap-4 md:grid-cols-3">
              {Object.entries(s.mcp_tools as Record<string, string[]>).map(([server, tools]) => (
                <div key={server}>
                  <h3 className="text-sm font-medium">mcp-{server.replace('_', '-')}</h3>
                  <div className="mt-1.5 flex flex-wrap gap-1">{tools.map((t) => <Chip key={t}>{t}</Chip>)}</div>
                </div>
              ))}
            </div>
          </Card>
          <Card title="Agent graph"><JsonView value={s.graph} max={260} /></Card>
        </>
      )}
    </div>
  )
}

function ClassifyProbe() {
  const [text, setText] = useState('Protein bars 12 pack')
  const [out, setOut] = useState<Record<string, any> | null>(null)
  return (
    <form className="mt-4 space-y-2 border-t border-line pt-3" onSubmit={async (e) => { e.preventDefault(); setOut(await api.kbClassify(text)) }}>
      <label className="block text-xs text-ink-2">Try the hybrid-RAG classifier
        <input value={text} onChange={(e) => setText(e.target.value)} className="mt-1 block w-full rounded-lg border border-line bg-surface px-2 py-1 text-sm text-ink" />
      </label>
      <Button type="submit">Classify</Button>
      {out?.best && (
        <p className="text-xs">
          <strong>{out.best.category}</strong> · HS {out.best.hs_code} · conf {out.best.confidence} · {out.best.restriction}
          <span className="block text-ink-2">matched: {(out.best.matched ?? []).join(', ')}</span>
        </p>
      )}
    </form>
  )
}
