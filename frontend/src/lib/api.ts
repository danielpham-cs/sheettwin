// Thin client for the SheetIR FastAPI backend (proxied under /api by next.config.ts).
import { BASE } from "./base";

/** One stored result: the workbook file it came from (by content hash) and how it was parsed. */
export type Workbook = {
  id: string; // first 12 hex digits of the file's SHA-256: the same bytes always give the same result
  name: string; // file name at the first upload
  aliases: string[]; // other names the same bytes were uploaded under
  sha256: string;
  size: number | null;
  file_modified: string | null; // last-modified time on the uploader's machine
  first_uploaded: string | null;
  last_uploaded: string | null;
  uploads: number;
  built_at: string | null;
  sheetir_version: string | null;
  ir_schema: string | null;
  table_scorer: string;
  high_issues: number;
  status: ParseStatus;
  error: ParseError | null; // why the last parse failed
  version: number; // among results with the same file name, by first upload
  versions: number;
  previous: string | null; // id of the previous version
  /** "dataset": a folder of headerless numeric CSV files imported as one table (sheetir/dataset.py), not parsed. */
  kind?: "workbook" | "dataset";
  files?: number | null; // a dataset's files, rows and columns
  rows?: number | null;
  columns?: number | null;
};

export type IngestResult = {
  id: string; name: string; duplicate: boolean; first_uploaded: string | null; reparsed: boolean;
  failed: boolean; status: ParseStatus; error?: ParseError; counts: Record<string, number> | null;
  kind?: "workbook" | "dataset";
  /** A workbook upload with no table, no formula and nearly only numbers: offer to import it as a dataset. */
  suggest_dataset?: boolean;
  stats?: DatasetStats; // a dataset's
};

export type DatasetStats = {
  rows: number; files: number; parts: number; layers: number; columns: number; named_columns: number;
};
/** One data column of a dataset: its statistics and, once named from the project's documents, its meaning. */
export type DatasetColumn = {
  name: string; index: number; count: number; min: number | null; max: number | null; zeros: number;
  empty_layers: string; // "1–18": layers where the column has no value
  unit: string | null; label: string | null; definition: string | null; description: string | null;
};
export type DatasetSummary = {
  kind: "dataset"; id: string; name: string; table: string; stats: DatasetStats; built_at: string | null;
  parts: { part: number | null; folder: string | null; files: number; first_layer: number | null; last_layer: number | null; rows: number }[];
  layers: { count: number; first: number | null; last: number | null };
  warnings: string[]; // what an answer over the data must account for (empty layers, zeros that mean "none")
  /** The same, structured, to be said in the UI's language. */
  notes: DatasetNote[];
  description: string;
  dictionary: boolean; // the columns are named from a document
  columns: DatasetColumn[];
  /** The columns in groups for the data browser to show together (sheetir/dataset_rows.py); label null: the
   * columns with no suffix. */
  groups: { key: string; label: string | null; columns: string[] }[];
};

/** Which rows of a dataset (whole files: a file, a part, layers) and the filters a row must meet
 * ("column:op:number", op one of eq ne gt ge lt le). */
export type DatasetScope = {
  file?: string | null; part?: number | null; layer_min?: number | null; layer_max?: number | null;
  layers?: number[] | null; filters?: string[];
};
/** The rows an answer's query read, as its source carries them (sheetir/agent/provenance.py). `complete` false: the
 * query had conditions the browser cannot show, so it may list more rows than the query used. */
export type DatasetSource = DatasetScope & { complete: boolean };
/** A dataset's data quality (sheetir/dataset_report.py). */
export type DatasetFinding = {
  kind: "empty_layers" | "empty_all" | "zeros" | "constant" | "negative" | "outliers" | "missing_layers" | "short_layers";
  severity: "warning" | "info"; columns?: string; layers?: string; share?: number; value?: number; rows?: number;
  min?: number; low?: number; high?: number; part?: number; median?: number;
  examples?: { file: string; line: number; layer: number | null }[];
};
export type DatasetQuality = {
  name: string; rows: number; key_column: string | null; zero_columns: string[];
  columns: { name: string; index: number; label: string | null; unit: string | null; count: number; min: number | null;
    max: number | null; mean: number | null; zeros: number; zero_share: number; empty_layers: string; outliers: number;
    negative: number }[];
  findings: DatasetFinding[];
  layers: { part: number | null; layer: number | null; rows: number }[];
  groups: { column: string; label: string | null; unit: string | null; values: { value: number; rows: number }[] }[];
};
export type DatasetTrend = { column: string; exclude_zeros: boolean;
  points: { part: number | null; layer: number | null; rows: number; avg: number | null; min: number | null; max: number | null }[] };
export type DatasetCompare = { by: string; column: string; exclude_zeros: boolean;
  groups: { value: number; rows: number; avg: number | null; min: number | null; max: number | null }[] };
export type DatasetCoverage = { groups: { key: string; label: string | null; column: string }[];
  layers: { part: number | null; layer: number | null; share: number[] }[] };
export type DatasetFiles = { zero_column: string | null; files: { file: string; part: number | null; layer: number | null; rows: number; zeros: number | null }[] };
export type DatasetRows = {
  columns: string[]; total: number; kept: number; offset: number; limit: number; filters: string[];
  rows: { file: string; line: number; layer: number | null; kept: boolean; values: (number | null)[] }[];
};

function scopeParams(scope: DatasetScope, cols?: string[]): URLSearchParams {
  const q = new URLSearchParams();
  if (scope.file) q.set("file", scope.file);
  if (scope.part !== null && scope.part !== undefined) q.set("part", String(scope.part));
  if (scope.layer_min !== null && scope.layer_min !== undefined) q.set("layer_min", String(scope.layer_min));
  if (scope.layer_max !== null && scope.layer_max !== undefined) q.set("layer_max", String(scope.layer_max));
  if (scope.layers?.length) q.set("layers", scope.layers.join(","));
  for (const f of scope.filters ?? []) q.append("f", f);
  if (cols?.length) q.set("cols", cols.join(","));
  return q;
}
export type DatasetNote =
  | { kind: "empty_all"; columns: string }
  | { kind: "empty_layers"; columns: string; layers: string }
  | { kind: "zeros"; columns: string; share: number }
  | { kind: "constant"; columns: string; value: number };
