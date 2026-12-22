import { Fragment, type ReactNode } from 'react'

// Minimal, XSS-safe markdown for copilot answers (headings, lists, tables, **bold**, `code`). No raw HTML.
function inline(text: string): ReactNode[] {
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).map((part, i) => {
    if (part.startsWith('**') && part.endsWith('**')) return <strong key={i}>{part.slice(2, -2)}</strong>
    if (part.startsWith('`') && part.endsWith('`')) return <code key={i} className="rounded bg-surface-2 px-1 text-[0.9em]">{part.slice(1, -1)}</code>
    return <Fragment key={i}>{part}</Fragment>
  })
}

export default function Markdown({ text }: { text: string }) {
  const lines = text.split('\n')
  const out: ReactNode[] = []
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    if (line.trim().startsWith('|')) {
      const rows: string[][] = []
      while (i < lines.length && lines[i].trim().startsWith('|')) {
        const cells = lines[i].trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim())
        if (!cells.every((c) => /^:?-{2,}:?$/.test(c))) rows.push(cells)
        i++
      }
      i--
      const [head, ...body] = rows
      out.push(
        <div key={i} className="my-2 overflow-x-auto">
          <table className="text-xs">
            <thead><tr>{head.map((c, j) => <th key={j} className="border-b border-line px-2 py-1 text-left font-medium">{inline(c)}</th>)}</tr></thead>
            <tbody>{body.map((r, k) => <tr key={k}>{r.map((c, j) => <td key={j} className="border-b border-line px-2 py-1">{inline(c)}</td>)}</tr>)}</tbody>
          </table>
        </div>,
      )
    } else if (/^#{1,4}\s/.test(line)) {
      out.push(<h4 key={i} className="mt-2 text-sm font-semibold">{inline(line.replace(/^#+\s/, ''))}</h4>)
    } else if (/^\s*[-*]\s/.test(line)) {
      out.push(<div key={i} className="flex gap-2 pl-1"><span aria-hidden>•</span><span>{inline(line.replace(/^\s*[-*]\s/, ''))}</span></div>)
    } else if (line.trim() === '') {
      out.push(<div key={i} className="h-2" />)
    } else {
      out.push(<p key={i}>{inline(line)}</p>)
    }
  }
  return <div className="space-y-0.5 text-sm leading-relaxed">{out}</div>
}
