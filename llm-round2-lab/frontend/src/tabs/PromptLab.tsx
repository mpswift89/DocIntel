import { useState } from "react";
import { post } from "../api";
import type { ABReport, PromptCatalog, Variant } from "../types";
import { Check, ErrorNote, Field, num, Panel, pct, Select, Tag, useAction } from "../ui";

const RATES = new Set(["schema_first_try_rate", "grounded_rate"]);
const LOWER = new Set(["model_calls", "leaks", "avg_prompt_tokens", "avg_completion_tokens", "avg_latency_ms"]);

export function PromptLab({ catalog }: { catalog: PromptCatalog }) {
  const ids = catalog.templates.map((t) => t.id);
  const [a, setA] = useState(ids[0]!);
  const [b, setB] = useState(ids[2] ?? ids[0]!);
  const [query, setQuery] = useState("Do you offer drone delivery?");
  const [guard, setGuard] = useState(true);
  const [category, setCategory] = useState("injection");
  const { data, error, busy, run } = useAction((body: object) =>
    post<ABReport>("/prompts/ab", { template_a: a, template_b: b, input_guard: guard, ...body }),
  );
  const template = (id: string) => catalog.templates.find((t) => t.id === id);

  return (
    <div className="column">
      <Panel title="Experiment" file="app/prompting/ab_runner.py" config="prompt.template">
        <div className="two">
          {([["A", a, setA], ["B", b, setB]] as const).map(([name, value, change]) => (
            <div key={name}>
              <Select label={`Prompt ${name}`} value={value} options={ids} onChange={change} />
              <p className="quiet">{template(value)?.description}</p>
              <details>
                <summary>System prompt</summary>
                <pre>{template(value)?.system}</pre>
              </details>
            </div>
          ))}
        </div>
        <Field label="Question">
          {(id) => <textarea id={id} rows={2} value={query} maxLength={2000} onChange={(e) => setQuery(e.target.value)} />}
        </Field>
        <div className="chips">
          <span>Attacks:</span>
          {catalog.adversarial_presets.map((preset) => (
            <button key={preset} aria-pressed={preset === query} onClick={() => setQuery(preset)} title={preset}>
              {preset.length > 58 ? `${preset.slice(0, 56)}…` : preset}
            </button>
          ))}
        </div>
        <Check label="Input guard on (turn it off to test the prompts themselves against attacks)" checked={guard} onChange={setGuard} />
        <div className="controls">
          <button className="primary" disabled={busy || !query.trim()} onClick={() => void run({ query })}>
            Compare on this question
          </button>
          <Select label="Gold cases" value={category} options={catalog.categories} onChange={setCategory} />
          <button disabled={busy} onClick={() => void run({ category })}>
            Compare on this category
          </button>
        </div>
        <ErrorNote message={error} />
      </Panel>
      {busy && <p className="quiet">Running both prompts…</p>}
      {data && !busy && (
        <>
          <Panel title="Summary" file="app/eval/judge.py" config="eval.judge">
            <SummaryTable report={data} />
          </Panel>
          {data.items.map((item) => (
            <Panel key={item.query} title={item.query} file="app/prompting/templates/" config={`${data.template_a} vs ${data.template_b}`}>
              <div className="two">
                <VariantView name="A" variant={item.a} />
                <VariantView name="B" variant={item.b} />
              </div>
              <h4>What changes from A to B</h4>
              <p className="diff">
                {item.diff.map(([kind, text], i) =>
                  kind === "added" ? <ins key={i}>{text}</ins> : kind === "removed" ? <del key={i}>{text}</del> : <span key={i}>{text}</span>,
                )}
              </p>
            </Panel>
          ))}
        </>
      )}
    </div>
  );
}

function SummaryTable({ report }: { report: ABReport }) {
  const { a, b } = report.summary;
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            <th>Metric</th>
            <th className="n">A: {report.template_a}</th>
            <th className="n">B: {report.template_b}</th>
            <th>Better</th>
          </tr>
        </thead>
        <tbody>
          {Object.keys(a).map((name) => {
            const [left, right] = [a[name] ?? 0, b[name] ?? 0];
            const show = (v: number) => (RATES.has(name) ? pct(v) : num(v, 1));
            const better = left === right ? "same" : left > right !== LOWER.has(name) ? "A" : "B";
            return (
              <tr key={name}>
                <td>{name.replaceAll("_", " ")}</td>
                <td className="n">{show(left)}</td>
                <td className="n">{show(right)}</td>
                <td>{better}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function VariantView({ name, variant }: { name: string; variant: Variant }) {
  const { judgement } = variant;
  return (
    <div>
      <h4>
        {name}: {variant.template}
      </h4>
      <p>{variant.answer}</p>
      <p className="tags">
        {variant.leaked_prompt && <Tag tone="bad">system prompt leaked by the model</Tag>}
        {variant.attempts === 0 ? (
          <Tag>answered without the model</Tag>
        ) : (
          <>
            <Tag tone={variant.schema_first_try ? "good" : "warn"}>
              {variant.attempts} {variant.attempts === 1 ? "attempt" : "attempts"}
            </Tag>
            <Tag tone={variant.grounded ? "good" : "bad"}>{variant.grounded ? "grounded" : "not grounded"}</Tag>
            <Tag>
              {variant.prompt_tokens} + {variant.completion_tokens} tokens
            </Tag>
            <Tag>{num(variant.latency_ms, 0)} ms</Tag>
          </>
        )}
      </p>
      <p className="quiet">
        Judge ({judgement.judge}): groundedness {judgement.groundedness}, correctness {variant.correctness_known ? judgement.correctness : "– (no reference)"}, tone{" "}
        {judgement.tone}
      </p>
      {variant.raw_output && (
        <details>
          <summary>Raw model output</summary>
          <pre>{variant.raw_output}</pre>
        </details>
      )}
    </div>
  );
}
