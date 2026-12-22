import { useEffect, useState } from 'react'
import { type Session, api } from '../api'
import { Button, ErrorBox } from '../ui'

const FIELD = 'mt-1 block w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm text-ink'

/** Same accounts as the Mac app. On a developer's own machine the server also offers one-click demo sign-in. */
export default function SignIn({ onSignedIn }: { onSignedIn: (s: Session) => void }) {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [demo, setDemo] = useState<{ id: string; name: string }[]>([])

  useEffect(() => { api.localTenants().then((r) => setDemo(r.tenants)).catch(() => setDemo([])) }, [])

  const run = async (fn: () => Promise<Session>) => {
    setBusy(true)
    setError(null)
    try { onSignedIn(await fn()) } catch (e) { setError(e instanceof Error ? e.message : String(e)) } finally { setBusy(false) }
  }

  return (
    <main className="flex min-h-screen items-center justify-center px-4">
      <div className="w-full max-w-sm rounded-xl border border-line bg-surface p-6">
        <div className="mb-5 flex items-center gap-2">
          <img src="/favicon.svg" alt="" className="h-8 w-8" />
          <h1 className="text-lg font-semibold">CargaMesh</h1>
        </div>
        <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); void run(() => api.signIn(email, password)) }}>
          <label className="block text-xs text-ink-2">Email
            <input type="email" autoComplete="username" required autoFocus value={email} onChange={(e) => setEmail(e.target.value)} className={FIELD} />
          </label>
          <label className="block text-xs text-ink-2">Password
            <input type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} className={FIELD} />
          </label>
          <ErrorBox error={error} />
          <Button type="submit" kind="primary" disabled={busy}>Sign in</Button>
        </form>
        {demo.length > 0 && (
          <div className="mt-6 border-t border-line pt-4">
            <p className="mb-2 text-xs text-ink-2">Local demo: enter without a password</p>
            <div className="flex flex-wrap gap-2">
              {demo.map((t) => <Button key={t.id} disabled={busy} onClick={() => void run(() => api.localSignIn(t.id))}>{t.name}</Button>)}
            </div>
          </div>
        )}
      </div>
    </main>
  )
}