export type DictionaryEntry = { index: number; label: string; unit: string | null; definition: string; page?: number | null };
export type DictionarySuggestion = {
  doc: { id: string; name: string }; method: "rules" | "llm"; columns: number; entries: DictionaryEntry[];
  problems: { missing: number[]; out_of_range: number[]; no_unit: number[] };
  candidates: { id: string; name: string; found: number }[];
};

/** A suggested edit for a formula SheetIR cannot follow fully (sheetir/fixes.py). `fix` is the replacement formula,
 * when there is one; `advice` lists the issue kinds left for the user to handle; `blocked` says why a fix cannot be
 * written into the file. */
export type FixSuggestion = {
  cell: string;
  formula: string | null;
  issues: { kind: string; detail: string }[];
  fix: string | null;
  changes: { kind: string; function?: string; target?: string; old?: string; new?: string }[];
  inputs: { cell: string; value: unknown }[];
  advice: string[];
  blocked?: "shared_formula" | "array_formula" | "not_found";
};
export type FixSuggestions = { can_apply: boolean; fixes: FixSuggestion[] };

/** One issue, with the fix SheetIR recommends (sheetir/fixes.py `recommend`): the cells it would change and their new
 * contents, as typed in Excel. `current` holds those cells' contents now (and the issue's own cell). */
export type IssueEntry = {
  cell: string; group_id: number | null; kind: string; severity: "high" | "medium" | "low"; detail: string;
  recommendation: { type: string; params: Record<string, unknown>; edits: Record<string, string> } | null;
  current: Record<string, string>;
  ignorable: boolean;
  blocked?: Record<string, "shared_formula" | "array_formula" | "not_found">;
  /** In each UI language: what is wrong in plain words, what to do, what it affects (sheetir/explain.py). */
  explain?: Record<string, IssueExplanation>;
  /** The issue drawn in place: an excerpt of its sheet with what to look at marked (sheetir/issue_view.py). */
  grid?: IssueGridData | null;
};
export type IssueExplanation = { title: string; text: string; fix: string | null; impact: string | null };
export type GridMark = "bad" | "ok" | "ok_row" | "ref_bad" | "ref_good" | "warn";
export type IssueGridData = {
  sheet: string;
  focus: string; // A1 of the issue's cell
  mode: "window" | "compare"; // rows around the issue, or rows of the same kind side by side
  rows: number[];
  cols: { col: number; letter: string; label: string | null }[];
  row_labels: Record<string, string>;
  cells: Record<string, { v: unknown; f: string | null; nf: string | null }>; // by A1
  marks: Record<string, GridMark>; // by A1
  highlight: string[]; // parts of the issue cell's formula to highlight
};
/** A fix computed before it is applied (POST /api/workbooks/{id}/preview): each edited cell, then every formula cell
 * whose value changes, before and after. */
export type PreviewRow = {
  cell: string; caption: string | null; base: unknown; value: unknown; delta: number | null; edited: boolean;
  status: string; nf: string | null;
  /** "reference": Excel saved no value and the twin cannot compute this cell, so `base` is pycel's. */
  base_from?: "reference";
};
export type PreviewResult = { cells: PreviewRow[]; n_changed: number; truncated: boolean; notices: { code: string; n: number }[] };
export type IgnoredIssue = { cell: string; kind: string; severity: string; detail: string; note: string | null; at: string | null };
export type ResolveData = { can_apply: boolean; issues: IssueEntry[]; ignored: IgnoredIssue[] };
export type IssuePage = {
  issues: Pick<IssueEntry, "cell" | "kind" | "severity" | "detail" | "explain" | "grid">[];
  ignored: IgnoredIssue[];
  counts: Partial<Record<Severity, number>>;
};
export type IssueKey = { cell: string; kind: string; detail: string };

export type DiffResult = {
  counts: { added: number; removed: number; changed: number };
  identical: boolean;
  sheets_added: string[];
  sheets_removed: string[];
  cells: { cell_id: string; change: "added" | "removed" | "changed"; old: string | null; new: string | null }[];
  truncated: boolean;
};

export type Summary = {
  id: string;
  name: string;
  sheets: string[];
  counts: Record<"cells" | "formulas" | "groups" | "tables" | "params" | "outputs", number>;
  checks: { name: string; passed: number; severity: string; detail: string }[];
  issues_by_kind: { kind: string; severity: string; n: number }[];
  stale?: boolean; // built with an older IR schema: re-parse to get tables as the current SheetIR detects them
  status?: ParseStatus;
  verification?: Verification | null;
  load_warnings?: string[]; // e.g. "styles_dropped": the formatting part was unreadable and ignored
  user_tables?: Record<string, TableSpec[]>; // sheets whose tables the user defined
  catalog?: CatalogBrief; // clean tables, families and cards the query agent works from
};

/** A table the user defined: its range, how many of its first rows are the header, whether the last is a total. */
export type TableSpec = { range: string; header_rows: number; total: boolean; name?: string };

/** How a parse went. verified: the IR was checked against the workbook re-read independently and every formula is
 * understood; partial: checked, but some formulas cannot be followed fully; check_failed: the check found a difference;
 * unverified: not checked (older IR, or the check could not run); failed: the file could not be parsed. */
export type ParseStatus = "verified" | "partial" | "check_failed" | "unverified" | "failed" | "dataset";

export type Verification = {
  status: ParseStatus;
  error?: string;
  seconds?: number;
  checks: {
    content?: { cells: number; formulas: number; matched: number; n_missing: number; n_extra: number; n_wrong: number;
      missing: string[]; extra: string[]; wrong: { cell: string; excel: string; ir: string }[]; pass: boolean };
    rebuild?: { cells: number; identical: number; pass: boolean };
    references?: { formulas: number; agree: number; checked: number; skipped: number;
      differ: { cell: string; formula: string; only_tokenizer: string[]; only_ir: string[] }[]; pass: boolean };
    groups?: { groups: number; members: number; ok: number; bad: { cell: string; expected: string; actual: string | null }[]; pass: boolean };
  };
  coverage: {
    formulas: number; understood: number; n_not_understood: number;
    not_understood: { cell: string; kind: string; detail: string }[];
    ignored: { kind: string; count: number }[];
  } | null;
};

