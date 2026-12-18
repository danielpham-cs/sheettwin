"use client";

import {
  AlertTriangle, ArrowUp, BookOpen, Bot, ChartLine, ChartPie, Check, ChevronRight, CircleCheck, Cloud, Copy, CornerDownRight, Crosshair, Database, FileSpreadsheet, FlaskConical, FolderOutput, GitBranch, Grid3x3,
  Lightbulb, ListTree, Lock, Map as MapIcon, MessageSquareText, Network, RotateCcw, ScanSearch, Search, Settings2, Sparkles, SquarePen, Table2, Target, User,
} from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { useEffect, useMemo, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  Bar, BarChart, CartesianGrid, Cell, Legend, Line, LineChart, Pie, PieChart, ResponsiveContainer, Scatter, ScatterChart,
  Tooltip, XAxis, YAxis,
} from "recharts";
import { api, type AgentChart, type AgentStep, type AnswerMethod, type DatasetSource, type ChatMessage, type LlmStatus, type Project, type Provenance, type Summary, type Workbook } from "@/lib/api";
import { cellTitle, humanizeProse, niceLabel, wordsFor } from "@/lib/labels";
import type { ChatControls } from "@/components/ChatList";
import { ProjectBadge, projectName } from "@/components/ProjectMenu";
import { StatusBadge } from "@/components/ParseStatus";
import { filterText, scopeText } from "@/lib/datasetScope";
import { useI18n } from "@/lib/i18n";
import { useChartPalette } from "@/lib/theme";

const TOOL_ICONS: Record<string, typeof Search> = {
  search_catalog: Search, describe_table: Table2, run_sql: Database, make_chart: ChartLine, final_answer: CircleCheck,
  // the workbook environment: looking at the workbook itself, and trying a change in the sandbox
  workbook_map: MapIcon, find_cells: ScanSearch, read_range: Grid3x3, trace_cell: Network, list_issues: AlertTriangle,
  sandbox_edit: FlaskConical,
  // the twin
  model_cells: ListTree, what_if: GitBranch, sensitivity: ChartLine, goal_seek: Target, propose_correction: SquarePen,
  find_values: Search, propose_value_change: SquarePen,
};

/** What a step was about, in a few words: the query, the range read, the cell traced, the edits tried. */
function stepDetail(step: AgentStep): string | null {
  const a = step.args ?? {};
  const text = (v: unknown) => (typeof v === "string" || typeof v === "number" ? String(v) : "");
  const pairs = (v: unknown) => v && typeof v === "object"
    ? Object.entries(v as Record<string, unknown>).slice(0, 3).map(([k, x]) => `${k} = ${text(x)}`).join(", ") : "";
  switch (step.tool) {
    case "search_catalog": case "find_cells": case "model_cells": case "find_values": return text(a.query) || null;
    case "describe_table": return text(a.card_id) || null;
    case "read_range": return text(a.range) || null;
    case "trace_cell": return [text(a.cell), text(a.direction)].filter(Boolean).join(" · ") || null;
    case "list_issues": return [text(a.severity), text(a.kind), text(a.sheet), text(a.cell)].filter(Boolean).join(" · ") || null;
    case "sandbox_edit": case "propose_correction": return pairs(a.edits) || null;
    case "what_if": return pairs(a.changes) || null;
    case "sensitivity": return text(a.target) || null;
    case "goal_seek": return a.target ? `${text(a.target)} = ${text(a.goal)} · ${text(a.changing)}` : null;
    default: return null;
  }
}

/** "Sheet!A1" for the first cell of a source range, quoted when the sheet name needs it. */
function firstCell(p: Provenance) {
  const sheet = /^[A-Za-z_][\w.]*$/.test(p.sheet) ? p.sheet : `'${p.sheet.replace(/'/g, "''")}'`;
  return `${sheet}!${p.range.split(":")[0]}`;
}

export type Message = ChatMessage;

const CELL_RE = /^(?:'[^']+'|[A-Za-z_][\w.]*)![A-Z]{1,3}\d+$/;
/** Cell ids an answer names in `code`. */
const CELL_IN_TEXT = /`((?:'[^']+'|[A-Za-z_][\w.]*)![A-Z]{1,3}\d+)`/g;
const cellsIn = (text: string) => [...text.matchAll(CELL_IN_TEXT)].map((m) => m[1]);

const SUGGESTION_ICONS = [ListTree, AlertTriangle, Settings2, Table2];

// Same icons and order as the left rail, so the description doubles as a map of it.
const FEATURES = [
  { key: "chat", icon: MessageSquareText, tint: "text-blue-300" },
  { key: "sheets", icon: Grid3x3, tint: "text-amber-200" },
  { key: "query", icon: Database, tint: "text-sky-300" },
  { key: "graph", icon: Network, tint: "text-cyan-300" },
  { key: "charts", icon: ChartPie, tint: "text-rose-300" },
  { key: "exports", icon: FolderOutput, tint: "text-emerald-300" },
] as const;

export type Destination = (typeof FEATURES)[number]["key"];

/** An answer's text. A cell id in `code` is a button that traces the cell, with the cell's name beside it; a name
 * written as a program would (`southeast_sabine`, `sonat_2`, a data field such as likely_mistakes_total) is said in
 * words, the original kept in its tooltip. */
function Markdown({ text, onCell, nameOf }: { text: string; onCell: (id: string) => void; nameOf?: (cell: string) => string | null }) {
  const { t } = useI18n();
  const terms = t.chat.terms;
  return (
    <div className="md">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          table: ({ children }) => <div className="table-wrap"><table>{children}</table></div>,
          code: ({ children }) => {
            const s = String(children);
            if (CELL_RE.test(s)) {
              const name = nameOf?.(s);
              return (
                <>
                  <code
                    role="button"
                    title={name ? `${name} · ${t.chat.traceCell}` : t.chat.traceCell}
                    onClick={() => onCell(s)}
                    className="cursor-pointer transition hover:!bg-blue-500/30 hover:!text-white"
                  >
                    {s}
                  </code>
                  {name && <span className="ml-1 text-[0.9em] text-zinc-500">{name}</span>}
                </>
              );
            }
            const words = !/\s|^=/.test(s) && (terms[s] || niceLabel(s) !== s) ? wordsFor(s, terms) : null;
            return words ? <span title={s} className="font-medium">{words}</span> : <code>{children}</code>;
          },
        }}
      >
        {humanizeProse(text, terms)}
      </ReactMarkdown>
    </div>
  );
}

/** Who answered and what was checked: the model and its number check (with the query it ran), or a fallback notice. */
/** Whether the project's instructions already name `term` (whole word, case ignored), as sheetir.web.memory.known. */
function knownTerm(instructions: string, term: string) {
  if (/[㐀-鿿]/.test(term)) return instructions.includes(term);
  const esc = term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(`(?<![\\p{L}\\p{N}_])${esc}(?![\\p{L}\\p{N}_])`, "iu").test(instructions);
}

