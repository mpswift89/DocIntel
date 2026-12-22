import { createContext, useContext, useEffect, useRef } from 'react'
import type { AgentEvent, Session } from './api'
import type { WsState } from './hooks'

type Listener = (ev: AgentEvent) => void

export interface AppCtx {
  tenant: string
  session: Session
  can: (permission: string) => boolean
  feed: WsState
  subscribe: (fn: Listener) => () => void
  go: (path: string) => void
}

export const Ctx = createContext<AppCtx | null>(null)

export function useApp(): AppCtx {
  const c = useContext(Ctx)
  if (!c) throw new Error('useApp outside provider')
  return c
}

/** Subscribe a component to the shared tenant WebSocket feed. */
export function useEvents(fn: Listener) {
  const { subscribe } = useApp()
  const ref = useRef(fn)
  ref.current = fn
  useEffect(() => subscribe((ev) => ref.current(ev)), [subscribe])
}

export class Emitter {
  private fns = new Set<Listener>()
  on = (fn: Listener) => {
    this.fns.add(fn)
    return () => { this.fns.delete(fn) }
  }
  emit = (ev: AgentEvent) => { for (const f of this.fns) f(ev) }
}