export type ParseError = { kind: string; detail: string; at: string; sheetir_version: string };

export type Severity = "high" | "medium" | "low";
export type Role = "input" | "derived" | "output" | "label" | "orphan";

export type SheetCell = {
  cell_id: string;
  row: number;
  col: number;
  a1: string;
  vtype: string;
  role: Role;
  value: unknown;
  cached: unknown;
  /** A formula Excel saved no value for: the value SheetTwin computes (its Python twin, or pycel for INDIRECT…). */
  computed?: unknown;
  formula: string | null;
  group_id: number | null;
  semantic: string | null;
  number_format: string | null;
  table_id: number | null;
};

export type TableInfo = {
  table_id: number;
  sheet: string;
  name: string;
  kind: string;
  source: "detected" | "listobject" | "user";
  header_row: number | null;
  header_top?: number | null; // first row of a multi-row header (newer IR only)
  row_start: number;
  row_end: number;
  col_start: number;
  col_end: number;
  key_col: number | null;
  total_row: number | null;
  confidence?: number | null;
  fields: { col: number; header: string; name: string; unit: string | null; kind: "data" | "derived" }[];
};

export type SheetData = {
  cells: SheetCell[];
  issues: { cell_id: string; kind: string; severity: Severity }[];
  tables: TableInfo[];
  params: { cell_id: string; name: string; label: string | null; unit: string | null }[];
  /** How Excel draws the sheet (sheetir/formatting.py); null for a result parsed before SheetIR kept formatting. */
  format?: SheetFormat | null;
};

/** A cell's formatting: only what differs from Excel's defaults, colors as #rrggbb. */
export type CellStyle = {
  b?: 1; i?: 1; s?: 1; u?: "single" | "double"; font?: string; size?: number; color?: string; fill?: string;
  h?: string; v?: string; wrap?: 1; indent?: number; rot?: number;
  bl?: BorderSide; br?: BorderSide; bt?: BorderSide; bb?: BorderSide;
};
export type BorderSide = [style: string, color: string];
export type SheetLayout = {
  col_px: number; row_px: number; font: [name: string, size: number];
  cols?: Record<string, number>; rows?: Record<string, number>; hidden_cols?: number[]; hidden_rows?: number[];
  freeze?: [rows: number, cols: number]; grid?: boolean;
};
export type SheetFormat = {
  layout: SheetLayout | Record<string, never>;
  styles: Record<string, CellStyle>;
  cells: [row: number, col: number, style: number][];
  merges: string[]; // A1 ranges
};

export type CellDetail = {
  cell: SheetCell & { r1c1?: string | null };
  group: { group_id: number; axis: string; anchor: string; last: string; n_cells: number; r1c1: string } | null;
  issues: { kind: string; severity: Severity; detail: string }[];
  precedents: { cell_id: string; depth: number; role: Role | null; semantic: string | null; formula: string | null; value: unknown }[];
  dependents: { cell_id: string; semantic: string | null }[];
};

/** What a cell is, in words (GET /api/workbooks/{id}/cell-names): a parameter's label, or its column's header and the
 * text naming its row, or the text left of it; with its semantic name, role and value. */
export type CellName = {
  param: string | null; header: string | null; table: string | null; row_label: string | null;
  semantic: string | null; role: string | null; value: unknown;
};

export type SqlResult = { columns: string[]; rows: unknown[][]; truncated: boolean };

export type ExportFile = { name: string; label: string; format: string; size: number; source: boolean };

/** One step of the query agent: the tool it chose, why, and what came back (rows cut for display). */
export type AgentStep = {
  n: number;
  thought: string;
  tool: "search_catalog" | "describe_table" | "run_sql" | "make_chart" | "final_answer" | string;
  args: Record<string, unknown>;
  result: Record<string, unknown>;
  seconds: number;
};

/** A chart the agent made from a query result (sheetir.agent.tools.make_chart). */
export type AgentChart = {
  chart_id: string;
  type: "bar" | "line" | "pie" | "scatter";
  x: string;
  y: string[];
  title: string;
  data: Record<string, unknown>[];
  truncated?: boolean;
  /** A chart of a dataset's result: drawn for measurements (axis fitted to the values, no dots on long lines). */
  dataset?: boolean;
  /** The lowest and highest point of a one-series chart over a dataset, read by SheetIR (not the model). */
  extremes?: { low: { x: unknown; y: number }; high: { x: unknown; y: number } } | null;
};

export type AgentResult = { result_id: string; sql: string; columns: string[]; rows: unknown[][]; row_count: number; truncated: boolean };

/** A sheet and range an answer was read from. */
/** In a project's answers, `workbook_id` names the file the range is in. */
export type Provenance = {
  sheet: string; range: string; table_title?: string; card_id?: string; workbook?: string; workbook_id?: string;
  /** A dataset's source: the rows the query read, which the data browser can open. */
  dataset?: DatasetSource;
};

/** How a result was computed, read from its SQL by SheetIR (sheetir/agent/method.py), not written by the model. */
export type AnswerMethod = {
  columns: { name: string; label?: string | null; unit?: string | null; definition?: string | null }[];
  filters: string[];
  group_by: string[];
  measures: string[];
};

/** A named group of workbooks; its chat agent sees the tables of all of them. "default" always exists and holds every
 * workbook no other project holds. */
export type Project = { id: string; name: string; created: string | null; workbooks: string[] };
export const DEFAULT_PROJECT = "default";

/** `source` says who answered: the query agent over the catalog, the language model grounded in the IR, or the
 * built-in rules. */
