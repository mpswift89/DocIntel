import { useCallback, useEffect, useRef, useState } from 'react'
import { type AgentEvent, wsUrl } from './api'

/** Fetch on mount / when deps change; `reload` re-fetches without flashing the old data away. */
export function useLoad<T>(fn: () => Promise<T>, deps: unknown[]) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const fnRef = useRef(fn)
  fnRef.current = fn
  const reload = useCallback(async () => {
    try {
      const d = await fnRef.current()
      setData(d)
      setError(null)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [])
  useEffect(() => {
    setLoading(true)
    void reload()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps)
  return { data, error, loading, reload, setData }
}

/** Calls fn at most once per `ms` (trailing), for refetching KPIs while a batch streams events. */
export function useThrottled(fn: () => void, ms: number) {
  const last = useRef(0)
  const timer = useRef<number | null>(null)
  const fnRef = useRef(fn)
  fnRef.current = fn
  return useCallback(() => {
    const now = Date.now()
    if (timer.current !== null) return
    const wait = Math.max(0, ms - (now - last.current))
    timer.current = window.setTimeout(() => {
      timer.current = null
      last.current = Date.now()
      fnRef.current()
    }, wait)
  }, [ms])
}

export type WsState = 'connecting' | 'open' | 'closed'

/** Tenant-scoped live event feed over WebSocket with automatic reconnect. */
export function useTenantFeed(tenantId: string, onEvent: (ev: AgentEvent) => void) {
  const [state, setState] = useState<WsState>('connecting')
  const handler = useRef(onEvent)
  handler.current = onEvent
  useEffect(() => {
    let ws: WebSocket | null = null
    let stopped = false
    let retry = 0
    let ping: number | undefined
    const connect = () => {
      setState('connecting')
      ws = new WebSocket(wsUrl(`/v1/ws?tenant_id=${encodeURIComponent(tenantId)}`))
      ws.onopen = () => {
        retry = 0
        setState('open')
        ping = window.setInterval(() => ws?.readyState === WebSocket.OPEN && ws.send(JSON.stringify({ type: 'ping' })), 25000)
      }
      ws.onmessage = (m) => {
        const ev = JSON.parse(m.data)
        if (ev.type !== 'pong' && ev.type !== 'heartbeat') handler.current(ev)
      }
      ws.onclose = () => {
        window.clearInterval(ping)
        setState('closed')
        if (!stopped) window.setTimeout(connect, Math.min(10000, 500 * 2 ** retry++))
      }
    }
    connect()
    return () => {
      stopped = true
      window.clearInterval(ping)
      ws?.close()
    }
  }, [tenantId])
  return state
}

/** Minimal hash router: #/runs/run_123 -> ['runs', 'run_123'] */
export function useRoute(): [string[], (path: string) => void] {
  const parse = () => location.hash.replace(/^#\/?/, '').split('?')[0].split('/').filter(Boolean)
  const [parts, setParts] = useState(parse)
  useEffect(() => {
    const on = () => setParts(parse())
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  const go = useCallback((path: string) => { location.hash = path }, [])
  return [parts, go]
}
