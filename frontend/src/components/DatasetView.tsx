"use client";

import { AlertTriangle, BookOpen, Database, FileText, Loader2, MessageSquareText, RotateCcw, Wand2 } from "lucide-react";
import { useState } from "react";
import { DatasetBrowser, type BrowseRequest } from "@/components/DatasetBrowser";
import { api, type DatasetNote, type DatasetSummary, type DictionaryEntry, type DictionarySuggestion, type KnowledgeDoc } from "@/lib/api";
import { useI18n } from "@/lib/i18n";

type Props = {
  workbookId: string | null;
  info: DatasetSummary | null;
  projectId: string | null;
  docs: KnowledgeDoc[];
  onChanged: (info: DatasetSummary) => void;
  onOpenKnowledge: () => void;
  /** Rows to open in the data browser (an answer's source); the view opens on that tab. */
  request?: BrowseRequest | null;
  /** This is the newest version: its values can be corrected (a correction makes the next version). */
  editable?: boolean;
  /** Open a history record (a correction just proposed) in the Twin view's history. */
  onOpenRecord?: (ref: string) => void;
};

type Tab = "overview" | "browse" | "columns";

const num = (v: number | null | undefined, locale: string) =>
  v === null || v === undefined ? "—" : Math.abs(v) >= 1e5 || (v !== 0 && Math.abs(v) < 1e-3)
    ? v.toExponential(3) : v.toLocaleString(locale, { maximumFractionDigits: 4 });

/** [1, 2, 3, 7] -> "1–3, 7" */
const ranges = (ns: number[]) => {
  const out: string[] = [];
  for (let i = 0; i < ns.length; i++) {
    let j = i;
    while (j + 1 < ns.length && ns[j + 1] === ns[j] + 1) j++;
    out.push(i === j ? String(ns[i]) : `${ns[i]}–${ns[j]}`);
    i = j;
  }
  return out.join(", ");
};

/** A dataset in place of a workbook's structure: its size, parts and columns, and the column dictionary read from the
 * project's documents (sheetir/dictionary.py), which the user checks before it names the columns. */