export type ChatReply = {
  reply: string;
  cells: string[];
  source?: "llm" | "rules" | "agent";
  model?: string;
  sql?: string | null;
  grounded?: boolean;
  ungrounded?: string[];
  /** Set when the model failed and the rules answered instead: why. */
  fallback?: string;
  steps?: AgentStep[];
  results?: AgentResult[];
  chart?: AgentChart | null;
  provenance?: Provenance[];
  method?: AnswerMethod[];
  stopped?: string | null;
  seconds?: number;
  /** In a project chat: the workbook the answer is about, when it is about one (cell ids, structure, issues). */
  workbook?: string;
  /** The project's documents the model was given with the question (`whole`: all of it, else relevant passages). */
  knowledge?: { id: string; name: string; whole: boolean; pages?: number[] }[];
  /** Terms the user defined in the question ("GM means gross margin"), offered to keep for the project. */
  memory?: { term: string; meaning: string }[];
  /** The history records the answer made (what-if analyses S12, proposed corrections C13). */
  records?: string[];
  /** A follow-up as SheetTwin read it, with what it refers to in the conversation written in. */
  asked_as?: string;
  /** In a conversation: its id, and the question and answer as they were kept in it. */
  thread?: string;
  turn?: { user: ChatMessage; assistant: ChatMessage };
};

/** One message of a conversation, as the chat shows it and the server keeps it (sheetir/web/chats.py). */
export type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
  error?: boolean;
  cells?: string[];
  /** In a project chat: the workbook the reply's cell ids are in. */
  workbook?: string;
  /** The file versions a reply rests on, as they were when it was given. */
  files?: { id: string; name: string; version: number | null }[];
  /** Where an assistant reply came from and how it was checked (absent in chats saved before this existed). */
  meta?: Omit<ChatReply, "reply" | "cells" | "turn" | "thread">;
  /** When it was written (server time); absent in messages kept by the browser before conversations moved. */
  at?: string | null;
};
/** A project's conversation: `count` messages, the last written at `updated`. */
export type ChatThread = {
  id: string; title: string; created: string; updated: string; count: number;
  /** Who named it: its first question (auto), the language model, or the user. */
  titled?: "auto" | "model" | "user";
};

/** A document added to a project for the model to read (its text is extracted at upload). */
export type KnowledgeDoc = { id: string; name: string; size: number; uploaded: string; chars: number; truncated: boolean };
export type ProjectKnowledge = {
  instructions: string;
  docs: KnowledgeDoc[];
  limits: { instructions: number; doc_bytes: number; suffixes: string[] };
};

export type CatalogBrief = {
  built: boolean;
  error?: string | null;
  model?: string | null;
  stats?: { tables: number; rule_tables: number; llm_tables: number; low_confidence: number; families: number;
    family_tabs: number; relations: number; cards: number; rows: number; formulas_computed?: number };
  cards?: { card_id: string; sql_name: string; title: string; row_count: number; time_coverage: string | null;
    low_confidence: boolean; sheets: string[]; warnings: number }[];
};

export type LlmStatus = { enabled: boolean; model: string | null; endpoint: string | null; reason: string | null; local: boolean };

export type NodeKind = "param" | "input" | "formula" | "output";

export type GraphNode = {
  id: string;
  kind: NodeKind;
  label: string;
  anchor: string; // a representative cell, used to trace or ask about the node
  range: string;
  sheet: string;
  cells: number;
  formula?: string | null; // R1C1 for groups, A1 for single cells
  example?: string | null; // A1 formula of a group's anchor cell
  value?: unknown;
  depth?: number; // focus mode: >0 precedent, <0 dependent
  focus?: boolean;
  issues: { count: number; severity: "high" | "medium" | "low"; kinds: string[] } | null;
};

export type GraphCell = { id: string; sheet: string; label: string; formula: string | null };
export type GraphSource = GraphCell & { issues: number; exists_in_workbook: 0 | 1 };
export type GraphSourceGroup = {
  sheet: string; field_id: number | null; table_name: string | null;
  field: string | null; cells: number; issues: number;
};
export type GraphPage<T> = { items: T[]; more: boolean };
export type GraphUpstream<T> = GraphPage<T> & { target: GraphCell };

export type GraphData = {
  mode: "overview" | "focus";
  focus?: string;
  total_nodes?: number;
  total_edges?: number;
  nodes: GraphNode[];
  edges: { source: string; target: string; weight: number }[];
  truncated?: boolean;
};

export type ChartField = {
  col: number;
  name: string;
  header: string;
  unit: string | null;
  kind: "data" | "derived";
  numeric: boolean;
  missing: number; // rows with no value (formula cells never recalculated by Excel)
  distinct: number;
  percent: boolean;
};

export type ChartData = {
  roles: { role: string; n: number }[];
  severity: { severity: "high" | "medium" | "low"; n: number }[];
  kinds: { kind: string; severity: "high" | "medium" | "low"; n: number }[];
  sheets: { sheet: string; cells: number; formulas: number }[];
  tables: {
    table_id: number;
    name: string;
    sheet: string;
    kind: string;
    fields: ChartField[];
    total_rows: number;
    rows: { key: string; values: Record<string, unknown> }[];
  }[];
};

// ---- Python twin, what-if and history (sheetir/twin.py, sheetir/whatif.py, sheetir/web/history_api.py) ----------

/** How far a computed cell can be trusted (sheetir/whatif.py). */
export type TrustStatus = "verified" | "v1_passed" | "v2_passed" | "unchecked" | "failed" | "depends_on_failed"
  | "not_recomputed" | "input" | string;

export type TwinCheck = {
  status: "verified" | "partly_verified" | "failed" | "untranslated" | "unchecked" | "not_run";
  at?: string;
  seconds?: number;
  coverage?: { groups: number; groups_translated: number; cells: number; cells_translated: number;
    untranslated: { reason: string; cells: number }[] };
  groups?: Record<string, number>;
  cells?: Record<string, number>;
  v1?: { status: string; summary: string; cells?: number; with_baseline?: number;
    isolated?: { checked: number; passed: number }; end_to_end?: { checked: number; passed: number } };
  v2?: { status: string; summary: string; checked?: number; passed?: number; scenarios_run?: number;
    known_differences?: Record<string, number> } | null;
  group_results?: { group_id: number; status: string; reason: string | null; functions: string[]; v1_checked: number;
    v1_passed: number; v2_checked: number; v2_passed: number; anchor: string; last: string; n_cells: number; r1c1: string;
    semantic: string | null }[];
  mismatches?: { level: string; mode: string; scenario: number | null; cell_id: string; group_id: number | null;
    expected: string | null; got: string | null; inputs: string | null }[];
};