/** Terms the user defined in a question, offered to keep for the project; a kept one says so. */
function MemoryOffers({ items, instructions, onSave }: {
  items: { term: string; meaning: string }[]; instructions: string; onSave: (term: string, meaning: string) => Promise<void>;
}) {
  const { t } = useI18n();
  const [busy, setBusy] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  return (
    <div className="mt-2 flex flex-col gap-1.5">
      {items.map(({ term, meaning }) => knownTerm(instructions, term) ? (
        <p key={term} className="flex items-center gap-1.5 text-xs text-emerald-300/90">
          <Lightbulb className="size-3.5" />{t.knowledge.remembered(term)}
        </p>
      ) : (
        <div key={term} className="flex flex-wrap items-center gap-2 rounded-md border border-amber-400/25 bg-amber-500/[0.07] px-2.5 py-1.5 text-xs text-amber-100">
          <Lightbulb className="size-3.5 shrink-0 text-amber-300" />
          <span>{t.knowledge.rememberAsk(term, meaning)}</span>
          <button disabled={busy === term}
            onClick={async () => {
              setBusy(term); setFailed(null);
              try { await onSave(term, meaning); } catch { setFailed(term); } finally { setBusy(null); }
            }}
            className="rounded border border-amber-300/40 px-2 py-0.5 font-medium text-amber-200 transition hover:bg-amber-400/15 disabled:opacity-50">
            {t.knowledge.rememberSave}
          </button>
          {failed === term && <span className="text-red-300">{t.knowledge.rememberFailed}</span>}
        </div>
      ))}
    </div>
  );
}

function ReplyMeta({ meta }: { meta: NonNullable<Message["meta"]> }) {
  const { t } = useI18n();
  if (meta.fallback) {
    return (
      <p title={meta.fallback} className="mb-3 flex items-center gap-1.5 text-xs text-amber-300/90">
        <AlertTriangle className="size-3.5 shrink-0" />{t.chat.fallback}
      </p>
    );
  }
  if (meta.source !== "llm") return null;
  return (
    <div className="mt-4 space-y-2 border-t border-white/5 pt-3 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <span className="flex items-center gap-1.5 rounded-lg bg-blue-500/10 px-2 py-0.5 text-blue-200">
          <Sparkles className="size-3.5" />{t.chat.ai(meta.model ?? "")}
        </span>
        {meta.grounded ? (
          <span className="flex items-center gap-1.5 rounded-lg bg-emerald-500/10 px-2 py-0.5 text-emerald-300">
            <CircleCheck className="size-3.5" />{t.chat.grounded}
          </span>
        ) : (
          <span className="flex items-center gap-1.5 rounded-lg bg-amber-500/10 px-2 py-0.5 text-amber-300">
            <AlertTriangle className="size-3.5" />{t.chat.ungrounded((meta.ungrounded ?? []).join(", "))}
          </span>
        )}
      </div>
      {meta.sql && (
        <details className="group">
          <summary className="cursor-pointer select-none text-zinc-500 transition hover:text-zinc-300">{t.chat.showSql}</summary>
          <pre className="mt-2 overflow-x-auto whitespace-pre-wrap rounded-lg bg-black/40 p-3 font-mono text-xs text-zinc-300">{meta.sql}</pre>
        </details>
      )}
    </div>
  );
}

/** One agent step on a line: its tool, the thought, and for a query its SQL and how many rows came back. */
function StepLine({ step }: { step: AgentStep }) {
  const { t } = useI18n();
  const Icon = TOOL_ICONS[step.tool] ?? Sparkles;
  const err = step.result?.error as string | undefined;
  const sql = step.tool === "run_sql" ? String(step.args.sql ?? "") : null;
  const detail = stepDetail(step);
  const rows = typeof step.result?.row_count === "number" ? (step.result.row_count as number) : null;
  // what a workbook tool came back with, counted in its own terms
  const r = step.result ?? {};
  const num = (v: unknown) => (typeof v === "number" ? v : null);
  const a = t.chat.agent;
  const count = err ? null
    : step.tool === "read_range" && num(r.cells) !== null ? a.cells(num(r.cells)!)
    : step.tool === "find_cells" && num(r.found) !== null ? a.found(num(r.found)!)
    : step.tool === "list_issues" && num(r.matching) !== null ? a.issues(num(r.matching)!)
    : step.tool === "sandbox_edit" && num(r.cells_that_change) !== null ? a.changed(num(r.cells_that_change)!)
    : null;
  return (
    <li className="flex gap-2.5">
      <span className={`mt-0.5 grid size-5 shrink-0 place-items-center rounded-md ${err ? "bg-amber-500/15 text-amber-300" : "bg-white/5 text-cyan-300"}`}>
        <Icon className="size-3" />
      </span>
      <div className="min-w-0 flex-1">
        <p className="text-zinc-300">
          <b className="font-medium text-zinc-100">{t.chat.agent.tools[step.tool] ?? step.tool}</b>
          {detail && <span className="text-zinc-500"> · {detail}</span>}
          {rows !== null && <span className="text-zinc-500"> · {t.chat.agent.rows(rows)}</span>}
          {count && <span className="text-zinc-500"> · {count}</span>}
          {step.tool === "sandbox_edit" && !err && <span className="ml-1.5 rounded bg-violet-500/15 px-1.5 py-px text-violet-200">{a.sandbox}</span>}
          <span className="text-zinc-600"> · {step.seconds}s</span>
        </p>
        {step.thought && <p className="text-zinc-500">{step.thought}</p>}
        {sql && <pre className="mt-1 overflow-x-auto whitespace-pre-wrap rounded-md bg-black/40 p-2 font-mono text-xs text-zinc-300">{sql}</pre>}
        {err && <p className="mt-1 text-amber-300/90">{t.chat.agent.error}: {err}</p>}
      </div>
    </li>
  );
}

