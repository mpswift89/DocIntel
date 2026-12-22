// Thin typed client for the orchestrator API. Everything goes through BASE so the same bundle works
// behind the Vite proxy (local) or against a Cloud Run URL (VITE_API_BASE).
export const BASE: string = (import.meta.env.VITE_API_BASE as string | undefined)?.replace(/\/$/, '') || '/api'

export type Json = Record<string, unknown>

export interface Session {
  user: { email: string; full_name: string; role: string }
  tenant: Tenant
  permissions: string[]
}

export interface Tenant { id: string; name: string; city: string; casillero_prefix: string }

export interface RunSummary {
  id: string; tenant_id: string; batch_id: string | null; tracking: string; status: string; outcome: string | null
  current_node: string | null; error: string | null; casillero: string | null; client_name: string | null
  customs_value_usd: number | null; duties_usd: number | null; billing_total_usd: number | null
  review_reasons: string[]; hold_reason: string | null; categories: string[]; llm_cost_usd: number
  tool_calls: number; duration_ms: number | null; created_at: string; updated_at: string
}

export interface ToolCall { server: string; tool: string; args: Json; ok: boolean; code: string | null; error: string | null; latency_ms: number }
export interface LlmCall {
  task: string; provider: string; model: string; fallback: boolean; latency_ms: number; cost_usd: number
  attempts: { provider: string; model: string; ok: boolean; error: string | null; latency_ms: number }[]
}
export interface Step {
  id: string; index: number; node: string; label: string; status: string; summary: string; output: Json
  started_at: string; duration_ms: number; tool_calls: ToolCall[]; llm_calls: LlmCall[]; next: string | null
}
export interface RunDetail extends RunSummary { state: Json & Record<string, any>; steps: Step[] }

export interface Approval {
  id: string; run_id: string; tenant_id: string; tracking: string; status: string; reasons: string[]
  summary: string; proposal: Record<string, any>; decision: Json | null; created_at: string; decided_at: string | null
}

export interface Metrics {
  total: number; by_status: Record<string, number>; by_outcome: Record<string, number>; finished: number
  progress: number; avg_duration_ms: number; llm_cost_usd: number; tool_calls: number
}
export interface Batch extends Metrics { id: string; tenant_id: string; source: string; created_at: string }

export interface CrmPackage {
  id: string; tracking: string; carrier: string; casillero: string; status: string; hold_reason: string | null
  merchant: string; description: string; weight_lb: number; billable_lb: number | null
  customs_value_usd: number | null; duties_usd: number | null; billing_total_usd: number | null
  categories: string[]; received_at: string
}
export interface CrmStats {
  by_status: Record<string, number>; holds_by_reason: Record<string, number>; received_24h: number
  invoices_24h: number; billed_usd_24h: number; clients: number
}

export interface AgentEvent { type: string; tenant_id: string; run_id: string | null; batch_id: string | null; node: string | null; ts: string; data: Record<string, any> }

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) { super(message); this.status = status }
}

/** The server refuses writes without this header: other websites cannot add it to a forged request. */
const HEADERS = { 'Content-Type': 'application/json', 'X-CargaMesh-Request': '1' }

/** Called when the server says the session ended, so the app can go back to the sign-in screen. */
let onSignedOut = () => {}
export const setSignedOutHandler = (fn: () => void) => { onSignedOut = fn }

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, { ...init, headers: { ...HEADERS, ...(init?.headers || {}) } })
  if (!res.ok) {
    if (res.status === 401 && !path.startsWith('/v1/session')) onSignedOut()
    let detail = res.statusText
    try { const body = await res.json(); detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail ?? body) } catch { /* not json */ }
    throw new ApiError(res.status, detail)
  }
  return res.json() as Promise<T>
}

const qs = (o: Record<string, string | number | undefined | null>) => {
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(o)) if (v !== undefined && v !== null && v !== '') p.set(k, String(v))
  const s = p.toString()
  return s ? `?${s}` : ''
}