export type ModelCell = { cell: string; label: string | null; value: unknown; status: TrustStatus; number: boolean };
export type TrustSummary = { check: string | null; checked_at: string | null; cells: Record<string, number> };
export type ModelCells = { inputs: ModelCell[]; n_inputs: number; targets: ModelCell[]; n_targets: number; trust: TrustSummary };

export type CellChange = { cell: string; label: string | null; base: unknown; value: unknown; delta: number | null; status: TrustStatus };
export type ScenarioResult = {
  changes: { cell: string; label: string | null; old: unknown; new: unknown }[];
  outputs: CellChange[];
  changed: CellChange[];
  n_changed: number;
  truncated: boolean;
  warnings: string[];
  /** The warnings as codes, for the UI to word: untranslated_reads | untranslated | failed | not_checked. */
  notices?: { code: string; n: number }[];
  trust: TrustSummary;
  fingerprint: string;
};
export type SensitivityResult = {
  target: { cell: string; label: string | null; value: number; status: TrustStatus };
  step: number;
  inputs: { cell: string; label: string | null; value: number; low_input: number; high_input: number;
    target_low: unknown; target_high: unknown; swing: number | null; elasticity: number | null }[];
  skipped: { cell: string; reason: string }[];
  considered: number;
  truncated: boolean;
  trust: TrustSummary;
};
export type GoalSeekResult = {
  target: { cell: string; label: string | null; status: TrustStatus; before: unknown; goal: number; achieved: unknown };
  changing: { cell: string; label: string | null; before: number; value: number };
  found: boolean;
  evaluations: number;
  note: string | null;
  trust: TrustSummary;
};

export type RecordKind = "scenario" | "sensitivity" | "goal_seek" | "correction" | "revert" | "edit";
export type RecordStatus = "recorded" | "pending" | "approved" | "rejected" | "withdrawn";
export type HistoryEvent = { action: string; by: string; at: string; note: string | null; data: Record<string, unknown> | null };
/** One analysis (S12) or change (C13: a correction, a revert, or an edit made directly in the Issues page) in a
 * project's history. A correction's `changes` are cell contents as typed
 * in Excel; an analysis's are the values it set. */
export type HistoryRecord = {
  id: number; ref: string; kind: RecordKind; status: RecordStatus;
  workbook: string; workbook_name: string | null; sha256: string | null; workbook_stored?: boolean;
  parent: number | null; author: string; source: "user" | "agent" | "api"; created: string; note: string | null;
  changes: Record<string, unknown>; params: Record<string, unknown> | null; fingerprint: string | null;
  sheetir_version: string | null; twin_status: string | null; events: HistoryEvent[]; applied_as: string | null;
  summary?: string;
  result?: Record<string, unknown> | null; // only from historyRecord()
};
/** What `save: false` returns: the result, not recorded. */
export type Preview<R> = { saved: false; kind: RecordKind; changes: Record<string, unknown>; params: Record<string, unknown>; result: R };
export type Saved<R> = HistoryRecord & { saved: true; result: R };
export type CompareResult = {
  a: Pick<HistoryRecord, "ref" | "kind" | "workbook" | "note" | "author" | "created">;
  b: Pick<HistoryRecord, "ref" | "kind" | "workbook" | "note" | "author" | "created">;
  same_workbook: boolean;
  inputs: { cell: string; label?: string | null; a: unknown; b: unknown; delta?: number | null }[];
  cells: { cell: string; label: string | null; a: unknown; b: unknown; delta?: number | null; status?: TrustStatus }[];
  n_cells: number; truncated: boolean; note?: string;
  n_inputs?: number; sheets_added?: string[]; sheets_removed?: string[]; // version diffs only
};
/** One version of a file: the history records that made it, and what changed from the version before. */
export type VersionInfo = {
  id: string; name: string; version: number; versions: number;
  first_uploaded: string | null; last_uploaded: string | null; uploads: number;
  previous: { id: string; version: number } | null;
  made_by: (Pick<HistoryRecord, "ref" | "kind" | "author" | "source" | "created" | "params" | "events"> & { n_changes: number })[];
  diff: CompareResult | null;
  no_diff: "first" | "gone" | "failed" | null;
};

/** Where the name typed in the Twin view is kept (who acts, when users are not separated). */
export const ACTOR_KEY = "sheettwin.by";
function actor(): string | undefined {
  try { return localStorage.getItem(ACTOR_KEY)?.trim() || undefined; } catch { return undefined; }
}

/** An API error; `kind` is set when the backend names the problem (e.g. "unsupported_type"). */
export class ApiError extends Error {
  constructor(message: string, readonly kind?: string, readonly info?: Record<string, unknown>) {
    super(message);
  }
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(BASE + path, init);
  if (!res.ok) {
    let detail: unknown = `${res.status} ${res.statusText}`;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {}
    if (detail && typeof detail === "object") {
      const d = detail as Record<string, unknown>;
      throw new ApiError(String(d.message ?? d.kind ?? res.statusText), d.kind as string | undefined, d);
    }
    throw new ApiError(String(detail));
  }
  return res.json();
}