function ChartBlock({ chart }: { chart: AgentChart }) {
  const { t } = useI18n();
  const { CAT, INK } = useChartPalette();
  const num = (v: number) => v.toLocaleString(t.locale, { maximumFractionDigits: 4 });
  const data = chart.data.map((d) => ({ ...d, [chart.x]: d[chart.x] === null ? "—" : String(d[chart.x]) }));
  const axis = { stroke: INK.muted, tick: { fill: INK.secondary, fontSize: 11 } };
  const tooltip = <Tooltip contentStyle={{ background: INK.popover, border: `1px solid ${INK.border}`, borderRadius: 12, fontSize: 12 }} />;
  let body: React.ReactElement;
  if (chart.type === "pie") {
    body = (
      <PieChart>
        <Pie data={data} dataKey={chart.y[0]} nameKey={chart.x} outerRadius="80%" innerRadius="45%" stroke={INK.surface}>
          {data.map((_, i) => <Cell key={i} fill={CAT[i % CAT.length]} />)}
        </Pie>
        {tooltip}<Legend wrapperStyle={{ fontSize: 11, color: INK.secondary }} />
      </PieChart>
    );
  } else if (chart.type === "scatter") {
    body = (
      <ScatterChart>
        <CartesianGrid stroke={INK.grid} strokeDasharray="3 3" />
        <XAxis dataKey={chart.x} name={chart.x} {...axis} /><YAxis dataKey={chart.y[0]} name={chart.y[0]} {...axis} />
        {tooltip}<Scatter data={data} fill={CAT[0]} />
      </ScatterChart>
    );
  } else if (chart.type === "line") {
    body = (
      <LineChart data={data}>
        <CartesianGrid stroke={INK.grid} strokeDasharray="3 3" vertical={false} />
        {/* measurements over layers: the axis spans the values, not 0 to the top, and 250 points need no dots */}
        <XAxis dataKey={chart.x} {...axis} {...(chart.dataset ? { minTickGap: 16 } : {})} />
        <YAxis {...axis} width={70} {...(chart.dataset ? { domain: ["auto", "auto"] as [string, string] } : {})} />
        {tooltip}{chart.y.length > 1 && <Legend wrapperStyle={{ fontSize: 11 }} />}
        {chart.y.map((y, i) => (
          <Line key={y} dataKey={y} stroke={CAT[i % CAT.length]} strokeWidth={chart.dataset && data.length > 60 ? 1.5 : 2}
            dot={chart.dataset && data.length > 60 ? false : { r: 2.5 }} isAnimationActive={!chart.dataset || data.length <= 60} />
        ))}
      </LineChart>
    );
  } else {
    body = (
      <BarChart data={data}>
        <CartesianGrid stroke={INK.grid} strokeDasharray="3 3" vertical={false} />
        <XAxis dataKey={chart.x} {...axis} /><YAxis {...axis} width={70} />
        {tooltip}{chart.y.length > 1 && <Legend wrapperStyle={{ fontSize: 11 }} />}
        {chart.y.map((y, i) => <Bar key={y} dataKey={y} fill={CAT[i % CAT.length]} radius={[4, 4, 0, 0]} />)}
      </BarChart>
    );
  }
  return (
    <div className="mt-4 rounded-lg border border-white/[0.06] bg-surface/80 p-3">
      {chart.title && <p className="mb-2 text-sm font-medium text-zinc-200">{chart.title}</p>}
      <div className="h-64 w-full"><ResponsiveContainer>{body}</ResponsiveContainer></div>
      {chart.extremes && (
        <p className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-zinc-400">
          {(["low", "high"] as const).map((k) => (
            <span key={k}>
              {t.chat.agent[k]}<span className="font-mono text-zinc-300">{chart.x} {String(chart.extremes![k].x)}</span>
              {" = "}<span className="tabular-nums text-zinc-100">{num(chart.extremes![k].y)}</span>
            </span>
          ))}
        </p>
      )}
    </div>
  );
}

/** How the answer's results were computed, as SheetIR read it from the queries: columns (in words, with unit and
 * definition), the rows kept, and the grouping. A reader can check the query without reading SQL. */
function MethodBlock({ methods }: { methods: AnswerMethod[] }) {
  const { t } = useI18n();
  const a = t.chat.agent;
  const shown = methods.filter((m) => m.columns.length || m.filters.length || m.group_by.length).slice(0, 3);
  if (!shown.length) return null;
  return (
    <div title={a.methodHint} className="mt-3 rounded-lg border border-white/[0.07] bg-white/[0.02] px-3 py-2 text-xs text-zinc-300">
      <p className="mb-1 flex items-center gap-1.5 font-medium text-zinc-200"><ListTree className="size-3.5 text-blue-300" />{a.method}</p>
      {shown.map((m, i) => (
        <dl key={i} className={`grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 ${i ? "mt-2 border-t border-white/5 pt-2" : ""}`}>
          {m.columns.length > 0 && (<>
            <dt className="text-zinc-500">{a.methodColumns}</dt>
            <dd className="space-y-0.5">
              {m.columns.map((c) => (
                <div key={c.name}>
                  <code className="font-mono text-cyan-100">{c.name}</code>
                  {c.label && <span className="text-zinc-300"> · {c.label}</span>}
                  {c.unit && !["N/A", "NA", "-"].includes(c.unit) && <span className="text-zinc-400"> ({c.unit})</span>}
                  {c.definition && <span className="text-zinc-500"> — {c.definition}</span>}
                </div>
              ))}
            </dd>
          </>)}
          {m.filters.length > 0 && (<>
            <dt className="text-zinc-500">{a.methodFilters}</dt>
            <dd className="font-mono text-zinc-300">{m.filters.join(" · ")}</dd>
          </>)}
          {m.group_by.length > 0 && (<>
            <dt className="text-zinc-500">{a.methodGroup}</dt>
            <dd className="font-mono text-zinc-300">{m.group_by.join(", ")}</dd>
          </>)}
        </dl>
      ))}
    </div>
  );
}

type SandboxRow = {
  cell: string; label?: string; before?: unknown; after?: unknown; delta?: number;
  contents_before?: string; contents_after?: string;
};

/** What the agent tried in its sandbox, from its last sandbox step: the cells it typed into with their contents,
 * before and after, and the first cells whose value follows. The stored workbook is not changed by any of it. */
function SandboxBlock({ steps, onCell }: { steps: AgentStep[]; onCell: (cell: string) => void }) {
  const { t } = useI18n();
  const a = t.chat.agent;
  const last = [...steps].reverse().find((s) => s.tool === "sandbox_edit" && !s.result?.error && s.result?.edited);
  if (!last) return null;
  const r = last.result as { sandbox?: Record<string, string>; edited?: SandboxRow[]; effects?: SandboxRow[]; cells_that_change?: number };
  const edited = r.edited ?? [];
  if (!edited.length) return null;
  const effects = (r.effects ?? []).slice(0, 4);
  const show = (v: unknown) => typeof v === "number" ? v.toLocaleString(t.locale, { maximumFractionDigits: 4 })
    : v === null || v === undefined || v === "" ? "—" : String(v);
  const line = (x: SandboxRow, typed?: string) => (
    <div key={x.cell} className="flex flex-wrap items-baseline gap-x-2">
      <code role="button" onClick={() => onCell(x.cell)} className="cursor-pointer font-mono text-violet-100 hover:text-white">{x.cell}</code>
      {typed !== undefined && (
        <span className="flex flex-wrap items-baseline gap-x-1.5 font-mono">
          {x.contents_before ? <code className="text-zinc-500 line-through decoration-zinc-600">{x.contents_before}</code> : null}
          {x.contents_before ? <span className="text-zinc-600">→</span> : null}
          <code className="text-zinc-300">{typed || "—"}</code>
        </span>
      )}
      <span className="flex items-baseline gap-x-1.5">
        <span className="tabular-nums text-zinc-400">{show(x.before)}</span>
        <span className="text-zinc-600">→</span>
        <span className="tabular-nums font-medium text-zinc-100">{show(x.after)}</span>
      </span>
    </div>
  );
  return (
    <div className="mt-3 rounded-lg border border-violet-400/20 bg-violet-500/[0.06] px-3 py-2 text-xs text-zinc-300">
      <p className="mb-1 flex items-center gap-1.5 font-medium text-violet-100">
        <FlaskConical className="size-3.5" />{a.sandboxTitle}<span className="font-normal text-zinc-500">· {a.sandbox}</span>
      </p>
      <div className="space-y-0.5">{edited.map((x) => line(x, x.contents_after ?? r.sandbox?.[x.cell] ?? ""))}</div>
      {typeof r.cells_that_change === "number" && (
        <p className="mt-1.5 text-zinc-500">{a.changed(r.cells_that_change)}</p>
      )}
      {effects.length > 0 && <div className="mt-0.5 space-y-0.5">{effects.map((x) => line(x))}</div>}
    </div>
  );
}

