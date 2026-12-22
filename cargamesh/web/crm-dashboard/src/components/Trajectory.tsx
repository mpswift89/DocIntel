import {
  Background, Controls, type Edge, Handle, MarkerType, type Node, type NodeProps, Position, ReactFlow,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { useMemo } from 'react'
import type { Step, ToolCall } from '../api'
import { STATUS_TONE, StatusBadge, ms } from '../ui'

export interface GraphSpec { nodes: { id: string; label: string; description: string }[]; edges: { source: string; target: string }[] }

type AgentData = { label: string; description: string; steps: Step[]; running: boolean; selected: boolean }
type ToolData = { call: ToolCall; count: number }

const TONE_COLOR: Record<string, string> = {
  good: 'var(--good)', warning: 'var(--warning)', serious: 'var(--serious)', critical: 'var(--critical)',
}

function AgentNode({ data }: NodeProps<Node<AgentData>>) {
  const last = data.steps[data.steps.length - 1]
  const visited = data.steps.length > 0
  const tone = last ? STATUS_TONE[last.status] : undefined
  return (
    <div className={`w-[220px] rounded-xl border bg-surface px-3 py-2 text-left shadow-sm ${data.running ? 'running' : ''}`}
      style={{
        borderColor: data.selected ? 'var(--accent)' : visited ? (tone ? TONE_COLOR[tone] : 'var(--line)') : 'var(--line)',
        borderWidth: data.selected ? 2 : 1, opacity: visited || data.running ? 1 : 0.45,
      }}>
      <Handle type="target" position={Position.Top} className="!bg-transparent !border-0" />
      <div className="flex items-center justify-between gap-2">
        <span className="text-[13px] font-semibold text-ink">{data.label}</span>
        {data.steps.length > 0 && <span className="tabular text-[10px] text-ink-2">#{data.steps.map((s) => s.index + 1).join(', #')}</span>}
      </div>
      {last ? (
        <>
          <div className="mt-1 flex items-center gap-1.5">
            <StatusBadge status={last.status} label={last.status === 'interrupt' ? 'Human review' : last.status === 'hold' ? 'Hold' : 'OK'} />
            <span className="tabular text-[10px] text-ink-2">{ms(last.duration_ms)}</span>
          </div>
          <p className="mt-1 line-clamp-2 text-[11px] leading-snug text-ink-2">{last.summary}</p>
        </>
      ) : (
        <p className="mt-1 text-[11px] text-ink-2">{data.running ? 'running…' : 'not visited'}</p>
      )}
      <Handle type="source" position={Position.Bottom} className="!bg-transparent !border-0" />
      <Handle id="r" type="source" position={Position.Right} className="!bg-transparent !border-0" />
    </div>
  )
}

function ToolNode({ data }: NodeProps<Node<ToolData>>) {
  const c = data.call
  return (
    <div className="w-[200px] rounded-lg border border-dashed border-line bg-surface-2 px-2 py-1.5 text-left">
      <Handle type="target" position={Position.Left} className="!bg-transparent !border-0" />
      <div className="truncate font-mono text-[11px] text-ink">{c.tool}{data.count > 1 ? ` ×${data.count}` : ''}</div>
      <div className="flex items-center justify-between text-[10px] text-ink-2">
        <span>mcp-{c.server.replace('_', '-')}</span>
        <span className="tabular">{c.ok ? '' : `${c.code ?? 'error'} · `}{ms(c.latency_ms)}</span>
      </div>
    </div>
  )
}

const nodeTypes = { agent: AgentNode, tool: ToolNode }
const ROW = 128

/** Agent graph with the run's actual path highlighted, plus the MCP tool calls each agent made. */
export default function Trajectory({ graph, steps, runningNode, selected, onSelect }: {
  graph: GraphSpec; steps: Step[]; runningNode: string | null; selected: string | null; onSelect: (node: string) => void
}) {
  const { nodes, edges } = useMemo(() => {
    const main = graph.nodes.filter((n) => n.id !== 'hold')
    const byNode = new Map<string, Step[]>()
    for (const s of steps) byNode.set(s.node, [...(byNode.get(s.node) ?? []), s])
    const pos: Record<string, { x: number; y: number }> = {}
    main.forEach((n, i) => { pos[n.id] = { x: 0, y: i * ROW } })
    pos.hold = { x: -330, y: 4 * ROW }
    const nodes: Node[] = graph.nodes.map((n) => ({
      id: n.id, type: 'agent', position: pos[n.id],
      data: { label: n.label, description: n.description, steps: byNode.get(n.id) ?? [], running: runningNode === n.id, selected: selected === n.id },
    }))
    // MCP tool calls, grouped per agent (distinct server/tool), laid out to the right
    for (const n of main) {
      const calls = (byNode.get(n.id) ?? []).flatMap((s) => s.tool_calls)
      const groups = new Map<string, { call: ToolCall; count: number }>()
      for (const c of calls) {
        const k = `${c.server}/${c.tool}`
        const g = groups.get(k)
        if (g) { g.count++; if (!c.ok) g.call = c } else groups.set(k, { call: c, count: 1 })
      }
      ;[...groups.values()].forEach((g, j) => {
        const id = `${n.id}::${g.call.server}/${g.call.tool}`
        nodes.push({ id, type: 'tool', position: { x: 290 + j * 215, y: pos[n.id].y + 12 }, data: g, draggable: false })
      })
    }
    const taken = new Set<string>()
    for (let i = 0; i + 1 < steps.length; i++) taken.add(`${steps[i].node}->${steps[i + 1].node}`)
    const lastStep = steps[steps.length - 1]
    if (lastStep?.next && runningNode) taken.add(`${lastStep.node}->${runningNode}`)
    const edgeIds = new Set<string>()
    const edges: Edge[] = graph.edges.map((e) => {
      const k = `${e.source}->${e.target}`
      edgeIds.add(k)
      const on = taken.has(k)
      return {
        id: k, source: e.source, target: e.target, animated: on && runningNode === e.target,
        style: { stroke: on ? 'var(--accent)' : 'var(--line)', strokeWidth: on ? 2 : 1.25, strokeDasharray: on ? undefined : '4 4' },
        markerEnd: { type: MarkerType.ArrowClosed, color: on ? 'var(--accent)' : 'var(--line)' },
      }
    })
    // transitions outside the static happy path (e.g. resume at valuation after a value override)
    for (const k of taken) {
      if (edgeIds.has(k) || k.split('->')[0] === k.split('->')[1]) continue
      const [source, target] = k.split('->')
      edges.push({ id: k, source, target, type: 'smoothstep', label: 'resume', style: { stroke: 'var(--accent)', strokeWidth: 2 },
        markerEnd: { type: MarkerType.ArrowClosed, color: 'var(--accent)' } })
    }
    for (const n of nodes.filter((x) => x.type === 'tool')) {
      const src = n.id.split('::')[0]
      edges.push({ id: `t-${n.id}`, source: src, sourceHandle: 'r', target: n.id, style: { stroke: 'var(--ink-3)', strokeWidth: 1 } })
    }
    return { nodes, edges }
  }, [graph, steps, runningNode, selected])

  return (
    <div className="h-[760px] w-full">
      <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} fitView fitViewOptions={{ padding: 0.15 }}
        nodesConnectable={false} proOptions={{ hideAttribution: true }} minZoom={0.3}
        onNodeClick={(_, n) => onSelect(n.id.split('::')[0])}>
        <Background gap={24} color="var(--grid)" />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  )
}