const json = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const api = {
  workbooks: () => call<Workbook[]>("/api/workbooks"),
  summary: (id: string) => call<Summary>(`/api/workbooks/${id}/summary`),
  upload: (file: File, project?: string) => {
    const form = new FormData();
    form.append("file", file, file.name); // a folder selection can otherwise send the relative path
    form.append("last_modified", String(file.lastModified)); // recorded as the file's provenance
    if (project) form.append("project", project);
    return call<IngestResult>("/api/workbooks", { method: "POST", body: form });
  },
  sample: (project?: string) =>
    call<IngestResult>(`/api/workbooks/sample${project ? `?project=${encodeURIComponent(project)}` : ""}`, { method: "POST" }),
  projects: () => call<Project[]>("/api/projects"),
  createProject: (name: string) => call<Project>("/api/projects", json({ name })),
  renameProject: (id: string, name: string) =>
    call<Project>(`/api/projects/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name }) }),
  deleteProject: (id: string) => call<{ deleted: string }>(`/api/projects/${id}`, { method: "DELETE" }),
  /** Add a workbook (with its other versions) to a project, taking it out of `moveFrom`. */
  moveToProject: (id: string, workbook: string, moveFrom?: string) =>
    call<{ project: string; workbooks: string[] }>(`/api/projects/${id}/workbooks`, json({ workbook, move_from: moveFrom ?? null })),
  knowledge: (id: string) => call<ProjectKnowledge>(`/api/projects/${id}/knowledge`),
  setInstructions: (id: string, instructions: string) =>
    call<{ instructions: string }>(`/api/projects/${id}/instructions`,
      { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ instructions }) }),
  /** Keep a term the user defined in chat: added to the project's instructions ("Terms learned from chat"). */
  remember: (id: string, term: string, meaning: string) =>
    call<{ instructions: string }>(`/api/projects/${id}/memory`, json({ term, meaning })),
  addDoc: (id: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return call<KnowledgeDoc>(`/api/projects/${id}/docs`, { method: "POST", body: form });
  },
  removeDoc: (id: string, doc: string) => call<{ deleted: string }>(`/api/projects/${id}/docs/${doc}`, { method: "DELETE" }),
  docText: (id: string, doc: string) => call<{ text: string }>(`/api/projects/${id}/docs/${doc}/text`),
  /** The document as it was added; a PDF opens at `page` in the browser's viewer. */
  docFileUrl: (id: string, doc: string, page?: number | null) =>
    `${BASE}/api/projects/${id}/docs/${doc}/file${page ? `#page=${page}` : ""}`,
  datasetSummary: (id: string) => call<DatasetSummary>(`/api/workbooks/${id}/summary`),
  /** The data browser: a dataset's files, a page of its rows, and the rows that meet the filters as CSV. */
  datasetFileList: (id: string) => call<DatasetFiles>(`/api/workbooks/${id}/files`),
  datasetQuality: (id: string) => call<DatasetQuality>(`/api/workbooks/${id}/quality`),
  datasetTrend: (id: string, column: string, excludeZeros: boolean) =>
    call<DatasetTrend>(`/api/workbooks/${id}/trend?column=${encodeURIComponent(column)}&exclude_zeros=${excludeZeros}`),
  datasetCompare: (id: string, by: string, column: string, excludeZeros: boolean) =>
    call<DatasetCompare>(`/api/workbooks/${id}/compare?by=${encodeURIComponent(by)}&column=${encodeURIComponent(column)}&exclude_zeros=${excludeZeros}`),
  datasetCoverage: (id: string) => call<DatasetCoverage>(`/api/workbooks/${id}/coverage`),
  datasetRows: (id: string, scope: DatasetScope, cols: string[], offset: number, limit = 100) => {
    const q = scopeParams(scope, cols);
    q.set("offset", String(offset));
    q.set("limit", String(limit));
    return call<DatasetRows>(`/api/workbooks/${id}/rows?${q}`);
  },
  datasetRowsCsvUrl: (id: string, scope: DatasetScope) => `${BASE}/api/workbooks/${id}/rows.csv?${scopeParams(scope)}`,
  /** A dataset is uploaded in steps: start, files in batches (with their paths in the chosen folder), finish. */
  startDataset: () => call<{ upload: string }>("/api/datasets", { method: "POST" }),
  datasetFiles: (upload: string, files: File[]) => {
    const form = new FormData();
    for (const f of files) {
      form.append("files", f, f.name);
      form.append("paths", f.webkitRelativePath || f.name); // part01/L0001.csv: the folder gives the part
    }
    return call<{ upload: string; files: number }>(`/api/datasets/${upload}/files`, { method: "POST", body: form });
  },
  finishDataset: (upload: string, name: string, project?: string) =>
    call<IngestResult>(`/api/datasets/${upload}/finish`, json({ name, project: project ?? null })),
  cancelDataset: (upload: string) => call<{ cancelled: string }>(`/api/datasets/${upload}`, { method: "DELETE" }),
  /** Read the dataset's column names, units and definitions from the project's documents, for the user to check. */
  suggestDictionary: (id: string, project: string, doc?: string) =>
    call<DictionarySuggestion>(`/api/workbooks/${id}/dictionary/suggest`, json({ project, doc: doc ?? null })),
  applyDictionary: (id: string, entries: DictionaryEntry[], source: string | null) =>
    call<DatasetSummary>(`/api/workbooks/${id}/dictionary`,
      { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ entries, source }) }),
  clearDictionary: (id: string) => call<DatasetSummary>(`/api/workbooks/${id}/dictionary`, { method: "DELETE" }),
  /** Ask about a whole project: data questions go to an agent over all its files; cell ids and questions about
   * structure or issues are answered about `workbook`, the one on screen. */
  /** With `thread`, the question is read against that conversation and kept in it (the reply's `turn`); a better
   * name for the conversation may follow the answer (`onTitle`). */
  projectChatStream: (id: string, message: string, lang: string, workbook: string | null, thread: string | null,
    onStep: (s: AgentStep) => void, onTitle?: (thread: string, title: string) => void) =>
    readStream(`/api/projects/${id}/chat/stream`, { message, lang, workbook, thread }, onStep,
      (event, data) => { if (event === "title" && onTitle) onTitle(String(data.thread), String(data.title)); }),
  chats: (pid: string) => call<{ threads: ChatThread[] }>(`/api/projects/${pid}/chats`),
  /** A new conversation; `messages`: one this browser kept before conversations moved to the server. */
  createChat: (pid: string, body: { title?: string; messages?: ChatMessage[] } = {}) =>
    call<ChatThread>(`/api/projects/${pid}/chats`, json(body)),
  getChat: (pid: string, tid: string) => call<ChatThread & { messages: ChatMessage[] }>(`/api/projects/${pid}/chats/${tid}`),
  renameChat: (pid: string, tid: string, title: string) =>
    call<ChatThread>(`/api/projects/${pid}/chats/${tid}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title }) }),
  deleteChat: (pid: string, tid: string) => call<{ deleted: string }>(`/api/projects/${pid}/chats/${tid}`, { method: "DELETE" }),
  remove: (id: string) => call<{ deleted: string }>(`/api/workbooks/${id}`, { method: "DELETE" }),
  diff: (id: string, against: string) => call<DiffResult>(`/api/workbooks/${id}/diff?against=${encodeURIComponent(against)}`),
  chat: (id: string, message: string, lang: string) => call<ChatReply>(`/api/workbooks/${id}/chat`, json({ message, lang })),
  /** The same answer as `chat`, with each agent step passed to `onStep` as it finishes (server-sent events). */
  chatStream: (id: string, message: string, lang: string, onStep: (s: AgentStep) => void) =>
    readStream(`/api/workbooks/${id}/chat/stream`, { message, lang }, onStep),
  llm: () => call<LlmStatus>("/api/llm"),
  catalog: (id: string) => call<CatalogBrief>(`/api/workbooks/${id}/catalog`),
  graphOutputs: (id: string, params: URLSearchParams, signal: AbortSignal) =>
    call<GraphPage<GraphCell>>(`/api/workbooks/${id}/graph/outputs?${params}`, { signal }),
  graphGroups: (id: string, params: URLSearchParams, signal: AbortSignal) =>
    call<GraphUpstream<GraphSourceGroup>>(`/api/workbooks/${id}/graph/upstream?${params}`, { signal }),
  graphSources: (id: string, params: URLSearchParams, signal: AbortSignal) =>
    call<GraphUpstream<GraphSource>>(`/api/workbooks/${id}/graph/upstream?${params}`, { signal }),
  graph: (id: string, cell?: string, sheet?: string, signal?: AbortSignal) => {
    const params = new URLSearchParams(cell ? { cell } : sheet ? { sheet } : {});
    return call<GraphData>(`/api/workbooks/${id}/graph?${params}`, { signal });
  },
  charts: (id: string) => call<ChartData>(`/api/workbooks/${id}/charts`),
  exports: (id: string, lang?: string) => call<ExportFile[]>(`/api/workbooks/${id}/exports${lang ? `?lang=${lang}` : ""}`),
  sheet: (id: string, name: string) => call<SheetData>(`/api/workbooks/${id}/sheet?name=${encodeURIComponent(name)}`),
  cellNames: (id: string, cells: string[]) =>
    call<Record<string, CellName>>(`/api/workbooks/${id}/cell-names?ids=${encodeURIComponent(cells.join(","))}`),
  cell: (id: string, cell: string) => call<CellDetail>(`/api/workbooks/${id}/cell?id=${encodeURIComponent(cell)}`),
  sql: (id: string, query: string) => call<SqlResult>(`/api/workbooks/${id}/sql`, json({ query })),
  fixes: (id: string) => call<FixSuggestions>(`/api/workbooks/${id}/fixes`),
  applyFixes: (id: string, cells: string[]) =>
    call<IngestResult & { applied: string[] }>(`/api/workbooks/${id}/fixes/apply`, json({ cells, by: actor() })),
  preview: (id: string, edits: Record<string, string>) => call<PreviewResult>(`/api/workbooks/${id}/preview`, json({ edits })),
  resolve: (id: string, cell: string) =>
    call<ResolveData>(`/api/workbooks/${id}/resolve?cell=${encodeURIComponent(cell)}`),
  issuePage: (id: string, offset: number, limit: number, severity: Severity | null, signal: AbortSignal) => {
    const params = new URLSearchParams({ offset: String(offset), limit: String(limit) });
    if (severity) params.set("severity", severity);
    return call<IssuePage>(`/api/workbooks/${id}/issue-page?${params}`, { signal });
  },
  editCells: (id: string, edits: Record<string, string>) =>
    call<IngestResult & { edited: string[] }>(`/api/workbooks/${id}/edits`, json({ edits, by: actor() })),
  ignoreIssue: (id: string, key: IssueKey, note?: string) =>
    call<{ status: ParseStatus }>(`/api/workbooks/${id}/ignored`, json({ ...key, note })),
  unignoreIssue: (id: string, key: IssueKey) => call<{ status: ParseStatus }>(`/api/workbooks/${id}/ignored/remove`, json(key)),
  sqlCheck: (id: string, query: string) => call<{ error: string | null }>(`/api/workbooks/${id}/sql/check`, json({ query })),
  setUserTables: (id: string, sheet: string, tables: TableSpec[]) =>
    call<{ status: ParseStatus }>(`/api/workbooks/${id}/user-tables/${encodeURIComponent(sheet)}`,
      { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ tables }) }),
  resetUserTables: (id: string, sheet: string) =>
    call<{ status: ParseStatus }>(`/api/workbooks/${id}/user-tables/${encodeURIComponent(sheet)}`, { method: "DELETE" }),
  rebuild: (id: string) => call<{ id: string; failed: boolean; status: ParseStatus; error?: ParseError }>(`/api/workbooks/${id}/rebuild`, { method: "POST" }),
  me: () => call<{ user: string | null; separated: boolean }>("/api/me"),
  twin: (id: string) => call<TwinCheck>(`/api/workbooks/${id}/twin`),
  runTwin: (id: string, scenarios = 10) => call<TwinCheck>(`/api/workbooks/${id}/twin`, json({ scenarios })),
  modelCells: (pid: string, workbook: string, q?: string) =>
    call<ModelCells>(`/api/projects/${pid}/model-cells?workbook=${workbook}${q ? `&q=${encodeURIComponent(q)}` : ""}`),
  /** `parent`: a recorded analysis to continue (its changes come first); `save: false` computes without recording. */
  scenario: <S extends boolean>(pid: string, body: { workbook: string; changes: Record<string, unknown>; parent?: string | null;
    reset?: string[]; note?: string; save: S; by?: string }) =>
    call<S extends true ? Saved<ScenarioResult> : Preview<ScenarioResult>>(`/api/projects/${pid}/scenarios`, json(body)),
  sensitivity: (pid: string, body: { workbook: string; target: string; inputs?: string[]; step: number; parent?: string | null; note?: string; by?: string }) =>
    call<Saved<SensitivityResult>>(`/api/projects/${pid}/sensitivity`, json({ ...body, save: true })),
  goalSeek: (pid: string, body: { workbook: string; target: string; goal: number; changing: string; parent?: string | null; note?: string; by?: string }) =>
    call<Saved<GoalSeekResult>>(`/api/projects/${pid}/goal-seek`, json({ ...body, save: true })),
  history: (pid: string, filter: { workbook?: string; kind?: string; status?: string } = {}) => {
    const q = new URLSearchParams(Object.entries(filter).filter(([, v]) => v) as [string, string][]).toString();
    return call<{ records: HistoryRecord[] }>(`/api/projects/${pid}/history${q ? `?${q}` : ""}`);
  },
  historyRecord: (pid: string, ref: string) => call<HistoryRecord>(`/api/projects/${pid}/history/${ref}`),
  compare: (pid: string, a: string, b: string) => call<CompareResult>(`/api/projects/${pid}/history/compare?a=${a}&b=${b}`),
  replay: (pid: string, ref: string, by?: string) =>
    call<{ ref: string; same: boolean; recorded: string | null; now: string }>(`/api/projects/${pid}/history/${ref}/replay`, json({ by })),
  reapply: (pid: string, ref: string, to: string, force: boolean, by?: string) =>
    call<{ reapplied: boolean; checks: { cell: string; ok: boolean; problem?: string }[]; record?: HistoryRecord }>(
      `/api/projects/${pid}/history/${ref}/reapply`, json({ to, force, by })),
  /** An approved correction: the cells it changed and the results that differ between the two versions. */
  correctionDiff: (pid: string, ref: string) => call<CompareResult>(`/api/projects/${pid}/history/${ref}/diff`),
  versionDiff: (pid: string, wid: string, against: string) =>
    call<CompareResult>(`/api/projects/${pid}/versions/${wid}/diff?against=${encodeURIComponent(against)}`),
  versionInfo: (pid: string, wid: string) => call<VersionInfo>(`/api/projects/${pid}/versions/${wid}`),
  recordExportUrl: (pid: string, ref: string) => `${BASE}/api/projects/${pid}/history/${ref}/export`,
  propose: (pid: string, body: { workbook: string; edits?: Record<string, string>; from_scenario?: string; reason: string; by?: string }) =>
    call<HistoryRecord>(`/api/projects/${pid}/corrections`, json(body)),
  proposeRevert: (pid: string, body: { workbook: string; to: string; reason: string; by?: string }) =>
    call<HistoryRecord>(`/api/projects/${pid}/corrections/revert`, json(body)),
  review: (pid: string, ref: string, action: "approve" | "reject" | "withdraw", note?: string, by?: string) =>
    call<HistoryRecord>(`/api/projects/${pid}/history/${ref}/${action}`, json({ note, by })),
  /** `lang` picks the language of a report; `inline` opens it in the browser instead of downloading it. */
  exportUrl: (id: string, name: string, opts: { lang?: string; inline?: boolean } = {}) => {
    const q = new URLSearchParams();
    if (opts.lang) q.set("lang", opts.lang);
    if (opts.inline) q.set("inline", "true");
    const query = q.toString();
    return `${BASE}/api/workbooks/${id}/exports/${encodeURIComponent(name)}${query ? `?${query}` : ""}`;
  },
};