/** The agent's answer: model and number check, its chart, how it was computed, the sheets it read, and its steps. */
function AgentMeta({ meta, workbook, onOpenSource, onOpenRows }: {
  meta: NonNullable<Message["meta"]>; workbook?: string | null; onOpenSource: (cell: string, workbook?: string) => void;
  onOpenRows?: (workbook: string, source: DatasetSource) => void;
}) {
  const { t } = useI18n();
  const steps = meta.steps ?? [];
  return (
    <>
      {meta.chart && <ChartBlock chart={meta.chart} />}
      {!!meta.method?.length && <MethodBlock methods={meta.method} />}
      <SandboxBlock steps={steps} onCell={(cell) => onOpenSource(cell, workbook ?? undefined)} />
      <div className="mt-4 space-y-3 border-t border-white/5 pt-3 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <span className="flex items-center gap-1.5 rounded-lg bg-blue-500/10 px-2 py-0.5 text-blue-200">
            <Sparkles className="size-3.5" />{t.chat.ai(meta.model ?? "")}
          </span>
          {meta.grounded ? (
            <span className="flex items-center gap-1.5 rounded-lg bg-emerald-500/10 px-2 py-0.5 text-emerald-300">
              <CircleCheck className="size-3.5" />{t.chat.grounded}
            </span>
          ) : (
            <span className="flex items-center gap-1.5 rounded-lg bg-amber-500/10 px-2 py-0.5 text-amber-300">
              <AlertTriangle className="size-3.5" />{t.chat.ungrounded((meta.ungrounded ?? []).join(", "))}
            </span>
          )}
          {meta.stopped && (
            <span className="flex items-center gap-1.5 rounded-lg bg-amber-500/10 px-2 py-0.5 text-amber-300">
              <AlertTriangle className="size-3.5" />{t.chat.agent.stopped}
            </span>
          )}
        </div>
        {!!meta.provenance?.length && (
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-zinc-500">{t.chat.agent.sources}:</span>
            {meta.provenance.slice(0, 16).map((p) => p.dataset ? (
              // a dataset: the rows the query read, opened in the data browser
              <button
                key={`${p.workbook_id ?? ""}|${p.sheet}|${p.range}`}
                title={`${p.workbook ? `${p.workbook} · ` : ""}${p.table_title ?? ""} · ${t.chat.agent.openRows}`}
                onClick={() => { const w = p.workbook_id ?? workbook; if (w && p.dataset) onOpenRows?.(w, p.dataset); }}
                className="flex items-center gap-1 rounded-md border border-cyan-400/20 bg-cyan-500/[0.07] px-2 py-0.5 text-xs text-cyan-100 transition hover:bg-cyan-500/20"
              >
                <Database className="size-3" />
                <span>{p.sheet} · {scopeText(p.dataset, t.dataset.scope, false)}</span>
                {(p.dataset.filters ?? []).map((f) => <span key={f} className="font-mono text-cyan-200/80">· {filterText(f, () => null)}</span>)}
              </button>
            ) : (
              <button
                key={`${p.workbook_id ?? ""}|${p.sheet}!${p.range}`}
                title={`${p.workbook ? `${p.workbook} · ` : ""}${p.table_title ?? ""} · ${t.chat.agent.openSource}`}
                onClick={() => onOpenSource(firstCell(p), p.workbook_id)}
                className="flex items-center gap-1 rounded-md border border-emerald-400/15 bg-emerald-500/[0.07] px-2 py-0.5 font-mono text-xs text-emerald-200 transition hover:bg-emerald-500/20"
              >
                <FileSpreadsheet className="size-3" />{p.workbook && <span className="font-sans text-emerald-300/70">{p.workbook} ·</span>}{p.sheet}!{p.range}
              </button>
            ))}
            {meta.provenance.length > 16 && <span className="text-zinc-500">+{meta.provenance.length - 16}</span>}
          </div>
        )}
        {!!steps.length && (
          <details className="group">
            <summary className="cursor-pointer select-none text-zinc-500 transition hover:text-zinc-300">
              {t.chat.agent.steps(steps.length)}{meta.seconds ? ` · ${meta.seconds}s` : ""}
            </summary>
            <ol className="mt-2 space-y-2.5">{steps.map((s) => <StepLine key={s.n} step={s} />)}</ol>
          </details>
        )}
      </div>
    </>
  );
}

/** Copy text to the clipboard; without the clipboard API (a page served over plain http from another machine), the
 * old way. */
async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const area = Object.assign(document.createElement("textarea"), { value: text });
    Object.assign(area.style, { position: "fixed", opacity: "0" });
    document.body.appendChild(area);
    area.select();
    try {
      return document.execCommand("copy");
    } catch {
      return false;
    } finally {
      area.remove();
    }
  }
}

/** Under an answer: when it was given and which file versions it rests on, and what can be done with it: copy its
 * text (as shown, without the Markdown), ask its question again. When a file has had a newer version since, or has
 * left the project, that is said, with asking again about the files as they are now. An answer that failed offers to
 * try again. */
