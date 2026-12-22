import { useCallback, useEffect, useState } from "react";
import { get, post } from "../api";
import type { CaseFlip, Comparison, EvalReport, PromptCatalog, ReportSummary, RetrieverMode, Settings } from "../types";
import { Check, ErrorNote, Field, num, Panel, pct, Select, Tag, useAction } from "../ui";

const HEADLINE: [string, string, (v: number | null | undefined) => string][] = [
  ["pass_rate", "Cases passed", pct],
  ["routing_accuracy", "Routing accuracy", pct],
  ["recall_at_k", "Recall@K", pct],
  ["evidence_recall_at_k", "Evidence recall@K", pct],
  ["mrr", "MRR", num],
  ["schema_first_try_rate", "Valid on first try", pct],
  ["judge_groundedness", "Judge: groundedness", (v) => `${num(v, 2)} / 5`],
  ["judge_correctness", "Judge: correctness", (v) => `${num(v, 2)} / 5`],
  ["judge_tone", "Judge: tone", (v) => `${num(v, 2)} / 5`],
  ["latency_p95_ms", "Latency p95", (v) => `${num(v, 0)} ms`],
];

const MODES: RetrieverMode[] = ["hybrid_rrf", "vector_only", "bm25_only"];

export function Evals({ settings, catalog }: { settings: Settings; catalog: PromptCatalog }) {
  const [label, setLabel] = useState("ui");
  const [mode, setMode] = useState<RetrieverMode>(settings.rag.retriever.mode);
  const [template, setTemplate] = useState(settings.prompt.template);
  const [reranker, setReranker] = useState(settings.rag.reranker.enabled);
  const [repair, setRepair] = useState(true);
  const [a, setA] = useState("");
  const [b, setB] = useState("");
  const list = useAction(() => get<ReportSummary[]>("/eval/reports"));
  const report = useAction((id: string) => get<EvalReport>(`/eval/reports/${encodeURIComponent(id)}`));
  const diff = useAction((x: string, y: string) => get<Comparison>(`/eval/compare?a=${encodeURIComponent(x)}&b=${encodeURIComponent(y)}`));
  const evaluation = useAction((body: object) => post<EvalReport>("/eval/run", body));

  const loadList = list.run;
  const loadReport = report.run;
  const compare = diff.run;
  const refresh = useCallback(async () => {
    const reports = await loadList();
    const [newest, previous] = reports ?? [];
    if (!newest) return;
    void loadReport(newest.report_id);
    setB(newest.report_id);
    setA((previous ?? newest).report_id);
  }, [loadList, loadReport]);
  useEffect(() => void refresh(), [refresh]);
  useEffect(() => {
    if (a && b && a !== b) void compare(a, b);
  }, [a, b, compare]);

  async function start() {
    const done = await evaluation.run({
      label: label.trim() || "ui",
      overrides: { "rag.retriever.mode": mode, "rag.reranker.enabled": reranker, "prompt.template": template, "structured.repair_enabled": repair },
    });
    if (done) await refresh();
  }

  const reports = list.data ?? [];
  return (
    <div className="column">
      <Panel title="Run the gold set" file="app/eval/runner.py" config="eval.dataset">
        <div className="controls">
          <Field label="Label">{(id) => <input id={id} value={label} maxLength={40} onChange={(e) => setLabel(e.target.value)} />}</Field>
          <Select label="Retriever" value={mode} options={MODES} onChange={setMode} />
          <Select label="Prompt" value={template} options={catalog.templates.map((t) => t.id)} onChange={setTemplate} />
          <Check label="Reranker" checked={reranker} onChange={setReranker} />
          <Check label="Repair loop" checked={repair} onChange={setRepair} />
          <button className="primary" disabled={evaluation.busy} onClick={() => void start()}>
            {evaluation.busy ? "Running…" : "Run evaluation"}
          </button>
        </div>
        <p className="quiet">With the mock this takes about a second. A real model needs a few seconds per case.</p>
        <ErrorNote message={evaluation.error ?? list.error} />
      </Panel>

      {reports.length === 0 && !list.busy && !list.error && <p className="empty">No reports yet. Run an evaluation to create the first one.</p>}
      {reports.length > 0 && (
        <Panel title="Report" file="app/eval/metrics.py">
          <ReportPicker label="Saved run" reports={reports} value={report.data?.report_id ?? ""} onChange={(id) => void loadReport(id)} />
          <ErrorNote message={report.error} />
          {report.data && <ReportView report={report.data} />}
        </Panel>
      )}
      {reports.length > 1 && (
        <Panel title="Compare two runs" file="app/eval/runner.py" config="--compare">
          <div className="two">
            <ReportPicker label="A (before)" reports={reports} value={a} onChange={setA} />
            <ReportPicker label="B (after)" reports={reports} value={b} onChange={setB} />
          </div>
          <ErrorNote message={diff.error} />
          {a === b ? <p className="empty">Pick two different runs.</p> : diff.data && <DiffView result={diff.data} />}
        </Panel>
      )}
    </div>
  );
}