export function DatasetView({ workbookId, info, projectId, docs, onChanged, onOpenKnowledge, request = null, editable = false, onOpenRecord }: Props) {
  const { t } = useI18n();
  const s = t.dataset;
  const [tab, setTab] = useState<Tab>(request ? "browse" : "overview");
  const [review, setReview] = useState<DictionarySuggestion | null>(null);
  const [entries, setEntries] = useState<DictionaryEntry[]>([]);
  const [busy, setBusy] = useState<"reading" | "applying" | null>(null);
  const [error, setError] = useState<string | null>(null);

  if (!workbookId || !info) {
    return <div className="grid flex-1 place-items-center text-zinc-500"><Loader2 className="size-6 animate-spin" /></div>;
  }
  const total = info.stats.columns;
  const named = info.columns.filter((c) => c.label).length;

  async function read() {
    if (!workbookId || !projectId) return;
    setBusy("reading");
    setError(null);
    try {
      const r = await api.suggestDictionary(workbookId, projectId);
      setReview(r);
      setEntries(r.entries.map((e) => ({ ...e })));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  async function apply() {
    if (!workbookId || !review) return;
    setBusy("applying");
    setError(null);
    try {
      onChanged(await api.applyDictionary(workbookId, entries.filter((e) => e.label.trim()), review.doc.name));
      setReview(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  async function clear() {
    if (!workbookId) return;
    setBusy("applying");
    try {
      onChanged(await api.clearDictionary(workbookId));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  const edit = (i: number, patch: Partial<DictionaryEntry>) =>
    setEntries((es) => es.map((e, k) => (k === i ? { ...e, ...patch } : e)));
  const stats: [number, string][] = [
    [info.stats.rows, s.stat.rows], [info.stats.files, s.stat.files], [info.stats.parts, s.stat.parts],
    [info.stats.layers, s.stat.layers], [info.stats.columns, s.stat.columns],
  ];

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-6xl px-4 py-6 md:px-8">
        <header className="flex flex-wrap items-center gap-3">
          <span className="grid size-10 place-items-center rounded-lg bg-cyan-400/10 ring-1 ring-cyan-300/25">
            <Database className="size-5 text-cyan-300" />
          </span>
          <div className="min-w-0">
            <h1 className="truncate text-xl font-semibold">{info.name}</h1>
            <p className="text-xs text-zinc-500">{s.overview} · {s.table(info.table)}</p>
          </div>
          <div className="ml-auto flex flex-wrap gap-2">
            {stats.map(([v, label]) => (
              <span key={label} className="rounded-full border border-white/5 bg-white/[0.03] px-3 py-1 text-xs text-zinc-400">
                <b className="mr-1 font-semibold text-zinc-100">{v.toLocaleString(t.locale)}</b>{label}
              </span>
            ))}
          </div>
        </header>

        <nav role="tablist" className="mt-5 flex gap-1 border-b border-white/10">
          {(["overview", "browse", "columns"] as const).map((k) => (
            <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)}
              className={`-mb-px border-b-2 px-3 py-2 text-sm ${tab === k ? "border-cyan-300 text-white" : "border-transparent text-zinc-400 hover:text-zinc-200"}`}>
              {s.tabs[k]}
            </button>
          ))}
        </nav>

        {tab === "browse" && (
          <DatasetBrowser key={request?.n ?? 0} workbookId={workbookId} info={info} request={request}
            projectId={projectId} editable={editable} onOpenRecord={onOpenRecord} />
        )}

        {tab === "overview" && named < total && (
          <p className="mt-5 flex flex-wrap items-center gap-3 rounded-lg border border-white/10 bg-white/[0.02] p-3 text-sm text-amber-100">
            <BookOpen className="size-4 text-blue-300" /><span className="flex-1">{s.unnamed(total - named)}</span>
            <button onClick={() => setTab("columns")} className="rounded-md border border-white/10 px-3 py-1 text-zinc-200 hover:bg-white/[0.06]">{s.tabs.columns}</button>
          </p>
        )}

        {tab === "overview" && (info.notes ?? []).length > 0 && (
          <section className="mt-5 rounded-lg border border-amber-300/20 bg-amber-400/[0.05] p-4">
            <h2 className="mb-2 flex items-center gap-2 text-sm font-medium text-amber-100"><AlertTriangle className="size-4" />{s.warnings}</h2>
            <ul className="list-disc space-y-1 pl-6 text-sm text-amber-50/90">
              {info.notes.map((n, i) => <li key={i}>{noteText(n, s.note)}</li>)}
            </ul>
          </section>
        )}

        {/* The dictionary: what the columns mean, from the project's documents */}
        {tab === "columns" && (
        <section className="mt-5 rounded-lg border border-white/10 bg-white/[0.02] p-4">
          <div className="flex flex-wrap items-center gap-3">
            <BookOpen className="size-4 text-blue-300" />
            <p className={`flex-1 text-sm ${named < total ? "text-amber-100" : "text-zinc-300"}`}>
              {named < total ? s.unnamed(total - named) : s.named(named, total)}
            </p>
            {docs.length === 0 ? (
              <button onClick={onOpenKnowledge} className="rounded-md border border-white/10 px-3 py-1.5 text-sm text-zinc-200 hover:bg-white/[0.06]">
                {s.openKnowledge}
              </button>
            ) : (
              <button onClick={read} disabled={!!busy}
                className="flex items-center gap-1.5 rounded-md bg-blue-600 px-3 py-1.5 text-sm font-medium text-snow hover:bg-blue-500 disabled:opacity-60">
                {busy === "reading" ? <Loader2 className="size-4 animate-spin" /> : <Wand2 className="size-4" />}
                {busy === "reading" ? s.reading : info.dictionary ? s.rereadDocs : s.readDocs}
              </button>
            )}
            {info.dictionary && !review && (
              <button onClick={clear} disabled={!!busy} className="flex items-center gap-1.5 rounded-md px-3 py-1.5 text-sm text-zinc-400 hover:bg-white/[0.06] hover:text-white">
                <RotateCcw className="size-4" />{s.clear}
              </button>
            )}
          </div>
          {docs.length === 0 && <p className="mt-2 text-xs text-zinc-500">{s.noDocs}</p>}
          {error && <p role="alert" className="mt-3 rounded-md border border-rose-400/20 bg-rose-500/10 px-3 py-2 text-sm text-rose-200">{error}</p>}

          {review && (
            <div className="mt-4">
              <p className="flex items-start gap-2 text-sm text-zinc-300">
                <FileText className="mt-0.5 size-4 shrink-0 text-blue-300" />
                {s.review(review.doc.name, review.entries.length, review.columns, review.method === "llm")}
              </p>
              {review.problems.missing.length > 0 && (
                <p className="mt-1 text-xs text-amber-200">{s.missing(ranges(review.problems.missing))}</p>
              )}
              <div className="mt-3 max-h-[28rem] overflow-auto rounded-md border border-white/[0.07]">
                <table className="w-full text-sm">
                  <thead className="sticky top-0 bg-zinc-900 text-left text-xs text-zinc-400">
                    <tr>
                      <th className="px-2 py-1.5">{s.col.index}</th><th className="px-2 py-1.5">{s.col.label}</th>
                      <th className="px-2 py-1.5">{s.col.unit}</th><th className="px-2 py-1.5">{s.col.definition}</th>
                      <th className="px-2 py-1.5">{s.page}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {entries.map((e, i) => (
                      <tr key={e.index} className="border-t border-white/[0.05]">
                        <td className="px-2 py-1 text-zinc-500">{e.index}</td>
                        <td className="px-1 py-1"><input value={e.label} onChange={(x) => edit(i, { label: x.target.value })} aria-label={`${s.col.label} ${e.index}`}
                          className="w-full min-w-40 rounded bg-white/[0.04] px-2 py-1 outline-none focus:ring-1 focus:ring-blue-400/50" /></td>
                        <td className="px-1 py-1"><input value={e.unit ?? ""} onChange={(x) => edit(i, { unit: x.target.value || null })} aria-label={`${s.col.unit} ${e.index}`}
                          className="w-20 rounded bg-white/[0.04] px-2 py-1 outline-none focus:ring-1 focus:ring-blue-400/50" /></td>
                        <td className="px-1 py-1"><input value={e.definition} onChange={(x) => edit(i, { definition: x.target.value })} aria-label={`${s.col.definition} ${e.index}`}
                          className="w-full min-w-64 rounded bg-white/[0.04] px-2 py-1 outline-none focus:ring-1 focus:ring-blue-400/50" /></td>
                        <td className="px-2 py-1">
                          {e.page && projectId ? (
                            <a href={api.docFileUrl(projectId, review.doc.id, e.page)} target="_blank" rel="noreferrer"
                              title={t.knowledge.openPage(review.doc.name, e.page)} className="text-blue-300 hover:underline">p.{e.page}</a>
                          ) : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="mt-3 flex gap-2">
                <button onClick={apply} disabled={!!busy || !entries.length}
                  className="flex items-center gap-1.5 rounded-md bg-blue-600 px-4 py-1.5 text-sm font-medium text-snow hover:bg-blue-500 disabled:opacity-60">
                  {busy === "applying" && <Loader2 className="size-4 animate-spin" />}{busy === "applying" ? s.applying : s.apply}
                </button>
                <button onClick={() => setReview(null)} disabled={!!busy} className="rounded-md px-3 py-1.5 text-sm text-zinc-300 hover:bg-white/[0.06]">{s.cancel}</button>
              </div>
            </div>
          )}
        </section>
        )}

        {tab === "overview" && (
        <section className="mt-6">
          <h2 className="mb-2 text-sm font-medium text-zinc-300">{s.partsTitle}</h2>
          <div className="overflow-x-auto rounded-md border border-white/[0.07]">
            <table className="w-full text-sm">
              <thead className="bg-white/[0.03] text-left text-xs text-zinc-400">
                <tr><th className="px-3 py-2">{s.part.folder}</th><th className="px-3 py-2">{s.part.files}</th>
                  <th className="px-3 py-2">{s.part.layers}</th><th className="px-3 py-2">{s.part.rows}</th></tr>
              </thead>
              <tbody>
                {info.parts.map((p) => (
                  <tr key={`${p.part}-${p.folder}`} className="border-t border-white/[0.05]">
                    <td className="px-3 py-1.5">{p.folder ?? "—"}{p.part !== null && <span className="ml-2 text-xs text-zinc-500">part = {p.part}</span>}</td>
                    <td className="px-3 py-1.5">{p.files.toLocaleString(t.locale)}</td>
                    <td className="px-3 py-1.5">{p.first_layer ?? "—"}–{p.last_layer ?? "—"}</td>
                    <td className="px-3 py-1.5">{p.rows.toLocaleString(t.locale)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
        )}

        {tab === "columns" && (
        <section className="mt-6">
          <h2 className="mb-2 text-sm font-medium text-zinc-300">{s.columnsTitle}</h2>
          <div className="overflow-x-auto rounded-md border border-white/[0.07]">
            <table className="w-full text-sm">
              <thead className="bg-white/[0.03] text-left text-xs text-zinc-400">
                <tr>
                  <th className="px-3 py-2">{s.col.index}</th><th className="px-3 py-2">{s.col.name}</th>
                  <th className="px-3 py-2">{s.col.label}</th><th className="px-3 py-2">{s.col.unit}</th>
                  <th className="px-3 py-2">{s.col.definition}</th><th className="px-3 py-2 text-right">{s.col.values}</th>
                  <th className="px-3 py-2">{s.col.range}</th><th className="px-3 py-2">{s.col.empty}</th>
                </tr>
              </thead>
              <tbody>
                {info.columns.map((c) => (
                  <tr key={c.name} className="border-t border-white/[0.05] align-top">
                    <td className="px-3 py-1.5 text-zinc-500">{c.index}</td>
                    <td className="px-3 py-1.5 font-mono text-xs text-cyan-100">{c.name}</td>
                    <td className="px-3 py-1.5">{c.label ?? <span className="text-zinc-600">—</span>}</td>
                    <td className="px-3 py-1.5 text-zinc-300">{c.unit ?? ""}</td>
                    <td className="px-3 py-1.5 text-zinc-400">{c.definition ?? ""}</td>
                    <td className="px-3 py-1.5 text-right tabular-nums">{c.count.toLocaleString(t.locale)}</td>
                    <td className="whitespace-nowrap px-3 py-1.5 tabular-nums text-zinc-300">{num(c.min, t.locale)} – {num(c.max, t.locale)}</td>
                    <td className="px-3 py-1.5 text-amber-200/90">{c.empty_layers}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
        )}
      </div>
    </div>
  );
}

function noteText(n: DatasetNote, say: ReturnType<typeof useI18n>["t"]["dataset"]["note"]) {
  switch (n.kind) {
    case "empty_all": return say.empty_all(n.columns);
    case "empty_layers": return say.empty_layers(n.columns, n.layers);
    case "zeros": return say.zeros(n.columns, n.share);
    case "constant": return say.constant(n.columns, n.value);
  }
}

/** What a workbook-only view shows for a dataset. */
export function NotApplicable({ onOverview, onChat }: { onOverview: () => void; onChat: () => void }) {
  const { t } = useI18n();
  const s = t.dataset.notApplicable;
  return (
    <div className="grid flex-1 place-items-center p-6">
      <div className="max-w-md text-center">
        <span className="mx-auto mb-4 grid size-12 place-items-center rounded-lg bg-cyan-400/10 ring-1 ring-cyan-300/25">
          <Database className="size-6 text-cyan-300" />
        </span>
        <h2 className="text-lg font-semibold">{s.title}</h2>
        <p className="mt-2 text-sm leading-relaxed text-zinc-400">{s.body}</p>
        <div className="mt-5 flex justify-center gap-2">
          <button onClick={onOverview} className="flex items-center gap-1.5 rounded-md bg-blue-600 px-3 py-1.5 text-sm font-medium text-snow hover:bg-blue-500">
            <Database className="size-4" />{s.overview}
          </button>
          <button onClick={onChat} className="flex items-center gap-1.5 rounded-md border border-white/10 px-3 py-1.5 text-sm text-zinc-200 hover:bg-white/[0.06]">
            <MessageSquareText className="size-4" />{s.chat}
          </button>
        </div>
      </div>
    </div>
  );
}
