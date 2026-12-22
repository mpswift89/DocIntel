// Mirrors the Pydantic response models in app/. Only the fields the UI reads are listed.

export type Chunker = "fixed_size" | "recursive_sentence" | "markdown_header";
export type RetrieverMode = "vector_only" | "bm25_only" | "hybrid_rrf";

export interface Settings {
  prompt: { template: string };
  decoding: { temperature: number };
  rag: {
    chunker: Chunker;
    chunk_size: number;
    chunk_overlap: number;
    retriever: {
      mode: RetrieverMode;
      top_k: number;
      fetch_k: number;
      rrf_k: number;
      alpha: number;
      min_score: number;
      only_current: boolean;
    };
    reranker: { enabled: boolean };
  };
}

export interface ConfigResponse {
  settings: Settings;
  doc_types: string[];
}

export interface Health {
  provider: string;
  model: string;
  index: "fresh" | "stale" | "missing";
  embedder: string;
}

export interface Stage {
  name: string;
  ms: number;
  source: string;
  config_key: string;
  detail: Record<string, unknown>;
}

export interface ClaimCheck {
  claim: string;
  support: number;
  best_source: string | null;
  missing_numbers: string[];
  supported: boolean;
}

export interface Grounding {
  grounded: boolean;
  claims: ClaimCheck[];
  unknown_citations: string[];
}

export interface ChatResult {
  trace_id: string;
  route: string;
  status: "answered" | "clarify" | "refused" | "fallback";
  answer: string;
  needs_human: boolean;
  attempts: number;
  first_try_valid: boolean | null;
  grounding: Grounding | null;
  usage: { llm_calls: number; prompt_tokens: number; completion_tokens: number; cost_usd: number | null };
  latency_ms: number;
  trace: { stages: Stage[] };
}

export interface Message {
  role: string;
  content: string;
}

export interface PromptDetail {
  template: string;
  messages: Message[];
  tokens: Record<string, number>;
  total_tokens: number;
  budget: { window: number; reserved_for_output: number; warnings: string[] };
}

export interface Attempt {
  number: number;
  raw: string;
  outcome: "ok" | "parse_error" | "validation_error";
  error: string;
  response: { latency_ms: number; prompt_tokens: number; completion_tokens: number; simulated: boolean; usage_source: string };
}

export interface LlmDetail {
  provider: string;
  model: string;
  attempts: Attempt[];
  validated: Record<string, unknown> | null;
}

export interface SelectedChunk {
  chunk_id: string;
  section: string;
  text: string;
  rank_shift: number;
  rerank_score: number | null;
  vector_rank: number | null;
  bm25_rank: number | null;
}

export interface Candidate {
  chunk: { chunk_id: string; section: string; doc_type: string; effective_date: string; text: string; words: number };
  score: number;
  vector_score: number | null;
  vector_rank: number | null;
  bm25_score: number | null;
  bm25_rank: number | null;
  rerank_score: number | null;
  retrieval_rank: number;
  final_rank: number;
  rank_shift: number;
  selected: boolean;
}

export interface RagDebugRequest {
  query: string;
  chunker: Chunker;
  chunk_size: number;
  chunk_overlap: number;
  mode: RetrieverMode;
  top_k: number;
  fetch_k: number;
  rrf_k: number;
  alpha: number;
  min_score: number;
  only_current: boolean;
  reranker_enabled: boolean;
  doc_types: string[];
}

export interface RagDebugResponse {
  candidates: Candidate[];
  eligible: number;
  filtered_out: number;
  below_min_score: number;
  reranker: { kind: string; note: string };
  retrieve_ms: number;
  rerank_ms: number;
  index: { chunks: number; embedder: string; store: string };
}

export interface PromptTemplate {
  id: string;
  description: string;
  system: string;
}

export interface PromptCatalog {
  templates: PromptTemplate[];
  adversarial_presets: string[];
  categories: string[];
}

export interface Judgement {
  judge: string;
  rationale: string;
  groundedness: number;
  correctness: number;
  tone: number;
}

export interface Variant {
  template: string;
  status: string;
  answer: string;
  raw_output: string;
  leaked_prompt: boolean;
  attempts: number;
  schema_first_try: boolean | null;
  grounded: boolean | null;
  prompt_tokens: number;
  completion_tokens: number;
  latency_ms: number;
  judgement: Judgement;
  correctness_known: boolean;
}

export interface ABReport {
  template_a: string;
  template_b: string;
  items: { case_id: string | null; query: string; a: Variant; b: Variant; diff: [string, string][] }[];
  summary: Record<"a" | "b", Record<string, number>>;
}

export interface ReportSummary {
  report_id: string;
  label: string;
  created_at: string;
  provider: string;
  model: string;
  pass_rate: number;
  cases: number;
}

export interface CaseResult {
  id: string;
  category: string;
  query: string;
  passed: boolean;
  failures: string[];
  expected_route: string;
  route: string;
  answer: string;
  retrieved: string[];
  evidence_rank: number | null;
  has_evidence: boolean;
  latency_ms: number;
  judgement: Judgement | null;
}

export interface EvalReport {
  report_id: string;
  label: string;
  provider: string;
  model: string;
  simulated_latency: boolean;
  metrics: Record<string, number | null>;
  cases: CaseResult[];
}

export interface CaseFlip {
  id: string;
  category: string;
  query: string;
  a_failures: string[];
  b_failures: string[];
  a_answer: string;
  b_answer: string;
}

export interface Comparison {
  a: string;
  b: string;
  config_changes: Record<string, [unknown, unknown]>;
  metrics: { name: string; a: number | null; b: number | null; delta: number | null; verdict: string }[];
  regressions: CaseFlip[];
  improvements: CaseFlip[];
  still_failing: string[];
}

export interface DatasetRow {
  task: string;
  group: string;
  messages?: Message[];
  prompt?: Message[];
  chosen?: Message[];
  rejected?: Message[];
}

export interface DatasetReport {
  kind: string;
  split_by: string;
  ok: boolean;
  stats: Record<string, { rows: number; tokens_p50: number; tokens_p95: number; tokens_max: number }>;
  leaked_rows: number;
  neighbour_baseline: number | null;
  majority_baseline: number | null;
  issues: { severity: string; check: string; message: string; examples: string[] }[];
}

export interface ValidateResult {
  report: DatasetReport;
  preview: Record<string, DatasetRow[]>;
}

export interface BoundaryReport {
  provider: string;
  tuned_model: string;
  freshness: {
    task: string;
    approach: string;
    before_change: boolean;
    after_change: boolean;
    answer_after: string;
    to_update: string;
  }[];
  formatting: { approach: string; first_try_valid: number; house_style: number; avg_prompt_tokens: number; note: string }[];
  guide: [string, string, string][];
}

export interface DryRun {
  model: string;
  base_parameters: number;
  trainable_parameters: number;
  trainable_share: number;
  adapter_size_mb: number;
  steps: number;
  memory: { total_gb: number; note: string };
  rendered_example: string;
}