function ReportPicker(props: { label: string; reports: ReportSummary[]; value: string; onChange: (id: string) => void }) {
  return (
    <Field label={props.label}>
      {(id) => (
        <select id={id} value={props.value} onChange={(e) => props.onChange(e.target.value)}>
          {props.reports.map((r) => (
            <option key={r.report_id} value={r.report_id}>
              {r.label} · {r.model} · {pct(r.pass_rate)} of {r.cases} · {r.created_at.replace("T", " ")}
            </option>
          ))}
        </select>
      )}
    </Field>
  );
}

function ReportView({ report }: { report: EvalReport }) {
  const [onlyFailed, setOnlyFailed] = useState(false);
  const cases = report.cases.filter((c) => !onlyFailed || !c.passed);
  return (
    <>
      <dl className="tiles">
        {HEADLINE.map(([key, title, show]) => (
          <div key={key}>
            <dt>
              {title}
              {key.startsWith("latency") && report.simulated_latency && " (simulated)"}
            </dt>
            <dd>{show(report.metrics[key])}</dd>
          </div>
        ))}
      </dl>
      <Check label="Only failed cases" checked={onlyFailed} onChange={setOnlyFailed} />
      {cases.length === 0 && <p className="empty">Every case passed.</p>}
      {cases.length > 0 && (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Case</th>
                <th>Result</th>
                <th>Question and answer</th>
                <th>Route</th>
                <th className="n">Evidence rank</th>
                <th className="n">G / C / T</th>
              </tr>
            </thead>
            <tbody>
              {cases.map((c) => (
                <tr key={c.id}>
                  <td className="nowrap">{c.id}</td>
                  <td>
                    <Tag tone={c.passed ? "good" : "bad"}>{c.passed ? "pass" : "fail"}</Tag>
                  </td>
                  <td className="wide">
                    <details>
                      <summary>{c.query}</summary>
                      <p>{c.answer}</p>
                      {c.retrieved.length > 0 && <small>Retrieved: {c.retrieved.join(", ")}</small>}
                      {c.judgement && <small>Judge: {c.judgement.rationale}</small>}
                    </details>
                    {c.failures.map((failure) => (
                      <small key={failure} className="error">
                        {failure}
                      </small>
                    ))}
                  </td>
                  <td>{c.route}</td>
                  <td className="n">{c.has_evidence ? (c.evidence_rank ?? "missed") : "–"}</td>
                  <td className="n nowrap">
                    {c.judgement ? `${c.judgement.groundedness} / ${c.judgement.correctness} / ${c.judgement.tone}` : "–"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

function DiffView({ result }: { result: Comparison }) {
  const changed = result.metrics.filter((m) => m.verdict !== "same");
  const settings = Object.entries(result.config_changes);
  return (
    <>
      <h4>Config changes</h4>
      {settings.length === 0 ? (
        <p>None. A difference comes from code, documents, data or sampling.</p>
      ) : (
        <ul className="plain">
          {settings.map(([key, [before, after]]) => (
            <li key={key}>
              <code>{key}</code>: {String(before)} → <b>{String(after)}</b>
            </li>
          ))}
        </ul>
      )}
      <Flips title="Regressions" tone="bad" flips={result.regressions} />
      <Flips title="Improvements" tone="good" flips={result.improvements} />
      {result.still_failing.length > 0 && <p className="quiet">Failing in both runs: {result.still_failing.join(", ")}</p>}
      <h4>Metrics that moved</h4>
      {changed.length === 0 ? (
        <p>None.</p>
      ) : (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Metric</th>
                <th className="n">A</th>
                <th className="n">B</th>
                <th className="n">Change</th>
                <th>Verdict</th>
              </tr>
            </thead>
            <tbody>
              {changed.map((m) => (
                <tr key={m.name}>
                  <td>{m.name.replaceAll("_", " ")}</td>
                  <td className="n">{num(m.a)}</td>
                  <td className="n">{num(m.b)}</td>
                  <td className="n">{m.delta === null ? "–" : `${m.delta > 0 ? "+" : ""}${num(m.delta)}`}</td>
                  <td>{m.verdict === "n/a" ? "n/a" : <Tag tone={m.verdict === "better" ? "good" : "bad"}>{m.verdict}</Tag>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

function Flips({ title, tone, flips }: { title: string; tone: "good" | "bad"; flips: CaseFlip[] }) {
  return (
    <>
      <h4>
        {title}: {flips.length}
      </h4>
      {flips.map((flip) => (
        <details key={flip.id} className="flip">
          <summary>
            <Tag tone={tone}>{tone === "bad" ? "pass to fail" : "fail to pass"}</Tag> <b>{flip.id}</b> {flip.query}
          </summary>
          <p className="error">{[...flip.a_failures, ...flip.b_failures].join("; ")}</p>
          <div className="two">
            <div>
              <h4>A</h4>
              <p>{flip.a_answer}</p>
            </div>
            <div>
              <h4>B</h4>
              <p>{flip.b_answer}</p>
            </div>
          </div>
        </details>
      ))}
    </>
  );
}
