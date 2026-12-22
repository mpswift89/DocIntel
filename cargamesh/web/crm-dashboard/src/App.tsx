import {
  Activity, Bot, Boxes, ClipboardCheck, FlaskConical, Layers, LogOut, PackageSearch, Radio, Settings2,
} from 'lucide-react'
import { Suspense, lazy, useEffect, useMemo, useState } from 'react'
import { ApiError, type Session, api, setSignedOutHandler } from './api'
import { Ctx, Emitter } from './context'
import { useRoute, useTenantFeed } from './hooks'
import Approvals from './pages/Approvals'
import Batches from './pages/Batches'
import Copilot from './pages/Copilot'
import Evals from './pages/Evals'
import Operations from './pages/Operations'
import Packages from './pages/Packages'
import Runs from './pages/Runs'
import SignIn from './pages/SignIn'
import System from './pages/System'

const RunDetail = lazy(() => import('./pages/RunDetail'))  // React Flow only loads when a run is opened

const NAV = [
  { path: 'ops', label: 'Operations', icon: Activity },
  { path: 'runs', label: 'Agent runs', icon: Layers },
  { path: 'approvals', label: 'Approvals', icon: ClipboardCheck },
  { path: 'packages', label: 'Packages (CRM)', icon: PackageSearch },
  { path: 'batches', label: 'Batch ingest', icon: Boxes },
  { path: 'copilot', label: 'Ops copilot', icon: Bot },
  { path: 'evals', label: 'Evals', icon: FlaskConical },
  { path: 'system', label: 'System', icon: Settings2 },
]

/** Decides between the sign-in screen and the app. The session itself lives in an HttpOnly cookie. */
export default function App() {
  const [session, setSession] = useState<Session | null>(null)
  const [state, setState] = useState<'loading' | 'ready' | 'unreachable'>('loading')

  useEffect(() => {
    setSignedOutHandler(() => setSession(null))
    api.session().then((s) => { setSession(s.user ? s : null); setState('ready') })
      .catch((e) => setState(e instanceof ApiError && e.status === 401 ? 'ready' : 'unreachable'))
  }, [])

  if (state === 'loading') return null
  if (state === 'unreachable') {
    return <p role="alert" className="p-8 text-sm">CargaMesh is not reachable. On your own machine, start it with <code>make dev</code>.</p>
  }
  if (!session) return <SignIn onSignedIn={setSession} />
  return <Shell key={session.user.email} session={session} onSignOut={() => { void api.signOut().finally(() => setSession(null)) }} />
}

function Shell({ session, onSignOut }: { session: Session; onSignOut: () => void }) {
  const [route, go] = useRoute()
  const tenant = session.tenant.id
  const emitter = useMemo(() => new Emitter(), [])
  const [pending, setPending] = useState<number | null>(null)
  const feed = useTenantFeed(tenant, (ev) => {
    emitter.emit(ev)
    if (ev.type === 'approval_requested') setPending((p) => (p ?? 0) + 1)
    if (ev.type === 'approval_decided') setPending((p) => Math.max(0, (p ?? 1) - 1))
  })

  useEffect(() => {
    let live = true
    api.approvals(tenant).then((r) => live && setPending(r.items.length)).catch(() => live && setPending(null))
    return () => { live = false }
  }, [tenant])

  const page = route[0] || 'ops'
  const ctx = useMemo(() => ({
    tenant, session, can: (p: string) => session.permissions.includes(p), feed, subscribe: emitter.on, go,
  }), [tenant, session, feed, emitter, go])

  return (
    <Ctx.Provider value={ctx}>
      <div className="flex min-h-screen">
        <aside className="sticky top-0 flex h-screen w-56 shrink-0 flex-col border-r border-line bg-surface">
          <div className="flex items-center gap-2 px-4 py-4">
            <img src="/favicon.svg" alt="" className="h-7 w-7" />
            <div>
              <div className="text-sm font-semibold leading-tight">CargaMesh</div>
              <div className="text-[11px] text-ink-2">Courier ops · RD</div>
            </div>
          </div>
          <nav className="flex-1 space-y-0.5 px-2" aria-label="Main">
            {NAV.map(({ path, label, icon: Icon }) => {
              const active = page === path || (path === 'runs' && page === 'run')
              return (
                <a key={path} href={`#/${path}`} aria-current={active ? 'page' : undefined}
                  className={`flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-sm ${active ? 'bg-surface-2 font-medium text-ink' : 'text-ink-2 hover:bg-surface-2 hover:text-ink'}`}>
                  <Icon size={16} aria-hidden />
                  <span className="flex-1">{label}</span>
                  {path === 'approvals' && pending ? (
                    <span className="tabular rounded-full bg-accent px-1.5 text-[11px] font-semibold text-accent-ink">{pending}</span>
                  ) : null}
                </a>
              )
            })}
          </nav>
          <div className="border-t border-line p-3 text-[11px] text-ink-2">
            Tariff rules are illustrative, not legal or customs advice.
          </div>
        </aside>

        <div className="flex min-w-0 flex-1 flex-col">
          <header className="sticky top-0 z-20 flex items-center gap-3 border-b border-line bg-surface/90 px-6 py-2.5 backdrop-blur">
            <span className="text-sm font-medium">{session.tenant.name}</span>
            <span className="text-xs text-ink-2">casilleros {session.tenant.casillero_prefix}-xxxxx</span>
            <span className="ml-auto inline-flex items-center gap-1.5 text-xs text-ink-2" title="WebSocket event feed">
              <Radio size={14} aria-hidden style={{ color: feed === 'open' ? 'var(--good)' : feed === 'connecting' ? 'var(--warning)' : 'var(--critical)' }} />
              Live feed {feed === 'open' ? 'connected' : feed}
            </span>
            <span className="text-xs text-ink-2">{session.user.full_name}</span>
            <button onClick={onSignOut} className="inline-flex items-center gap-1 text-xs text-ink-2 hover:text-ink"><LogOut size={14} aria-hidden /> Sign out</button>
          </header>
          <main className="mx-auto w-full max-w-[1400px] flex-1 px-6 py-5">
            {page === 'ops' && <Operations />}
            {page === 'runs' && <Runs />}
            {page === 'run' && route[1] && <Suspense fallback={null}><RunDetail key={route[1]} runId={route[1]} /></Suspense>}
            {page === 'approvals' && <Approvals />}
            {page === 'packages' && <Packages />}
            {page === 'batches' && <Batches />}
            {page === 'copilot' && <Copilot key={tenant} />}  {/* new tenant = new conversation */}
            {page === 'evals' && <Evals />}
            {page === 'system' && <System />}
          </main>
        </div>
      </div>
    </Ctx.Provider>
  )
}
