import { useEffect, useState } from "react";
import { get, post } from "../api";
import type { BoundaryReport, DatasetRow, DryRun, ValidateResult } from "../types";
import { ErrorNote, num, Panel, pct, Select, Tag, useAction } from "../ui";

const APPROACH: Record<string, string> = { sql_tool: "SQL tool", rag: "RAG", sft: "Fine-tuned (SFT)", prompt_only: "Prompt only" };
const TASK: Record<string, string> = {
  live_status: "A parcel leaves customs after the data was captured",
  policy_change: "The claims policy is edited",
};

export function FineTuning() {
  const [kind, setKind] = useState<"sft" | "dpo">("sft");
  const [splitBy, setSplitBy] = useState<"group" | "row">("group");
  const [split, setSplit] = useState<"train" | "val">("train");
  const [changed, setChanged] = useState(false);
  const validation = useAction((k: string, s: string) => post<ValidateResult>("/finetuning/validate", { kind: k, split_by: s }));
  const boundary = useAction(() => get<BoundaryReport>("/finetuning/compare"));
  const dryRun = useAction(() => get<DryRun>("/finetuning/dry-run"));
  const [validate, loadBoundary, loadDryRun] = [validation.run, boundary.run, dryRun.run];
  useEffect(() => void validate(kind, splitBy), [kind, splitBy, validate]);
  useEffect(() => {
    void loadBoundary();
    void loadDryRun();
  }, [loadBoundary, loadDryRun]);

  const report = validation.data?.report;
  return (
    <div className="column">
      <Panel title="Which technique survives a change?" file="app/finetuning/compare_baseline.py">
        <ErrorNote message={boundary.error} />
        {boundary.busy && <p className="quiet">Asking every approach before and after the change…</p>}
        {boundary.data && (
          <>
            <div className="controls">
              <button aria-pressed={!changed} onClick={() => setChanged(false)}>
                Before the change
              </button>
              <button aria-pressed={changed} onClick={() => setChanged(true)}>
                After the change
              </button>
            </div>
            <div className="two">
              {Object.entries(TASK).map(([task, title]) => (
                <div key={task}>
                  <h4>{title}</h4>
                  <div className="scroll">
                    <table>
                      <thead>
                        <tr>
                          <th>Approach</th>
                          <th>Answer</th>
                          <th>To be right again</th>
                        </tr>
                      </thead>
                      <tbody>
                        {boundary.data!.freshness
                          .filter((row) => row.task === task)
                          .map((row) => {
                            const ok = changed ? row.after_change : row.before_change;
                            return (
                              <tr key={row.approach}>
                                <td>{APPROACH[row.approach] ?? row.approach}</td>
                                <td title={changed ? row.answer_after : undefined}>
                                  <Tag tone={ok ? "good" : "bad"}>{ok ? "correct" : "wrong"}</Tag>
                                </td>
                                <td>{row.to_update}</td>
                              </tr>
                            );
                          })}
                      </tbody>
                    </table>
                  </div>
                </div>
              ))}
            </div>
            <h4>Format and tone, where fine-tuning does make sense</h4>
            <div className="scroll">
              <table>
                <thead>
                  <tr>
                    <th>Prompt</th>
                    <th className="n">Valid JSON, first try</th>
                    <th className="n">House style</th>
                    <th className="n">Prompt tokens per answer</th>
                    <th>Why</th>
                  </tr>
                </thead>
                <tbody>
                  {boundary.data.formatting.map((row) => (
                    <tr key={row.approach}>
                      <td>{row.approach}</td>
                      <td className="n">{pct(row.first_try_valid)}</td>
                      <td className="n">{pct(row.house_style)}</td>
                      <td className="n">{num(row.avg_prompt_tokens, 0)}</td>
                      <td>{row.note}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="quiet">
              Examples in the prompt fix format and tone, and cost tokens on every call. SFT moves them into the weights once that cost matters. The
              fine-tuned row uses: {boundary.data.tuned_model}.
            </p>
          </>
        )}
      </Panel>

      <Panel title="Training data" file="app/finetuning/dataset_builder.py" config={`SPLIT_BY = ${splitBy}`}>
        <div className="controls">
          <Select label="Dataset" value={kind} options={["sft", "dpo"] as const} onChange={setKind} />
          <Select label="Split by" value={splitBy} options={["group", "row"] as const} onChange={setSplitBy} />
          <Select label="Show" value={split} options={["train", "val"] as const} onChange={setSplit} />
        </div>
        <ErrorNote message={validation.error} />
        {report && (
          <>
            <p className="tags">
              <Tag tone={report.ok ? "good" : "bad"}>{report.ok ? "all checks passed" : "problems found"}</Tag>
              {Object.entries(report.stats).map(([name, s]) => (
                <Tag key={name}>
                  {name}: {s.rows} rows, p95 {s.tokens_p95} tokens
                </Tag>
              ))}
              <Tag tone={report.leaked_rows ? "bad" : "good"}>{report.leaked_rows} leaked validation rows</Tag>
            </p>
            {report.neighbour_baseline !== null && (
              <p>
                Copying the closest training example already scores <b>{pct(report.neighbour_baseline)}</b> on validation routing. Always answering the most
                common label scores {pct(report.majority_baseline)}. A high first number means that the split leaks, not that a model learned.
              </p>
            )}
            {report.issues.map((issue) => (
              <div key={issue.message} className="chunk">
                <Tag tone={issue.severity === "error" ? "bad" : "warn"}>{issue.check}</Tag> {issue.message}
                {issue.examples.map((example) => (
                  <small key={example}>{example}</small>
                ))}
              </div>
            ))}
          </>
        )}
        <div className="rows">
          {validation.data?.preview[split]?.map((row, i) => <RowView key={i} row={row} />)}
        </div>
      </Panel>

      <Panel title="LoRA dry run" file="app/finetuning/train_lora.py" config="configs/lora_example.yaml">
        <ErrorNote message={dryRun.error} />
        {dryRun.data && (
          <>
            <dl className="tiles">
              {[
                ["Base model", dryRun.data.model.split("/").pop()],
                ["Frozen parameters", num(dryRun.data.base_parameters, 0)],
                ["Trainable parameters", `${num(dryRun.data.trainable_parameters, 0)} (${(dryRun.data.trainable_share * 100).toFixed(2)}%)`],
                ["Adapter size", `${dryRun.data.adapter_size_mb} MB`],
                ["Optimizer steps", num(dryRun.data.steps, 0)],
                ["GPU memory, estimated", `${dryRun.data.memory.total_gb} GB`],
              ].map(([title, value]) => (
                <div key={title}>
                  <dt>{title}</dt>
                  <dd>{value}</dd>
                </div>
              ))}
            </dl>
            <p className="quiet">{dryRun.data.memory.note}</p>
            <h4>First example, exactly as the model would see it</h4>
            <pre>{dryRun.data.rendered_example}</pre>
          </>
        )}
      </Panel>
    </div>
  );
}

function RowView({ row }: { row: DatasetRow }) {
  const turns = row.messages ?? row.prompt ?? [];
  return (
    <article className="chunk">
      <small>
        {row.task}, scenario {row.group}
      </small>
      {turns.map((m, i) => (
        <p key={i} className="prewrap">
          <code>{m.role}</code> {m.content}
        </p>
      ))}
      {row.chosen && (
        <p>
          <Tag tone="good">chosen</Tag> {row.chosen[0]?.content}
        </p>
      )}
      {row.rejected && (
        <p>
          <Tag tone="bad">rejected</Tag> {row.rejected[0]?.content}
        </p>
      )}
    </article>
  );
}
