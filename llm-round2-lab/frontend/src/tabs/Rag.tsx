import { useEffect, useState } from "react";
import { post } from "../api";
import type { Candidate, Chunker, RagDebugRequest, RagDebugResponse, RetrieverMode, Settings } from "../types";
import { Check, ErrorNote, num, NumberField, Panel, Select, Tag, useAction } from "../ui";

const CHUNKERS: Chunker[] = ["fixed_size", "recursive_sentence", "markdown_header"];
const MODES: RetrieverMode[] = ["vector_only", "bm25_only", "hybrid_rrf"];
const PRESETS = [
  "What does POL-CUS-07 require?",
  "Which documents does POL-CUS-17 ask for?",
  "My box arrived smashed, how long do I have to complain?",
  "Can a friend pick up my box instead of me?",
  "How much perfume can I send by air in one parcel?",
];

export function Rag({ settings, docTypes }: { settings: Settings; docTypes: string[] }) {
  const { rag } = settings;
  const defaults: RagDebugRequest = {
    query: PRESETS[0]!,
    chunker: rag.chunker,
    chunk_size: rag.chunk_size,
    chunk_overlap: rag.chunk_overlap,
    ...rag.retriever,
    reranker_enabled: rag.reranker.enabled,
    doc_types: [],
  };
  const [form, setForm] = useState(defaults);
  const { data, error, busy, run } = useAction((body: RagDebugRequest) => post<RagDebugResponse>("/rag/debug", body));
  const set = (change: Partial<RagDebugRequest>) => setForm((now) => ({ ...now, ...change }));

  // Search again shortly after the last change, so every control shows its effect immediately.
  useEffect(() => {
    if (!form.query.trim()) return;
    const timer = setTimeout(() => void run(form), 250);
    return () => clearTimeout(timer);
  }, [form, run]);

  return (
    <div className="side">
      <div className="column">
        <Panel title="Chunking" file="app/rag/chunkers.py" config="rag.chunker">
          <Select label="Chunker" value={form.chunker} options={CHUNKERS} onChange={(chunker) => set({ chunker })} />
          <div className="pair">
            <NumberField
              label="Chunk size"
              hint="words"
              value={form.chunk_size}
              min={5}
              max={2000}
              onChange={(chunk_size) => set({ chunk_size, chunk_overlap: Math.min(form.chunk_overlap, chunk_size - 1) })}
            />
            <NumberField label="Overlap" hint="words" value={form.chunk_overlap} min={0} max={form.chunk_size - 1} onChange={(chunk_overlap) => set({ chunk_overlap })} />
          </div>
        </Panel>
        <Panel title="Retrieval" file="app/rag/retriever.py" config={`rag.retriever.mode = ${form.mode}`}>
          <Select label="Mode" value={form.mode} options={MODES} onChange={(mode) => set({ mode })} />
          <div className="pair">
            <NumberField label="top_k" hint="sent to the prompt" value={form.top_k} min={1} max={20} onChange={(top_k) => set({ top_k })} />
            <NumberField label="fetch_k" hint="candidates" value={form.fetch_k} min={1} max={100} onChange={(fetch_k) => set({ fetch_k })} />
          </div>
          {form.mode === "hybrid_rrf" && (
            <div className="pair">
              <NumberField label="RRF k" value={form.rrf_k} min={0} max={1000} onChange={(rrf_k) => set({ rrf_k })} />
              <NumberField label="alpha" hint="1 = vector, 0 = BM25" value={form.alpha} min={0} max={1} step={0.1} onChange={(alpha) => set({ alpha })} />
            </div>
          )}
          <NumberField label="min_score" hint="on the mode's own 0–1 score" value={form.min_score} min={0} max={1} step={0.05} onChange={(min_score) => set({ min_score })} />
          <Check label="Only policies in force today" checked={form.only_current} onChange={(only_current) => set({ only_current })} />
          <fieldset>
            <legend>Document types {form.doc_types.length === 0 && "(all)"}</legend>
            {docTypes.map((type) => (
              <Check
                key={type}
                label={type}
                checked={form.doc_types.includes(type)}
                onChange={(on) => set({ doc_types: on ? [...form.doc_types, type] : form.doc_types.filter((t) => t !== type) })}
              />
            ))}
          </fieldset>
        </Panel>
        <Panel title="Reranking" file="app/rag/reranker.py" config="rag.reranker.enabled">
          <Check label="Rerank the candidates" checked={form.reranker_enabled} onChange={(reranker_enabled) => set({ reranker_enabled })} />
        </Panel>
        <button onClick={() => setForm(defaults)}>Reset to the config file</button>
      </div>
      <Panel title="Ranked chunks" file="app/rag/search.py">
        <input aria-label="Search query" value={form.query} maxLength={2000} onChange={(e) => set({ query: e.target.value })} />
        <div className="chips">
          {PRESETS.map((preset) => (
            <button key={preset} aria-pressed={preset === form.query} onClick={() => set({ query: preset })}>
              {preset}
            </button>
          ))}
        </div>
        <ErrorNote message={error} />
        {data && !error && <Results data={data} busy={busy} topK={form.top_k} />}
      </Panel>
    </div>
  );
}