export const api = {
  session: () => req<Session>('/v1/session'),
  signIn: (email: string, password: string) => req<Session>('/v1/session', { method: 'POST', body: JSON.stringify({ email, password }) }),
  signOut: () => req<Json>('/v1/session', { method: 'DELETE' }),
  localTenants: () => req<{ available: boolean; tenants: { id: string; name: string }[] }>('/v1/session/local'),
  localSignIn: (tenant_id: string) => req<Session>('/v1/session/local', { method: 'POST', body: JSON.stringify({ tenant_id }) }),
  system: () => req<Record<string, any>>('/v1/system'),
  ready: () => req<{ ok: boolean; mcp: Record<string, number> }>('/readyz'),
  tenants: () => req<Tenant[]>('/v1/tenants'),
  metrics: (tenant_id: string) => req<Metrics>(`/v1/metrics${qs({ tenant_id })}`),
  runs: (tenant_id: string, status?: string, batch_id?: string, limit = 50) =>
    req<{ items: RunSummary[] }>(`/v1/runs${qs({ tenant_id, status, batch_id, limit })}`),
  run: (id: string) => req<RunDetail>(`/v1/runs/${id}`),
  retry: (id: string) => req<Json>(`/v1/runs/${id}/retry`, { method: 'POST' }),
  submitScan: (scan: Json) => req<{ run_id: string }>('/v1/runs', { method: 'POST', body: JSON.stringify(scan) }),
  approvals: (tenant_id: string, status = 'pending') => req<{ items: Approval[] }>(`/v1/approvals${qs({ tenant_id, status })}`),
  decide: (id: string, body: Json) => req<{ run_id: string; resume_at: string }>(`/v1/approvals/${id}/decision`, { method: 'POST', body: JSON.stringify(body) }),
  batches: (tenant_id: string) => req<{ items: Batch[] }>(`/v1/batches${qs({ tenant_id })}`),
  demoBatch: (tenant_id: string, limit?: number) => req<{ batch_id: string; total: number }>('/v1/batches/demo', { method: 'POST', body: JSON.stringify({ tenant_id, limit }) }),
  syntheticBatch: (tenant_id: string, count: number, seed?: number) =>
    req<{ batch_id: string; total: number }>('/v1/batches/synthetic', { method: 'POST', body: JSON.stringify({ tenant_id, count, seed }) }),
  packages: (tenant_id: string, status?: string, q?: string, limit = 100) =>
    req<{ count: number; items: CrmPackage[] }>(`/v1/crm/packages${qs({ tenant_id, status, q, limit })}`),
  crmStats: (tenant_id: string) => req<CrmStats>(`/v1/crm/stats${qs({ tenant_id })}`),
  kbClassify: (description: string) => req<Record<string, any>>(`/v1/kb/classify${qs({ description })}`),
  kbSearch: (q: string) => req<Record<string, any>>(`/v1/kb/search${qs({ q, k: 3 })}`),
  evals: () => req<Record<string, any>>('/v1/evals/latest'),
}

/** Parse a text/event-stream body (works for POST, unlike EventSource). */
export async function* sseFetch(path: string, init: RequestInit, signal?: AbortSignal): AsyncGenerator<{ event: string; data: any }> {
  const res = await fetch(`${BASE}${path}`, { ...init, signal, headers: { ...HEADERS, Accept: 'text/event-stream' } })
  if (res.status === 401) onSignedOut()
  if (!res.ok || !res.body) throw new ApiError(res.status, res.statusText)
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader()
  let buf = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buf += value
    let i: number
    while ((i = buf.indexOf('\n\n')) >= 0) {
      const chunk = buf.slice(0, i)
      buf = buf.slice(i + 2)
      let event = 'message'
      const data: string[] = []
      for (const line of chunk.split('\n')) {
        if (line.startsWith('event:')) event = line.slice(6).trim()
        else if (line.startsWith('data:')) data.push(line.slice(5).trimStart())
      }
      if (data.length) {
        try { yield { event, data: JSON.parse(data.join('\n')) } } catch { yield { event, data: data.join('\n') } }
      }
    }
  }
}

export function wsUrl(path: string): string {
  if (BASE.startsWith('http')) return BASE.replace(/^http/, 'ws') + path
  return `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}${BASE}${path}`
}

export function sseUrl(path: string): string { return `${BASE}${path}` }
