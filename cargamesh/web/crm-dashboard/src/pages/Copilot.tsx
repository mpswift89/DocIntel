import { Bot, Send, Square, Wrench } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { sseFetch } from '../api'
import Markdown from '../components/Markdown'
import { useApp } from '../context'
import { Button, Chip } from '../ui'

type Part = { kind: 'text'; agent: string; text: string } | { kind: 'tool'; agent: string; tool: string; args?: unknown; done: boolean } | { kind: 'error'; text: string }
interface Msg { role: 'user' | 'assistant'; parts: Part[] }

const SUGGESTIONS = [
  '¿Cuántos paquetes están retenidos y por qué?',
  'Show me the packages for casillero RA-10027',
  'Classify "Whey protein powder 5lb" and tell me if it is restricted',
  'What duties would a $450 Bluetooth speaker pay with $20 freight?',
  'What is the split-shipment rule?',
]

export default function Copilot() {
  const { tenant } = useApp()
  const [msgs, setMsgs] = useState<Msg[]>([])
  const [input, setInput] = useState('')
  const [session, setSession] = useState<string | null>(null)
  const [model, setModel] = useState('')
  const [busy, setBusy] = useState(false)
  const abort = useRef<AbortController | null>(null)
  const end = useRef<HTMLDivElement>(null)
  useEffect(() => { end.current?.scrollIntoView({ behavior: 'smooth' }) }, [msgs])

  const patchLast = (fn: (m: Msg) => Msg) => setMsgs((ms) => [...ms.slice(0, -1), fn(ms[ms.length - 1])])

  const send = async (text: string) => {
    if (!text.trim() || busy) return
    setInput('')
    setBusy(true)
    setMsgs((m) => [...m, { role: 'user', parts: [{ kind: 'text', agent: 'you', text }] }, { role: 'assistant', parts: [] }])
    abort.current = new AbortController()
    try {
      for await (const { event, data } of sseFetch('/v1/copilot/chat', {
        method: 'POST', body: JSON.stringify({ tenant_id: tenant, message: text, session_id: session }),
      }, abort.current.signal)) {
        if (event === 'session') { setSession(data.session_id); setModel(data.model) }
        if (event === 'tool_call') patchLast((m) => ({ ...m, parts: [...m.parts, { kind: 'tool', agent: data.agent, tool: data.tool, args: data.args, done: false }] }))
        if (event === 'tool_result') patchLast((m) => {
          const parts = [...m.parts]
          const idx = parts.findIndex((p) => p.kind === 'tool' && p.tool === data.tool && !p.done)
          if (idx >= 0) parts[idx] = { ...(parts[idx] as Extract<Part, { kind: 'tool' }>), done: true }
          return { ...m, parts }
        })
        if (event === 'text' && data.text?.trim()) patchLast((m) => ({ ...m, parts: [...m.parts, { kind: 'text', agent: data.agent, text: data.text }] }))
        if (event === 'error') patchLast((m) => ({ ...m, parts: [...m.parts, { kind: 'error', text: data.error }] }))
      }
    } catch (e) {
      if (!(e instanceof DOMException && e.name === 'AbortError')) patchLast((m) => ({ ...m, parts: [...m.parts, { kind: 'error', text: String(e) }] }))
    } finally {
      setBusy(false)
      abort.current = null
    }
  }

  return (
    <div className="mx-auto flex h-[calc(100vh-7.5rem)] max-w-4xl flex-col gap-3">
      <div className="flex items-end justify-between">
        <div>
          <h1 className="text-xl font-semibold">Ops copilot</h1>
          <p className="text-sm text-ink-2">A coordinator agent delegates to a CRM analyst and a customs expert. Both reach data only through MCP tools.</p>
        </div>
        {model && <Chip title={session ?? ''}>{model}</Chip>}
      </div>
      <section className="flex min-h-0 flex-1 flex-col rounded-xl border border-line bg-surface">
        <div className="min-h-0 flex-1 space-y-4 overflow-auto p-4" aria-live="polite">
          {msgs.length === 0 && (
            <div className="py-6 text-center">
              <Bot className="mx-auto text-ink-2" size={28} aria-hidden />
              <p className="mt-2 text-sm text-ink-2">Ask in Spanish or English. Try:</p>
              <div className="mt-3 flex flex-wrap justify-center gap-2">
                {SUGGESTIONS.map((s) => (
                  <button key={s} onClick={() => void send(s)} className="rounded-full border border-line px-3 py-1 text-xs text-ink-2 hover:bg-surface-2 hover:text-ink">{s}</button>
                ))}
              </div>
            </div>
          )}
          {msgs.map((m, i) => (
            <div key={i} className={m.role === 'user' ? 'flex justify-end' : ''}>
              {m.role === 'user' ? (
                <div className="max-w-[80%] rounded-2xl bg-accent px-3 py-2 text-sm text-accent-ink">{(m.parts[0] as { text: string }).text}</div>
              ) : (
                <div className="space-y-2">
                  {m.parts.length === 0 && busy && <span className="text-xs text-ink-2">thinking…</span>}
                  {m.parts.map((p, j) => p.kind === 'tool' ? (
                    <div key={j} className="inline-flex max-w-full items-center gap-1.5 rounded-md border border-dashed border-line px-2 py-1 text-[11px] text-ink-2">
                      <Wrench size={12} aria-hidden /> <span className="text-ink">{p.agent}</span> → <span className="font-mono">{p.tool}</span>
                      {p.args ? <span className="truncate">{JSON.stringify(p.args)}</span> : null}
                      <span>{p.done ? '✓' : '…'}</span>
                    </div>
                  ) : p.kind === 'error' ? (
                    <div key={j} role="alert" className="rounded-md border border-line px-2 py-1 text-xs"><strong>Error:</strong> {p.text}</div>
                  ) : (
                    <div key={j} className="rounded-2xl bg-surface-2 px-3 py-2">
                      <div className="mb-1 text-[11px] text-ink-2">{p.agent}</div>
                      <Markdown text={p.text} />
                    </div>
                  ))}
                </div>
              )}
            </div>
          ))}
          <div ref={end} />
        </div>
        <form className="flex gap-2 border-t border-line p-3" onSubmit={(e) => { e.preventDefault(); void send(input) }}>
          <input value={input} onChange={(e) => setInput(e.target.value)} placeholder="Ask about packages, holds, duties, policies…" aria-label="Message"
            className="flex-1 rounded-lg border border-line bg-surface px-3 py-2 text-sm" />
          {busy ? <Button onClick={() => abort.current?.abort()}><Square size={14} /> Stop</Button>
            : <Button type="submit" kind="primary" disabled={!input.trim()}><Send size={14} /> Send</Button>}
        </form>
      </section>
    </div>
  )
}