/** POST `body` to a chat stream: each agent step goes to `onStep` as it finishes (server-sent events), then the
 * answer is returned. */
/** The answer of a chat stream, with each agent step passed to `onStep` as it comes. Events the server sends after
 * the answer (such as "title": the conversation's new name) go to `onLater`, read on in the background. */
async function readStream(path: string, body: unknown, onStep: (s: AgentStep) => void,
  onLater?: (event: string, data: Record<string, unknown>) => void): Promise<ChatReply> {
  const res = await fetch(`${BASE}${path}`, json(body));
  if (!res.ok || !res.body) throw new ApiError(`${res.status} ${res.statusText}`);
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let answer: ChatReply | null = null;
  return new Promise<ChatReply>((resolve, reject) => {
    (async () => {
      for (;;) {
        const { value, done } = await reader.read();
        buffer += decoder.decode(value ?? new Uint8Array(), { stream: !done });
        let cut: number;
        while ((cut = buffer.indexOf("\n\n")) >= 0) {
          const block = buffer.slice(0, cut);
          buffer = buffer.slice(cut + 2);
          const event = /^event: (.*)$/m.exec(block)?.[1];
          const data = /^data: (.*)$/m.exec(block)?.[1];
          if (!event || data === undefined) continue;
          const parsed = JSON.parse(data);
          if (answer) onLater?.(event, parsed);
          else if (event === "step") onStep(parsed as AgentStep);
          else if (event === "final") { answer = parsed as ChatReply; resolve(answer); }
          else if (event === "error") throw new ApiError(String(parsed.error));
        }
        if (done) {
          if (!answer) throw new ApiError("the answer stream ended early");
          return;
        }
      }
    })().catch((e) => { if (!answer) reject(e); });
  });
}

export function formatSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** Spreadsheet column letters: 1 -> A, 27 -> AA. */
export function colName(n: number) {
  let s = "";
  while (n > 0) {
    const r = (n - 1) % 26;
    s = String.fromCharCode(65 + r) + s;
    n = Math.floor((n - 1) / 26);
  }
  return s;
}

/** Sheet name of a cell id such as Quote!J13 or 'My Sheet'!A1. */
export function sheetOf(cellId: string) {
  const s = cellId.slice(0, cellId.lastIndexOf("!"));
  return s.startsWith("'") ? s.slice(1, -1).replace(/''/g, "'") : s;
}