function Results({ data, busy, topK }: { data: RagDebugResponse; busy: boolean; topK: number }) {
  return (
    <div className={busy ? "stale" : undefined}>
      <p className="tags">
        <Tag>{data.index.chunks} chunks in the index</Tag>
        <Tag>{data.filtered_out} removed by metadata</Tag>
        {data.below_min_score > 0 && <Tag>{data.below_min_score} below min_score</Tag>}
        <Tag>embedder {data.index.embedder}</Tag>
        <Tag>store {data.index.store}</Tag>
        <Tag>reranker {data.reranker.kind}</Tag>
        <Tag>{num(data.retrieve_ms + data.rerank_ms, 1)} ms</Tag>
        {data.reranker.note && <Tag tone="warn">{data.reranker.note}</Tag>}
      </p>
      {data.candidates.length === 0 ? (
        <p className="empty">Nothing matched. Lower min_score, or allow more document types.</p>
      ) : (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Rank</th>
                <th>Moved</th>
                <th>Chunk</th>
                <th className="n">Cosine (rank)</th>
                <th className="n">BM25 (rank)</th>
                <th className="n">Mode score</th>
                <th className="n">Rerank</th>
              </tr>
            </thead>
            <tbody>
              {data.candidates.map((hit) => (
                <Row key={hit.chunk.chunk_id} hit={hit} cut={hit.final_rank === topK} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function Row({ hit, cut }: { hit: Candidate; cut: boolean }) {
  const { chunk } = hit;
  const ranked = (score: number | null, rank: number | null) => (rank === null ? `${num(score)} (–)` : `${num(score)} (${rank})`);
  return (
    <tr className={`${hit.selected ? "" : "muted"} ${cut ? "cut" : ""}`}>
      <td>{hit.final_rank}</td>
      <td title={`Rank ${hit.retrieval_rank} before reranking`}>
        {hit.rank_shift === 0 ? "–" : hit.rank_shift > 0 ? `▲ ${hit.rank_shift}` : `▼ ${-hit.rank_shift}`}
      </td>
      <td className="wide">
        <details>
          <summary>
            <b>{chunk.chunk_id}</b> {chunk.section}
          </summary>
          <small>
            {chunk.doc_type}, effective {chunk.effective_date}, {chunk.words} words
          </small>
          <p className="prewrap">{chunk.text}</p>
        </details>
      </td>
      <td className="n">{ranked(hit.vector_score, hit.vector_rank)}</td>
      <td className="n">{ranked(hit.bm25_score, hit.bm25_rank)}</td>
      <td className="n">{num(hit.score)}</td>
      <td className="n">{num(hit.rerank_score)}</td>
    </tr>
  );
}