function AnswerFooter({ message: m, current, disabled, onAskAgain }: {
  message: Message; current: Workbook[]; disabled: boolean; onAskAgain: () => void;
}) {
  const { t } = useI18n();
  const b = t.chat.basis;
  const [copied, setCopied] = useState(false);
  const action = "flex items-center gap-1 rounded-md px-1.5 py-0.5 transition enabled:hover:bg-white/5 enabled:hover:text-zinc-200 disabled:opacity-40";
  if (m.error) {
    return (
      <div className="mt-2 flex justify-end text-[11px]">
        <button onClick={onAskAgain} disabled={disabled} className={`${action} text-rose-200/80`}>
          <RotateCcw className="size-3" />{b.tryAgain}
        </button>
      </div>
    );
  }
  const files = m.files ?? [];
  const latest = (name: string) => current.find((w) => w.name.toLowerCase() === name.toLowerCase());
  const newer = files.flatMap((f) => { const w = latest(f.name); return w && w.id !== f.id ? [{ f, w }] : []; });
  const gone = files.filter((f) => !latest(f.name));
  const at = m.at ? new Date(m.at) : null; // absent in chats kept by the browser before they moved to the server
  const today = at && at.toDateString() === new Date().toDateString();

  async function copy(e: React.MouseEvent<HTMLButtonElement>) {
    const shown = e.currentTarget.closest("[data-answer]")?.querySelector<HTMLElement>(".md")?.innerText;
    if (await copyText(shown ?? m.content)) {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    }
  }

  return (
    <div className="mt-3 border-t border-white/5 pt-2 text-[11px] text-zinc-500">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <p className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-1">
          {at && (
            <time dateTime={m.at!} title={at.toLocaleString(t.locale, { dateStyle: "full", timeStyle: "medium" })}>
              {today ? at.toLocaleTimeString(t.locale, { timeStyle: "short" }) : at.toLocaleString(t.locale, { dateStyle: "medium", timeStyle: "short" })}
            </time>
          )}
          {files.map((f) => (
            <span key={f.id} title={b.fileHint} className="inline-flex items-center gap-1">
              {at && <span aria-hidden>·</span>}<FileSpreadsheet className="size-3 text-zinc-600" />{f.name}{f.version ? ` v${f.version}` : ""}
            </span>
          ))}
        </p>
        <span className="flex shrink-0 items-center gap-0.5">
          <button onClick={copy} title={b.copyHint} className={action}>
            {copied ? <Check className="size-3 text-emerald-300" /> : <Copy className="size-3" />}
            <span aria-live="polite">{copied ? b.copied : b.copy}</span>
          </button>
          {!newer.length && (
            <button onClick={onAskAgain} disabled={disabled} title={b.askAgainSame} className={action}>
              <RotateCcw className="size-3" />{b.askAgain}
            </button>
          )}
        </span>
      </div>
      {(newer.length > 0 || gone.length > 0) && (
        <div className="mt-1.5 flex flex-wrap items-center gap-2 rounded-md bg-amber-500/10 px-2.5 py-1.5 text-amber-200 ring-1 ring-amber-400/20">
          <AlertTriangle className="size-3.5 shrink-0" />
          <span className="min-w-0 flex-1">
            {[...newer.map(({ f, w }) => b.newer(f.name, f.version ?? "?", w.version)), ...gone.map((f) => b.gone(f.name))].join(" ")}
          </span>
          {newer.length > 0 && (
            <button onClick={onAskAgain} disabled={disabled} title={b.askAgainHint}
              className="flex shrink-0 items-center gap-1 rounded-md bg-amber-400/15 px-2 py-0.5 text-amber-50 ring-1 ring-amber-300/30 enabled:hover:bg-amber-400/25 disabled:opacity-50">
              <RotateCcw className="size-3" />{b.askAgain}
            </button>
          )}
        </div>
      )}
    </div>
  );
}

function Typing() {
  return (
    <div className="flex items-center gap-1.5 px-1 py-2">
      {[0, 1, 2].map((i) => (
        <motion.span
          key={i}
          className="size-1.5 rounded-full bg-zinc-400"
          animate={{ y: [0, -5, 0], opacity: [0.4, 1, 0.4] }}
          transition={{ duration: 0.9, repeat: Infinity, delay: i * 0.15 }}
        />
      ))}
    </div>
  );
}

type Props = {
  summary: Summary | null;
  messages: Message[];
  /** An answer to this chat is on its way. */
  pending: boolean;
  /** Nothing can be sent now: an answer is on its way (maybe in another project), or the conversation is loading. */
  busy?: boolean;
  /** The project's conversations: a new one, or another, from the header. */
  conversation?: ChatControls;
  /** The agent's steps so far, while an answer is on its way. */
  liveSteps?: AgentStep[];
  llm?: LlmStatus | null;
  onSend: (text: string) => void;
  onNewData: () => void;
  onShowGraph: (cell: string, workbook?: string) => void;
  onOpenSource: (cell: string, workbook?: string) => void;
  /** Open the rows of a dataset an answer's query read in the data browser. */
  onOpenRows?: (workbook: string, source: DatasetSource) => void;
  /** The project the chat belongs to: its files (one per file name) are what the AI answers from; `activeFile` is
   * the one on screen, which cell addresses and questions about structure or issues are about. */
  context?: { project: Project; files: Workbook[]; activeFile: string | null };
  /** The project's instructions and documents for the AI: a summary ("Instructions · 2 docs"), whether any is set,
   * and how to open them. */
  knowledge?: { summary: string; set: boolean; onOpen: () => void; instructions?: string;
    /** Keep a term the user defined (a reply's `memory`) in the project's instructions. */
    remember?: (term: string, meaning: string) => Promise<void> };
  onNavigate: (to: Exclude<Destination, "chat">) => void;
  onShowReport: () => void;
  /** Open a history record an answer made (an analysis S12, or a correction C13 to approve) in the twin view. */
  onOpenRecord?: (ref: string) => void;
  /** Starting questions in place of the workbook ones (a dataset has its own). */
  suggestions?: { title: string; prompt: string }[];
};

