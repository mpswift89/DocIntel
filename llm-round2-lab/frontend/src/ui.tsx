import { useCallback, useId, useRef, useState, type ReactNode } from "react";

/** Names the backend file and config key behind a panel. */
export function SourceBadge({ file, config }: { file: string; config?: string }) {
  return (
    <code className="badge" title="Backend file and config key that produce this">
      {file}
      {config && <span> → {config}</span>}
    </code>
  );
}

export function Panel(props: { title: string; file: string; config?: string; children: ReactNode; actions?: ReactNode }) {
  return (
    <section className="panel">
      <header>
        <h2>{props.title}</h2>
        <SourceBadge file={props.file} config={props.config} />
        {props.actions && <div className="actions">{props.actions}</div>}
      </header>
      {props.children}
    </section>
  );
}

type Tone = "good" | "bad" | "warn" | "plain";
const MARKS: Record<Tone, string> = { good: "✓", bad: "✕", warn: "!", plain: "" };

/** State is always shown as mark + word; the color only reinforces it. */
export function Tag({ tone = "plain", children }: { tone?: Tone; children: ReactNode }) {
  return (
    <span className={`tag ${tone}`}>
      {MARKS[tone] && <b aria-hidden="true">{MARKS[tone]}</b>}
      {children}
    </span>
  );
}

export function ErrorNote({ message }: { message: string | null }) {
  return message ? (
    <p className="error" role="alert">
      {message}
    </p>
  ) : null;
}

export function Field({ label, children, hint }: { label: string; children: (id: string) => ReactNode; hint?: string }) {
  const id = useId();
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      {children(id)}
      {hint && <small>{hint}</small>}
    </div>
  );
}

export function Select<T extends string>(props: { label: string; value: T; options: readonly T[]; onChange: (value: T) => void }) {
  return (
    <Field label={props.label}>
      {(id) => (
        <select id={id} value={props.value} onChange={(e) => props.onChange(e.target.value as T)}>
          {props.options.map((option) => (
            <option key={option}>{option}</option>
          ))}
        </select>
      )}
    </Field>
  );
}

export function NumberField(props: {
  label: string;
  value: number;
  min: number;
  max: number;
  step?: number;
  hint?: string;
  onChange: (value: number) => void;
}) {
  // Keep the raw text so that clearing the box to type a new number does not snap to 0.
  const [draft, setDraft] = useState<string | null>(null);
  return (
    <Field label={props.label} hint={props.hint}>
      {(id) => (
        <input
          id={id}
          type="number"
          min={props.min}
          max={props.max}
          step={props.step ?? 1}
          value={draft ?? props.value}
          onChange={(e) => {
            setDraft(e.target.value);
            const next = e.target.valueAsNumber;
            if (Number.isFinite(next)) props.onChange(Math.min(props.max, Math.max(props.min, next)));
          }}
          onBlur={() => setDraft(null)}
        />
      )}
    </Field>
  );
}

export function Check({ label, checked, onChange }: { label: string; checked: boolean; onChange: (value: boolean) => void }) {
  return (
    <label className="check">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      {label}
    </label>
  );
}

export function Json({ value }: { value: unknown }) {
  return <pre>{typeof value === "string" ? value : JSON.stringify(value, null, 2)}</pre>;
}

export const num = (value: number | null | undefined, digits = 3): string =>
  value === null || value === undefined ? "–" : Number(value.toFixed(digits)).toLocaleString("en-US", { maximumFractionDigits: digits });

export const pct = (value: number | null | undefined): string => (value === null || value === undefined ? "–" : `${Math.round(value * 100)}%`);

/** Runs one async action at a time. A newer call wins over an older one that is still on its way. */
export function useAction<A extends unknown[], T>(action: (...args: A) => Promise<T>) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const latest = useRef(0);
  const ref = useRef(action);
  ref.current = action;
  const run = useCallback(async (...args: A): Promise<T | null> => {
    const ticket = ++latest.current;
    setBusy(true);
    setError(null);
    try {
      const result = await ref.current(...args);
      if (ticket === latest.current) setData(result);
      return result;
    } catch (cause) {
      if (ticket === latest.current) setError(cause instanceof Error ? cause.message : String(cause));
      return null;
    } finally {
      if (ticket === latest.current) setBusy(false);
    }
  }, []);
  return { data, error, busy, run };
}
