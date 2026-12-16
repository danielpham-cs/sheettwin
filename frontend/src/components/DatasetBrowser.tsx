"use client";

import { ArrowUpRight, Check, ChevronLeft, ChevronRight, Download, History, Info, Loader2, Pencil, Search, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { ACTOR_KEY, api, type DatasetFiles, type DatasetRows, type DatasetScope, type DatasetSummary } from "@/lib/api";
import { columnSuffix, datasetAddress, filterText, scopeText } from "@/lib/datasetScope";
import { useI18n } from "@/lib/i18n";

/** Rows asked for from outside the browser: an answer's source (the rows its query read). */
export type BrowseRequest = { scope: DatasetScope; complete: boolean; n: number };

type Props = {
  workbookId: string; info: DatasetSummary; request: BrowseRequest | null;
  /** The project, where a correction of a value is recorded; null: no corrections. */
  projectId?: string | null;
  /** The newest version: a value can be corrected (approved, the correction makes the next version). */
  editable?: boolean;
  onOpenRecord?: (ref: string) => void;
};

/** A value picked to correct: where it is and what it holds now. */
type Editing = { file: string; line: number; column: string; index: number; current: number | null };

const by = () => { try { return localStorage.getItem(ACTOR_KEY)?.trim() || undefined; } catch { return undefined; } };

const PAGE = 100;

const fmt = (v: number | null, locale: string) =>
  v === null ? "" : Math.abs(v) >= 1e6 || (v !== 0 && Math.abs(v) < 1e-4)
    ? v.toExponential(3) : v.toLocaleString(locale, { maximumFractionDigits: 5 });

/** A dataset's rows as its files hold them: pick a file (or open the rows an answer read), show groups of columns, and
 * see every row with its line in its file. A row that does not meet the filters stays, struck through, so the reader
 * sees what an answer left out (sheetir/dataset_rows.py). Mount it with key={request?.n} to start from a request. */
export function DatasetBrowser({ workbookId, info, request, projectId = null, editable = false, onOpenRecord }: Props) {
  const { t } = useI18n();
  const b = t.dataset.browse;
  const col = useMemo(() => new Map(info.columns.map((c) => [c.name, c])), [info.columns]);
  const labelOf = (name: string) => col.get(name)?.label ?? null;

  const [files, setFiles] = useState<DatasetFiles | null>(null);
  const [picked, setPicked] = useState<DatasetScope | null>(request ? { ...request.scope, filters: undefined } : null);
  const [filters, setFilters] = useState<string[]>(request?.scope.filters ?? []);
  const [fromAnswer, setFromAnswer] = useState(!!request);
  const [shown, setShown] = useState<Set<string>>(() => {
    const groups = info.groups ?? [];
    const wanted = new Set((request?.scope.filters ?? []).map((f) => f.split(":")[0]));
    const keys = groups.filter((g, i) => i === 0 || g.columns.some((c) => wanted.has(c))).map((g) => g.key);
    if (keys.length < 2 && groups[1]) keys.push(groups[1].key);
    return new Set(keys);
  });
  const [offset, setOffset] = useState(0);
  const [search, setSearch] = useState("");
  const [page, setPage] = useState<{ key: string; data?: DatasetRows; error?: string } | null>(null);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [value, setValue] = useState("");
  const [reason, setReason] = useState("");
  const [editError, setEditError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [proposed, setProposed] = useState<string | null>(null);
  const e = t.dataset.edit;
  const canEdit = editable && !!projectId;

  useEffect(() => {
    let alive = true;
    api.datasetFileList(workbookId).then((f) => alive && setFiles(f), () => {});
    return () => { alive = false; };
  }, [workbookId]);

  // with nothing asked for, the first file
  const scope: DatasetScope | null = picked ?? (files?.files[0] ? { file: files.files[0].file } : null);
  const columns = useMemo(() => {
    const out = (info.groups ?? []).filter((g) => shown.has(g.key)).flatMap((g) => g.columns);
    for (const f of filters) {
      const c = f.split(":")[0];
      if (!out.includes(c) && col.has(c)) out.push(c);
    }
    const order = new Map(info.columns.map((c, i) => [c.name, i]));
    return out.sort((a, z) => (order.get(a) ?? 0) - (order.get(z) ?? 0));
  }, [info.groups, info.columns, shown, filters, col]);
  const query: DatasetScope | null = scope ? { ...scope, filters } : null;
  const key = JSON.stringify([workbookId, query, columns, offset]);

  useEffect(() => {
    if (!query) return;
    let alive = true;
    api.datasetRows(workbookId, query, columns, offset, PAGE).then(
      (data) => alive && setPage({ key, data }),
      (e: Error) => alive && setPage({ key, error: e.message }));
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `key` stands for query, columns and offset
  }, [key]);

  const loading = !page || page.key !== key;
  const data = page?.data;
  const pickValue = (r: DatasetRows["rows"][number], i: number) => {
    const name = (data?.columns ?? columns)[i];
    const c = col.get(name);
    if (!canEdit || !c) return;
    setEditing({ file: r.file, line: r.line, column: name, index: c.index, current: r.values[i] });
    setValue(r.values[i] === null ? "" : String(r.values[i])); setReason(""); setEditError(null); setProposed(null);
  };
  async function propose() {
    if (!editing || !projectId) return;
    const v = value.trim();
    if (v !== "" && !Number.isFinite(Number(v))) { setEditError(e.notNumber); return; }
    if (!reason.trim()) { setEditError(e.needReason); return; }
    setBusy(true); setEditError(null);
    try {
      const rec = await api.propose(projectId, { workbook: workbookId, reason: reason.trim(), by: by(),
        edits: { [datasetAddress(editing.file, editing.index, editing.line)]: v } });
      setProposed(rec.ref); setEditing(null);
    } catch (err) {
      setEditError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const manyFiles = !!scope && !scope.file && !(scope.layers?.length === 1);
  // another file than the answer read: the filters stay, the banner no longer says the rows are the answer's
  const pick = (s: DatasetScope) => { setPicked(s); setOffset(0); setFromAnswer(false); };
  const isPicked = (f: DatasetFiles["files"][number]) =>
    !!scope && (scope.file === f.file || (!scope.file && scope.layers?.length === 1 && scope.layers[0] === f.layer
      && (scope.part == null || scope.part === f.part)));
  const visible = (files?.files ?? []).filter((f) => {
    const q = search.trim().toLowerCase();
    return !q || f.file.toLowerCase().includes(q) || (/^\d+$/.test(q) && f.layer === Number(q));
  });

  return (
    <div className="mt-5">
      {(fromAnswer || filters.length > 0) && (
        <div className="mb-3 rounded-lg border border-blue-400/20 bg-blue-500/[0.07] px-3 py-2 text-sm text-blue-50">
          <div className="flex flex-wrap items-center gap-2">
            {fromAnswer && <span className="flex items-center gap-1.5 text-blue-200"><ArrowUpRight className="size-4" />{b.fromAnswer}</span>}
            {fromAnswer && scope && (
              <span className="rounded-md border border-blue-300/30 px-2 py-0.5 text-xs">{scopeText(scope, t.dataset.scope)}</span>
            )}
            {filters.map((f) => (
              <span key={f} className="flex items-center gap-1 rounded-md border border-blue-300/30 px-2 py-0.5 text-xs">
                {filterText(f, labelOf)}
                <button onClick={() => { setFilters((fs) => fs.filter((x) => x !== f)); setOffset(0); }}
                  aria-label={b.removeFilter} title={b.removeFilter} className="text-blue-200/70 hover:text-white">
                  <X className="size-3" />
                </button>
              </span>
            ))}
            <button onClick={() => { setFilters([]); setFromAnswer(false); setOffset(0); }}
              className="ml-auto rounded-md px-2 py-0.5 text-xs text-blue-200 hover:bg-white/[0.06]">{b.clear}</button>
          </div>
          {fromAnswer && request && !request.complete && (
            <p className="mt-1.5 flex items-start gap-1.5 text-xs text-amber-200"><Info className="mt-0.5 size-3.5 shrink-0" />{b.incomplete}</p>
          )}
        </div>
      )}

      <div className="grid gap-3 md:grid-cols-[13rem_minmax(0,1fr)]">
        {/* the files */}
        <aside className="rounded-lg border border-white/[0.07] bg-white/[0.02] p-2">
          <label className="mb-2 flex items-center gap-1.5 rounded-md bg-white/[0.04] px-2 py-1.5 text-sm">
            <Search className="size-3.5 shrink-0 text-zinc-500" />
            <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder={b.searchFiles}
              className="w-full min-w-0 bg-transparent text-xs outline-none placeholder:text-zinc-600" />
          </label>
          <p title={files?.zero_column ? `0: ${files.zero_column}` : undefined}
            className="flex justify-between whitespace-nowrap px-1.5 pb-1 text-[11px] text-zinc-500">
            <span>{b.files}</span><span className="truncate pl-2">{b.filesHint(!!files?.zero_column)}</span>
          </p>
          <ul className="max-h-[60vh] overflow-y-auto">
            {visible.map((f) => (
              <li key={f.file}>
                <button onClick={() => pick({ file: f.file })} title={f.file}
                  className={`flex w-full items-center justify-between gap-2 rounded-md px-1.5 py-1 text-left text-xs ${isPicked(f) ? "bg-blue-500/15 text-blue-100" : "text-zinc-300 hover:bg-white/[0.05]"}`}>
                  <span className="truncate">{f.file.split("/").pop()}</span>
                  <span className="shrink-0 tabular-nums text-zinc-500">{f.rows.toLocaleString(t.locale)}{f.zeros !== null && ` · ${f.zeros}%`}</span>
                </button>
              </li>
            ))}
          </ul>
        </aside>

        <div className="min-w-0">
          {/* which columns */}
          <div className="mb-2 flex flex-wrap items-center gap-1.5 text-xs">
            <span className="text-zinc-500">{b.showColumns}</span>
            {(info.groups ?? []).map((g) => {
              const on = shown.has(g.key);
              return (
                <button key={g.key} aria-pressed={on}
                  onClick={() => setShown((s) => { const n = new Set(s); if (on) n.delete(g.key); else n.add(g.key); return n; })}
                  className={`rounded-md border px-2 py-0.5 ${on ? "border-cyan-300/40 bg-cyan-400/10 text-cyan-100" : "border-white/10 text-zinc-400 hover:bg-white/[0.05]"}`}>
                  {g.label ?? b.plainGroup} <span className="text-zinc-500">{g.columns.length}</span>
                </button>
              );
            })}
          </div>

          <div className="relative max-h-[60vh] overflow-auto rounded-lg border border-white/[0.07]">
            {loading && (
              <div className="absolute inset-0 z-10 grid place-items-center bg-zinc-950/40 text-xs text-zinc-300">
                <span className="flex items-center gap-2"><Loader2 className="size-4 animate-spin" />{b.loading}</span>
              </div>
            )}
            <table className="w-full text-xs">
              <thead className="sticky top-0 z-[5] bg-zinc-900 text-zinc-400">
                <tr className="align-bottom">
                  {manyFiles && <th className="px-2 py-1.5 text-left font-medium">{b.file}</th>}
                  <th className="px-2 py-1.5 text-right font-medium">{b.line}</th>
                  <th className="px-2 py-1.5 text-right font-medium">{b.layer}</th>
                  {(data?.columns ?? columns).map((c) => {
                    const info2 = col.get(c);
                    const suffix = columnSuffix(c, info2?.label);
                    const unit = info2?.unit && !["N/A", "NA", "-"].includes(info2.unit) ? info2.unit : "";
                    return (
                      <th key={c} title={`${c}${info2?.definition ? ` — ${info2.definition}` : ""}`} className="max-w-[9rem] px-2 py-1.5 text-right font-medium">
                        <span className="block text-zinc-300">{info2?.label ?? c}</span>
                        {(unit || suffix) && <span className="block font-normal text-zinc-500">{[unit, suffix].filter(Boolean).join(" · ")}</span>}
                      </th>
                    );
                  })}
                </tr>
              </thead>
              <tbody className="tabular-nums">
                {data?.rows.map((r) => (
                  <tr key={`${r.file}:${r.line}`} title={r.kept ? undefined : b.excluded}
                    className={`border-t border-white/[0.05] ${r.kept ? "text-zinc-200" : "text-zinc-500 line-through decoration-zinc-500/70"}`}>
                    {manyFiles && <td className="px-2 py-1 text-left">{r.file.split("/").pop()}</td>}
                    <td className="px-2 py-1 text-right text-zinc-500">{r.line.toLocaleString(t.locale)}</td>
                    <td className="px-2 py-1 text-right text-zinc-500">{r.layer}</td>
                    {r.values.map((v, i) => {
                      const picked = editing?.file === r.file && editing.line === r.line && editing.column === (data?.columns ?? columns)[i];
                      return (
                        <td key={i} title={canEdit ? e.hint : v === null ? b.empty : undefined} onClick={() => pickValue(r, i)}
                          className={`px-2 py-1 text-right ${v === null || v === 0 ? "text-zinc-500" : ""} ${canEdit ? "cursor-pointer hover:bg-blue-500/10" : ""} ${picked ? "bg-blue-500/20 ring-1 ring-inset ring-blue-400/60" : ""}`}>
                          {v === null ? "—" : fmt(v, t.locale)}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
            {data && !data.rows.length && <p className="p-4 text-center text-sm text-zinc-500">{b.noRows}</p>}
            {page?.error && page.key === key && <p role="alert" className="p-3 text-sm text-rose-300">{page.error}</p>}
          </div>

          {editing && (
            <div className="mt-2 rounded-lg border border-blue-400/25 bg-blue-500/[0.06] p-3 text-sm">
              <p className="flex flex-wrap items-center gap-2 font-medium text-zinc-100">
                <Pencil className="size-4 text-blue-300" />{e.title}：
                <span>{t.dataset.cell(editing.file.split("/").pop() ?? editing.file, editing.line,
                  col.get(editing.column)?.label ?? editing.column)}</span>
                <span className="font-mono text-xs text-zinc-500">{datasetAddress(editing.file, editing.index, editing.line)}</span>
              </p>
              <div className="mt-2 grid gap-2 md:grid-cols-[auto_9rem_minmax(0,1fr)_auto] md:items-end">
                <span className="text-xs text-zinc-400">{e.current}<b className="ml-2 font-mono text-sm text-zinc-100">{editing.current === null ? "—" : fmt(editing.current, t.locale)}</b></span>
                <label className="text-xs text-zinc-400">{e.value}
                  <input autoFocus value={value} onChange={(ev) => setValue(ev.target.value)} inputMode="decimal"
                    className="mt-1 w-full rounded-md bg-white/[0.06] px-2 py-1.5 font-mono text-sm text-zinc-100 outline-none focus:ring-1 focus:ring-blue-400/60" />
                </label>
                <label className="text-xs text-zinc-400">{e.reason}
                  <input value={reason} onChange={(ev) => setReason(ev.target.value)} placeholder={e.reasonPlaceholder}
                    className="mt-1 w-full rounded-md bg-white/[0.06] px-2 py-1.5 text-sm text-zinc-100 outline-none placeholder:text-zinc-600 focus:ring-1 focus:ring-blue-400/60" />
                </label>
                <span className="flex gap-2">
                  <button onClick={propose} disabled={busy}
                    className="flex items-center gap-1.5 rounded-md bg-blue-600 px-3 py-1.5 text-sm font-medium text-snow hover:bg-blue-500 disabled:opacity-60">
                    {busy ? <Loader2 className="size-4 animate-spin" /> : <Check className="size-4" />}{e.propose}
                  </button>
                  <button onClick={() => setEditing(null)} className="rounded-md px-3 py-1.5 text-sm text-zinc-300 hover:bg-white/[0.06]">{e.cancel}</button>
                </span>
              </div>
              {editError && <p role="alert" className="mt-2 text-xs text-rose-300">{editError}</p>}
              <p className="mt-2 text-xs text-zinc-500">{e.how}</p>
            </div>
          )}
          {proposed && (
            <p className="mt-2 flex flex-wrap items-center gap-2 rounded-lg border border-emerald-400/20 bg-emerald-500/[0.07] px-3 py-2 text-sm text-emerald-100">
              <Check className="size-4" />{e.proposed(proposed)}
              {onOpenRecord && (
                <button onClick={() => onOpenRecord(proposed)} className="ml-auto flex items-center gap-1 rounded-md border border-emerald-300/30 px-2 py-0.5 text-xs hover:bg-emerald-400/10">
                  <History className="size-3.5" />{e.review}
                </button>
              )}
            </p>
          )}
          {!canEdit && projectId && <p className="mt-2 text-xs text-zinc-500">{e.notLatest}</p>}

          {data && data.total > 0 && (
            <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-zinc-400">
              <span>{b.page(data.offset + 1, Math.min(data.offset + data.rows.length, data.total), data.total)}</span>
              {filters.length > 0 && <span>{b.kept(data.kept, data.total - data.kept)}</span>}
              <span className="ml-auto flex items-center gap-1.5">
                <button disabled={offset === 0} onClick={() => setOffset((o) => Math.max(0, o - PAGE))}
                  className="flex items-center gap-1 rounded-md border border-white/10 px-2 py-1 hover:bg-white/[0.05] disabled:opacity-40">
                  <ChevronLeft className="size-3.5" />{b.prev}
                </button>
                <button disabled={offset + PAGE >= data.total} onClick={() => setOffset((o) => o + PAGE)}
                  className="flex items-center gap-1 rounded-md border border-white/10 px-2 py-1 hover:bg-white/[0.05] disabled:opacity-40">
                  {b.next}<ChevronRight className="size-3.5" />
                </button>
                {query && (
                  <a href={api.datasetRowsCsvUrl(workbookId, query)} download
                    className="flex items-center gap-1 rounded-md border border-white/10 px-2 py-1 text-zinc-200 hover:bg-white/[0.05]">
                    <Download className="size-3.5" />{b.download}
                  </a>
                )}
              </span>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