export function Chat({ summary, messages, pending, busy = false, conversation, liveSteps = [], llm, onSend, onNewData, onShowGraph, onOpenSource, onOpenRows, onNavigate, onShowReport, onOpenRecord, context, knowledge, suggestions }: Props) {
  const { t } = useI18n();
  const [draft, setDraft] = useState("");
  const scroller = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    // Follow new messages; the welcome screen (no messages) stays at the top.
    if (messages.length) scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: "smooth" });
  }, [messages, pending]);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    el.style.height = "0px";
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
  }, [draft]);

  // Cell names for the answers' cell ids, looked up once per workbook and cell.
  const [names, setNames] = useState<Record<string, string | null>>({});
  const asked = useRef(new Set<string>());
  const fileOf = (m: Message) => m.workbook ?? context?.activeFile ?? context?.files[0]?.id;
  const wanted = useMemo(() => {
    const by = new Map<string, Set<string>>();
    for (const m of messages) {
      const wid = m.role === "assistant" ? m.workbook ?? context?.activeFile ?? context?.files[0]?.id : undefined;
      if (!wid) continue;
      for (const c of [...(m.cells ?? []), ...cellsIn(m.content)]) {
        if (!by.has(wid)) by.set(wid, new Set());
        by.get(wid)!.add(c);
      }
    }
    return by;
  }, [messages, context?.activeFile, context?.files]);
  useEffect(() => {
    for (const [wid, cells] of wanted) {
      const missing = [...cells].filter((c) => !asked.current.has(`${wid}|${c}`));
      if (!missing.length) continue;
      missing.forEach((c) => asked.current.add(`${wid}|${c}`));
      api.cellNames(wid, missing).then((found) => {
        setNames((prev) => {
          const next = { ...prev };
          for (const c of missing) next[`${wid}|${c}`] = cellTitle(found[c]);
          return next;
        });
      }, () => { /* names are a nicety: without them the ids still show */ });
    }
  }, [wanted]);
  const nameOf = (m: Message) => (cell: string) => {
    const wid = fileOf(m);
    return wid ? names[`${wid}|${cell}`] ?? null : null;
  };

  const disabled = !summary || pending || busy;
  const pname = context ? projectName(context.project, t) : null;
  function submit(text = draft) {
    const t = text.trim();
    if (!t || disabled) return;
    onSend(t);
    setDraft("");
  }

  return (
    <div className="relative flex min-h-0 min-w-0 flex-1 flex-col">
      {/* Header */}
      <header className="flex items-center gap-3 border-b border-white/5 px-3 py-3 sm:gap-4 sm:px-6 sm:py-3.5">
        {context ? (
          <>
            <ProjectBadge project={context.project} size="lg" />
            <div className="min-w-0">
              <h2 className="truncate font-semibold text-white">{pname}</h2>
              <p className="truncate text-xs text-zinc-500">{t.projects.chatSub(context.files.length)}</p>
            </div>
            {conversation && (
              <div className="ml-auto flex shrink-0 items-center gap-2">
                {/* The sidebar's list of conversations is hidden on small screens: switch here instead */}
                <select value={conversation.current ?? ""} aria-label={t.chats.switcher}
                  onChange={(e) => (e.target.value ? conversation.onOpen(e.target.value) : conversation.onNew())}
                  className="max-w-[9rem] truncate rounded-md border border-white/10 bg-zinc-900 px-2 py-1 text-xs text-zinc-200 md:hidden">
                  <option value="">{t.chats.untitled}</option>
                  {conversation.threads.map((x) => <option key={x.id} value={x.id}>{x.title || t.chats.untitled}</option>)}
                </select>
                <button onClick={conversation.onNew} disabled={conversation.current === null} title={t.chats.new} aria-label={t.chats.new}
                  className="flex items-center gap-1.5 rounded-md border border-white/10 px-2.5 py-1 text-xs text-zinc-200 transition enabled:hover:bg-white/5 disabled:opacity-40">
                  <SquarePen className="size-3.5" /><span className="hidden lg:inline">{t.chats.new}</span>
                </button>
              </div>
            )}
            {knowledge && (
              // The sidebar has this button too: here only on small screens, where the sidebar is hidden.
              <button onClick={knowledge.onOpen} title={t.knowledge.open}
                className={`${conversation ? "" : "ml-auto"} flex shrink-0 items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs transition md:hidden ${knowledge.set
                  ? "border-blue-400/30 bg-blue-500/10 text-blue-100 hover:bg-blue-500/20" : "border-white/10 text-zinc-300 hover:bg-white/5"}`}>
                <BookOpen className="size-3.5" /><span className="sr-only sm:not-sr-only">{t.knowledge.button}</span>
                <span className={`hidden sm:inline ${knowledge.set ? "text-blue-300/80" : "text-zinc-500"}`}>· {knowledge.summary}</span>
              </button>
            )}
            {llm && <AiBadge llm={llm} className={`${knowledge ? "" : "ml-auto"} hidden md:flex`} />}
          </>
        ) : summary ? (
          <>
            <div className="min-w-0">
              <h2 className="truncate font-medium">{summary.name}</h2>
              <p className="truncate text-xs text-zinc-500">{summary.sheets.join(" · ")}</p>
            </div>
            <StatusBadge status={summary.status ?? "unverified"} onClick={onShowReport} />
            {summary.catalog?.built && summary.catalog.stats && (
              <span
                title={(summary.catalog.cards ?? []).map((c) => `${c.title} (${c.row_count})`).join("\n")}
                className="hidden items-center gap-1.5 rounded-full border border-cyan-300/15 bg-cyan-400/[0.06] px-3 py-1 text-xs text-cyan-100 md:flex"
              >
                <Table2 className="size-3.5" />{t.chat.catalog(summary.catalog.stats.cards, summary.catalog.stats.families)}
              </span>
            )}
            {!!summary.catalog?.stats?.low_confidence && (
              <span className="hidden items-center gap-1.5 rounded-full bg-amber-500/10 px-3 py-1 text-xs text-amber-300 md:flex">
                <AlertTriangle className="size-3.5" />{t.chat.lowConfidence(summary.catalog.stats.low_confidence)}
              </span>
            )}
            {llm && <AiBadge llm={llm} className="hidden xl:flex" />}
            <div className="ml-auto hidden gap-2 lg:flex">
              {[
                [t.chat.stats.formulas, summary.counts.formulas],
                [t.chat.stats.groups, summary.counts.groups],
                [t.chat.stats.tables, summary.counts.tables],
                [t.chat.stats.params, summary.counts.params],
              ].map(([k, v]) => (
                <span key={k} className="rounded-full border border-white/5 bg-white/[0.03] px-3 py-1 text-xs text-zinc-400">
                  <b className="mr-1 font-semibold text-zinc-100">{v}</b>{k}
                </span>
              ))}
            </div>
          </>
        ) : (
          <h2 className="font-medium text-zinc-400">{t.chat.noWorkbook}</h2>
        )}
      </header>

      {/* Messages */}
      <div ref={scroller} className="min-h-0 flex-1 overflow-y-auto">
        {/* A live log: screen readers read each new message; aria-busy holds the answer back until it is complete */}
        <div role="log" aria-live="polite" aria-busy={pending} className="mx-auto w-full max-w-3xl px-3 pb-6 pt-6 sm:px-6 sm:pt-8">
          {messages.length === 0 ? (
            <div className="flex min-h-[50vh] flex-col items-center justify-center text-center">
              <div className="mb-4 grid size-11 place-items-center rounded-lg bg-white/[0.04] ring-1 ring-white/10">
                <Bot className="size-6 text-blue-300" />
              </div>
              <h3 className="text-2xl font-semibold tracking-tight sm:text-3xl">
                {context && summary ? <span className="text-accent">{t.projects.askAbout(pname!)}</span>
                  : summary ? t.chat.askAbout(<span className="text-accent">{summary.name}</span>) : <span className="text-accent">{t.chat.hero}</span>}
              </h3>
              <p className="mt-3 max-w-xl text-sm leading-relaxed text-zinc-400">{t.chat.about.desc}</p>
              {summary ? (
                <div className="mt-6 grid w-full grid-cols-1 gap-3 sm:grid-cols-2">
                  {(suggestions ?? t.chat.suggestions).map(({ title, prompt }, i) => {
                    const Icon = SUGGESTION_ICONS[i];
                    return (
                    <motion.button
                      key={title}
                      initial={{ opacity: 0, y: 10 }}
                      animate={{ opacity: 1, y: 0 }}
                      transition={{ delay: 0.05 + i * 0.05 }}
                      onClick={() => submit(prompt)}
                      className="field group flex items-center gap-3 rounded-lg bg-white/[0.03] p-4 text-left transition hover:-translate-y-0.5 hover:bg-white/[0.06]"
                    >
                      <span className="grid size-9 place-items-center rounded-md bg-white/5 text-blue-300 transition group-hover:text-cyan-300">
                        <Icon className="size-4" />
                      </span>
                      <span>
                        <span className="block text-sm font-medium">{title}</span>
                        <span className="block text-xs text-zinc-500">{prompt}</span>
                      </span>
                    </motion.button>
                    );
                  })}
                </div>
              ) : (
                <button
                  onClick={onNewData}
                  className="mt-6 rounded-full bg-blue-600 px-6 py-2.5 text-sm font-medium text-snow shadow-lg transition hover:bg-blue-500"
                >
                  {t.chat.newData}
                </button>
              )}
              <p className="mt-5 flex items-center gap-2 text-xs text-zinc-500">
                <Lock className="size-3.5 shrink-0 text-emerald-300/80" />
                {t.chat.about.privacy}
              </p>
              {/* What the other views do: the rail on the left shows them too, so this stays folded */}
              <details className="group mt-3 w-full text-left">
                <summary className="mx-auto flex w-fit cursor-pointer list-none items-center gap-1.5 rounded-md px-2 py-1 text-xs text-zinc-500 transition hover:text-zinc-300 [&::-webkit-details-marker]:hidden">
                  <ChevronRight className="size-3.5 transition-transform group-open:rotate-90" />{t.chat.about.more}
                </summary>
                <div className="mt-2 grid gap-1 rounded-xl border border-white/[0.07] bg-white/[0.025] p-3 sm:grid-cols-2">
                  {FEATURES.map(({ key, icon: Icon, tint }) => {
                    const f = t.chat.about.features[key];
                    return (
                      <button
                        key={key}
                        onClick={() => (key === "chat" ? box.current?.focus() : onNavigate(key))}
                        className="group/f flex items-start gap-3 rounded-lg p-2.5 text-left transition hover:bg-white/[0.05]"
                      >
                        <span className={`grid size-8 shrink-0 place-items-center rounded-md bg-white/5 ring-1 ring-white/10 ${tint}`}>
                          <Icon className="size-4" />
                        </span>
                        <span className="min-w-0">
                          <span className="block text-sm font-medium text-zinc-100">{f.title}</span>
                          <span className="block text-xs leading-relaxed text-zinc-500 group-hover/f:text-zinc-400">{f.body}</span>
                        </span>
                      </button>
                    );
                  })}
                </div>
              </details>
            </div>
          ) : (
            <div className="space-y-6">
              <AnimatePresence initial={false}>
                {messages.map((m, i) => (
                  <motion.div
                    key={m.id}
                    initial={{ opacity: 0, y: 10 }}
                    animate={{ opacity: 1, y: 0 }}
                    transition={{ type: "spring", stiffness: 400, damping: 34 }}
                    className={`flex gap-3 ${m.role === "user" ? "flex-row-reverse" : ""}`}
                  >
                    <span
                      className={`grid size-8 shrink-0 place-items-center rounded-md ${
                        m.role === "user"
                          ? "bg-white/10 text-zinc-300"
                          : "bg-blue-600 text-snow shadow-lg"
                      }`}
                    >
                      {m.role === "user" ? <User className="size-4" /> : <Bot className="size-4" />}
                    </span>
                    {m.role === "user" ? (
                      <div className="max-w-[80%] whitespace-pre-wrap rounded-lg rounded-tr-sm bg-blue-600 px-4 py-2.5 text-[14.5px] text-snow shadow-lg">
                        {m.content}
                      </div>
                    ) : (
                      <div data-answer
                        className={`min-w-0 max-w-[92%] rounded-lg rounded-tl-md border px-5 py-4 ${
                          m.error ? "border-rose-400/20 bg-rose-500/10 text-rose-100" : "border-white/[0.06] bg-white/[0.035]"
                        }`}
                      >
                        {m.meta?.asked_as && (
                          <p className="mb-2 flex items-start gap-1.5 text-xs text-zinc-500" title={t.chat.askedAsHint}>
                            <CornerDownRight className="mt-px size-3.5 shrink-0" />
                            <span>{t.chat.askedAs(m.meta.asked_as)}</span>
                          </p>
                        )}
                        {m.meta?.fallback && <ReplyMeta meta={m.meta} />}
                        <Markdown text={m.content} onCell={(id) => submit(id)} nameOf={nameOf(m)} />
                        {m.meta?.source === "llm" && <ReplyMeta meta={m.meta} />}
                        {m.meta?.source === "agent" && <AgentMeta meta={m.meta} workbook={m.workbook} onOpenSource={onOpenSource} onOpenRows={onOpenRows} />}
                        {!!m.meta?.records?.length && (
                          <div className="mt-3 flex flex-wrap gap-2">
                            {m.meta.records.map((ref) => {
                              const correction = ref.startsWith("C");
                              return (
                                <button key={ref} onClick={() => onOpenRecord?.(ref)}
                                  className={`flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs ring-1 transition ${correction
                                    ? "bg-amber-400/10 text-amber-100 ring-amber-300/30 hover:bg-amber-400/20"
                                    : "bg-white/5 text-zinc-200 ring-white/10 hover:bg-white/10"}`}>
                                  <GitBranch className="size-3.5" />
                                  {correction ? t.twin.chat.correction(ref) : t.twin.chat.scenario(ref)}
                                  <span className="text-[11px] underline">{t.twin.chat.open}</span>
                                </button>
                              );
                            })}
                          </div>
                        )}
                        {!!m.meta?.knowledge?.length && (
                          <p className="mt-2 flex flex-wrap items-center gap-1.5 text-xs text-zinc-500">
                            <BookOpen className="size-3.5 text-blue-300" />{t.knowledge.used}
                            {m.meta.knowledge.map((d) => (
                              <span key={d.id} className="inline-flex flex-wrap items-center gap-1">
                                <button onClick={knowledge?.onOpen}
                                  className="rounded-md border border-blue-400/20 bg-blue-500/[0.07] px-1.5 py-0.5 text-blue-200 hover:bg-blue-500/15">
                                  {d.name}{d.whole ? "" : ` (${t.knowledge.excerpt})`}
                                </button>
                                {/* The pages the passages came from: each opens the document there */}
                                {context && (d.pages ?? []).slice(0, 8).map((p) => (
                                  <a key={p} href={api.docFileUrl(context.project.id, d.id, p)} target="_blank" rel="noreferrer"
                                    title={t.knowledge.openPage(d.name, p)}
                                    className="rounded-md border border-blue-400/15 px-1.5 py-0.5 tabular-nums text-blue-200/90 hover:bg-blue-500/15">p.{p}</a>
                                ))}
                              </span>
                            ))}
                          </p>
                        )}
                        {!!m.meta?.memory?.length && knowledge?.remember && (
                          <MemoryOffers items={m.meta.memory} instructions={knowledge.instructions ?? ""} onSave={knowledge.remember} />
                        )}
                        {!!m.cells?.length && (
                          <div className="mt-4 flex flex-wrap gap-2 border-t border-white/5 pt-3">
                            {m.cells.map((c) => (
                              <button
                                key={c}
                                onClick={() => onShowGraph(c, m.workbook)}
                                className="flex items-center gap-1.5 rounded-lg border border-blue-400/20 bg-blue-500/10 px-2.5 py-1 text-xs text-blue-200 transition hover:bg-blue-500/20"
                              >
                                <Network className="size-3.5" />{t.chat.showInGraph(c, nameOf(m)(c) ?? undefined)}
                              </button>
                            ))}
                          </div>
                        )}
                        <AnswerFooter message={m} current={context?.files ?? []} disabled={disabled}
                          onAskAgain={() => {
                            const q = messages.slice(0, i).reverse().find((x) => x.role === "user");
                            if (q) submit(q.content);
                          }} />
                      </div>
                    )}
                  </motion.div>
                ))}
                {pending && (
                  <motion.div key="typing" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className="flex gap-3">
                    <span className="grid size-8 place-items-center rounded-md bg-blue-600 text-snow">
                      <Bot className="size-4" />
                    </span>
                    <div className="min-w-0 max-w-[92%] rounded-lg rounded-tl-md border border-white/[0.06] bg-white/[0.035] px-4 py-2">
                      <div className="flex items-center gap-3">
                        <Typing />
                        <span className="text-xs text-zinc-500">{t.chat.thinking}</span>
                      </div>
                      {!!liveSteps.length && (
                        <ol className="mb-2 mt-1 space-y-2.5 text-xs">{liveSteps.map((s) => <StepLine key={s.n} step={s} />)}</ol>
                      )}
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>
            </div>
          )}
        </div>
      </div>

      {/* Composer */}
      <div className="shrink-0 border-t border-white/5 bg-canvas pb-3 pt-2 sm:pb-6">
        <div className="mx-auto w-full max-w-3xl px-3 sm:px-6">
          {context && context.files.length > 0 && (
            <div role="region" aria-label={t.projects.context} tabIndex={0}
              className="mb-2 flex items-center gap-1.5 overflow-x-auto overscroll-x-contain whitespace-nowrap pb-1 text-xs">
              <span className="flex shrink-0 items-center gap-1.5 text-zinc-500"><ProjectBadge project={context.project} size="sm" />{t.projects.context}:</span>
              {context.files.map((w) => {
                const inView = w.id === context.activeFile;
                return (
                  <span key={w.id} title={inView ? t.projects.inViewHint : w.name}
                    className={`inline-flex max-w-[16rem] shrink-0 items-center gap-1 rounded-md border px-2 py-0.5 ${inView ? "border-blue-400/40 bg-blue-500/10 text-blue-100" : "border-white/10 bg-white/[0.04] text-zinc-300"}`}>
                    <FileSpreadsheet className="size-3 shrink-0 text-emerald-300" />
                    <span className="truncate">{w.name}</span>
                    {inView && context.files.length > 1 && <span className="shrink-0 text-xs text-blue-300">· {t.projects.inView}</span>}
                  </span>
                );
              })}
              {knowledge?.set && (
                <button onClick={knowledge.onOpen} title={t.knowledge.open}
                  className="inline-flex shrink-0 items-center gap-1 rounded-md border border-blue-400/30 bg-blue-500/10 px-2 py-0.5 text-blue-100 hover:bg-blue-500/20">
                  <BookOpen className="size-3 shrink-0" />{knowledge.summary}
                </button>
              )}
            </div>
          )}
          <div className="field flex items-end gap-2 rounded-xl bg-zinc-900/80 p-1.5 pl-3 shadow-2xl shadow-black/50 sm:p-2 sm:pl-5">
            <Crosshair className="mb-3 hidden size-4 shrink-0 text-zinc-600 sm:block" />
            <textarea
              ref={box}
              rows={1}
              value={draft}
              disabled={!summary}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  submit();
                }
              }}
              placeholder={summary ? (pname ? t.projects.placeholder(pname) : t.chat.placeholder) : t.chat.placeholderEmpty}
              className="max-h-[180px] min-w-0 flex-1 resize-none bg-transparent py-2.5 text-[15px] text-zinc-100 outline-none placeholder:text-zinc-600 disabled:cursor-not-allowed"
            />
            <button
              onClick={() => submit()}
              disabled={disabled || !draft.trim()}
              aria-label={t.chat.send}
              className="grid size-9 shrink-0 place-items-center rounded-lg bg-blue-600 sm:size-10 text-snow shadow-lg transition enabled:hover:bg-blue-500 disabled:cursor-not-allowed disabled:opacity-45 disabled:shadow-none"
            >
              <ArrowUp className="size-5" />
            </button>
          </div>
          <p className="mt-2 hidden text-center text-xs text-zinc-600 sm:block">{t.chat.footer}</p>
        </div>
      </div>
    </div>
  );
}

/** Shown only when the user should know how answers are made: no model is configured (the built-in rules answer), or
 * the model is a cloud service (questions and data excerpts leave the network). A model on this machine or the LAN is
 * the normal case and needs no badge: each answer names its model. Details on hover. */
function AiBadge({ llm, className }: { llm: LlmStatus; className: string }) {
  const { t } = useI18n();
  const s = t.chat.ai_status;
  if (llm.enabled && llm.local) return null;
  // "hf.co/unsloth/Qwen3.6-35B-A3B-GGUF:UD-Q5_K_M" -> "Qwen3.6-35B-A3B"
  const short = (llm.model ?? "").split("/").pop()!.split(":")[0].replace(/-GGUF$/i, "") || (llm.model ?? "");
  const [label, title, tone] = !llm.enabled
    ? [s.off, s.offHint(llm.reason ?? ""), "bg-white/[0.04] text-zinc-400 ring-white/10"]
    : [s.cloud(short), s.cloudHint(llm.model ?? "", llm.endpoint ?? ""), "bg-sky-500/10 text-sky-300 ring-sky-400/20"];
  return (
    <span title={title} className={`${className} max-w-[18rem] shrink-0 cursor-help items-center gap-1.5 rounded-full px-3 py-1 text-xs ring-1 ${tone}`}>
      {!llm.enabled ? <Bot className="size-3.5 shrink-0" /> : <Cloud className="size-3.5 shrink-0" />}
      <span className="truncate">{label}</span>
    </span>
  );
}
