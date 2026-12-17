"use client";

import { AlertTriangle, Loader2, MessageSquareText, Network, PencilRuler, RefreshCw, Table2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  api, colName, sheetOf, type CellDetail, type SheetCell, type SheetData, type Summary, type TableInfo, type TableSpec,
} from "@/lib/api";
import { apiErrorText, specToInfo, TableEditor, toSpec, type Box } from "@/components/TableEditor";
import {
  buildLook, cellCss, edgesOf, fontFamily, HEADER_PX, rangeOf, ROWHEAD_PX, type Look, type ValueKind,
} from "@/lib/excelLook";
import { kindTitle, useI18n } from "@/lib/i18n";
import { formatExcel } from "@/lib/numfmt";
import { TechnicalDetail, type ResolveTarget } from "@/components/ResolveDialog";

const MAX_ROWS = 400;
const MAX_COLS = 52;
// Table colors: kept apart from the severity colors (red, amber), inputs (blue), outputs (green) and the selection.
const TABLE_COLORS = ["#9085e9", "#d55181", "#2bb3a3", "#7c93c9", "#9bbf3b", "#c084fc"];
const tableColor = (t: { table_id: number }) => TABLE_COLORS[(t.table_id - 1) % TABLE_COLORS.length];
const SEV_RING = { high: "#d03b3b", medium: "#fab219" } as const;

type Mode = "structure" | "roles" | "excel";
const ERROR = /^#(NULL!|DIV\/0!|VALUE!|REF!|NAME\?|NUM!|N\/A|SPILL!|CALC!|GETTING_DATA)$/;
type Part = "hdr" | "body" | "tot";
type Slot = { t: TableInfo; part: Part; top: boolean; bottom: boolean; left: boolean; right: boolean };

const tableTop = (t: TableInfo) => t.header_top || t.header_row || t.row_start;
const tableBottom = (t: TableInfo) => t.total_row || t.row_end;
const rangeA1 = (t: TableInfo) => `${colName(t.col_start)}${tableTop(t)}:${colName(t.col_end)}${tableBottom(t)}`;
// A formula's value: the one Excel saved, else the one SheetTwin computes (a file another program wrote has none).
const shown = (c: SheetCell) => (c.vtype === "formula" ? c.cached ?? c.computed : c.value);
const hasValue = (c: SheetCell) => shown(c) !== null && shown(c) !== undefined;

function fmt(v: unknown, nf?: string | null) {
  if (v === null || v === undefined) return "";
  if (typeof v === "number") {
    if (nf && nf.includes("%")) return `${(v * 100).toFixed((nf.split(".")[1] || "").replace(/[^0]/g, "").length)}%`;
    return Number.isInteger(v) ? v.toLocaleString() : (+v.toFixed(4)).toLocaleString(undefined, { maximumFractionDigits: 4 });
  }
  if (typeof v === "boolean") return v ? "TRUE" : "FALSE";
  return String(v);
}

function cellIdFor(sheet: string, row: number, col: number) {
  const s = /^[A-Za-z_][A-Za-z0-9_.]*$/.test(sheet) ? sheet : `'${sheet.replace(/'/g, "''")}'`;
  return `${s}!${colName(col)}${row}`;
}

type Props = {
  workbookId: string | null;
  summary: Summary | null;
  focusCell: string | null;
  onTraceGraph: (cell: string) => void;
  onAsk: (cell: string) => void;
  onReparsed: () => void;
  onResolve: (target: ResolveTarget) => void;
};

export function StructureView({ workbookId, summary, focusCell, onTraceGraph, onAsk, onReparsed, onResolve }: Props) {
  const { t } = useI18n();
  const [picked, setSheet] = useState<string | null>(focusCell ? sheetOf(focusCell) : null);
  const [data, setData] = useState<{ key: string; sheet: SheetData } | null>(null);
  const [mode, setMode] = useState<Mode>("structure");
  const [showFormulas, setShowFormulas] = useState(false);
  const [selected, setSelected] = useState<string | null>(focusCell);
  const [fetched, setFetched] = useState<{ id: string; detail: CellDetail } | null>(null);
  const [focusTable, setFocusTable] = useState<number | null>(null);
  const [reparsing, setReparsing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const gridRef = useRef<HTMLDivElement>(null);
  // Fixing tables: a draft of the sheet's tables, and a range dragged across the grid.
  const [draft, setDraft] = useState<TableSpec[] | null>(null);
  const [sel, setSel] = useState<Box | null>(null);
  const [saving, setSaving] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);
  const dragging = useRef<{ r: number; c: number } | null>(null);
  useEffect(() => {
    const up = () => { dragging.current = null; };
    window.addEventListener("mouseup", up);
    return () => window.removeEventListener("mouseup", up);
  }, []);
  const editing = draft !== null;

  // A cell to open from elsewhere (query results, links): switch to its sheet and select it.
  const [lastFocus, setLastFocus] = useState(focusCell);
  if (focusCell !== lastFocus) {
    setLastFocus(focusCell);
    if (focusCell) { setSheet(sheetOf(focusCell)); setSelected(focusCell); setFocusTable(null); }
  }
  const sheets = summary?.sheets ?? [];
  const sheet = picked && sheets.includes(picked) ? picked : sheets[0] ?? null;

  const key = workbookId && sheet ? `${workbookId}|${sheet}` : null;
  useEffect(() => {
    if (!workbookId || !sheet) return;
    let live = true;
    const k = `${workbookId}|${sheet}`;
    api.sheet(workbookId, sheet).then(
      (d) => { if (live) { setData({ key: k, sheet: d }); setError(null); } },
      (e) => live && setError((e as Error).message),
    );
    return () => { live = false; };
  }, [workbookId, sheet, summary]);
  const sd = data && data.key === key ? data.sheet : null;

  useEffect(() => {
    if (!workbookId || !selected) return;
    let live = true;
    api.cell(workbookId, selected).then((d) => live && setFetched({ id: selected, detail: d }), () => {});
    return () => { live = false; };
  }, [workbookId, selected]);
  const detail = fetched && fetched.id === selected ? fetched.detail : null;

  // Keep the selected cell or focused table in view once the grid is drawn.
  useEffect(() => {
    if (!sd || !gridRef.current) return;
    const target = selected
      ? gridRef.current.querySelector(`[data-id="${CSS.escape(selected)}"]`) ?? gridRef.current.querySelector("[data-sel]")
      : focusTable != null ? gridRef.current.querySelector(`[data-t0="${focusTable}"]`) : null;
    target?.scrollIntoView({ block: "center", inline: "nearest" });
  }, [sd, selected, focusTable]);

  // While fixing tables, the grid shows the draft (and the Excel Tables, which cannot be changed) instead.
  const shownTables = useMemo(() => {
    if (!sd || !draft || !sheet) return sd?.tables;
    const declared = sd.tables.filter((x) => x.source === "listobject");
    const drafts = draft.map((d, i) => specToInfo(d, declared.length + i + 1, sheet)).filter((x): x is TableInfo => !!x);
    return [...declared, ...drafts];
  }, [sd, draft, sheet]);
  // Large sheets are drawn in a window of MAX_ROWS × MAX_COLS; it moves so a cell opened from elsewhere is in it.
  const anchor = useMemo(() => (selected && sheet && sheetOf(selected) === sheet ? posOf(selected) : null), [selected, sheet]);
  const grid = useMemo(() => (sd && shownTables ? buildGrid(sd, shownTables, anchor) : null), [sd, shownTables, anchor]);
  // The workbook's own formatting (Excel mode): what is drawn, and where frozen rows and columns stay.
  const look = useMemo(() => (sd?.format ? buildLook(sd.format) : null), [sd]);
  const excel = mode === "excel" && !!look && !editing;
  const view: Mode = excel ? "excel" : mode === "excel" ? "structure" : mode; // Excel mode needs formatting to draw
  const frame = useMemo(() => (grid ? frameOf(grid, excel ? look : null) : null), [grid, excel, look]);

  if (!workbookId || !summary) {
    return <div className="grid flex-1 place-items-center text-sm text-zinc-500">{t.sheets.empty}</div>;
  }

  async function reparse() {
    if (!workbookId) return;
    setReparsing(true);
    try { await api.rebuild(workbookId); onReparsed(); } finally { setReparsing(false); }
  }

  function startEditing() {
    if (!sd) return;
    setDraft(sd.tables.filter((x) => x.source !== "listobject").map(toSpec));
    setMode("structure"); setSel(null); setSelected(null); setFocusTable(null); setEditError(null);
  }
  const stopEditing = () => { setDraft(null); setSel(null); setEditError(null); };
  async function saveTables() {
    if (!workbookId || !sheet || !draft) return;
    setSaving(true); setEditError(null);
    try { await api.setUserTables(workbookId, sheet, draft); stopEditing(); onReparsed(); }
    catch (e) { setEditError(apiErrorText(t, e, draft)); }
    finally { setSaving(false); }
  }
  async function resetTables() {
    if (!workbookId || !sheet) return;
    setSaving(true);
    try { await api.resetUserTables(workbookId, sheet); stopEditing(); onReparsed(); }
    catch (e) { setEditError((e as Error).message); }
    finally { setSaving(false); }
  }
  const dragStart = (r: number, c: number) => { dragging.current = { r, c }; setSel({ r1: r, c1: c, r2: r, c2: c }); };
  const dragOver = (r: number, c: number) => {
    const o = dragging.current;
    if (o) setSel({ r1: Math.min(o.r, r), c1: Math.min(o.c, c), r2: Math.max(o.r, r), c2: Math.max(o.c, c) });
  };
  const edited = !!(sheet && summary.user_tables?.[sheet]);

  const selectTable = (id: number) => { setSelected(null); setFocusTable(id); };
  const selectCell = (id: string) => { setFocusTable(null); setSelected(id); };
  const direct = new Set(detail?.precedents.filter((p) => p.depth === 1).map((p) => p.cell_id) ?? []);
  const group = detail?.group && detail.group.n_cells > 1 ? detail.group.group_id : null;
  const focused = sd?.tables.find((x) => x.table_id === focusTable) ?? null;

  return (
    <div className="flex min-h-0 flex-1 gap-4 p-4 md:px-8 md:py-6">
      <section className="flex min-w-0 flex-1 flex-col">
        {summary.stale && (
          <div className="mb-3 flex items-center gap-3 rounded-md border border-amber-400/20 bg-amber-500/10 px-4 py-2.5 text-sm text-amber-100">
            <AlertTriangle className="size-4 shrink-0" />
            <span className="flex-1">{t.sheets.stale}</span>
            <button onClick={reparse} disabled={reparsing}
              className="flex items-center gap-1.5 rounded-lg bg-amber-400/15 px-3 py-1 text-amber-50 ring-1 ring-amber-300/30 hover:bg-amber-400/25 disabled:opacity-60">
              {reparsing ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}
              {reparsing ? t.sheets.reparsing : t.sheets.reparse}
            </button>
          </div>
        )}

        <div className="mb-3 flex flex-wrap items-center gap-2">
          <div className="flex flex-wrap gap-1">
            {sheets.map((s) => (
              <button key={s} onClick={() => { setSheet(s); setSelected(null); setFocusTable(null); stopEditing(); }}
                className={`rounded-lg px-3 py-1 text-sm transition ${s === sheet ? "bg-blue-500/25 text-white ring-1 ring-blue-400/40" : "text-zinc-400 hover:bg-white/5 hover:text-zinc-200"}`}>
                {s}
              </button>
            ))}
          </div>
          <button onClick={editing ? stopEditing : startEditing} disabled={!sd} title={t.sheets.edit.startHint}
            className={`ml-auto flex items-center gap-1.5 rounded-lg px-2.5 py-1 text-xs ring-1 transition ${editing ? "bg-blue-500/25 text-white ring-blue-400/40" : "text-zinc-300 ring-white/10 hover:bg-white/5"}`}>
            <PencilRuler className="size-3.5" />{t.sheets.edit.start}
          </button>
          <label className="flex items-center gap-1.5 text-xs text-zinc-400">
            <input type="checkbox" checked={showFormulas} onChange={(e) => setShowFormulas(e.target.checked)} className="accent-blue-500" />
            {t.sheets.formulas}
          </label>
          <div className="flex rounded-md border border-white/10 bg-white/[0.03] p-0.5">
            {(["structure", "roles", "excel"] as const).map((m) => {
              const off = m === "excel" && (!sd?.format || editing); // a result parsed before SheetIR kept formatting
              return (
                <button key={m} onClick={() => setMode(m)} disabled={off}
                  title={m === "structure" ? t.sheets.structureHint : m === "roles" ? t.sheets.rolesHint : sd && !sd.format ? t.sheets.excelStale : t.sheets.excelHint}
                  className={`rounded-lg px-3 py-1 text-xs transition disabled:cursor-not-allowed disabled:opacity-40 ${view === m ? "bg-white/10 text-white" : "text-zinc-400 enabled:hover:text-zinc-200"}`}>
                  {m === "structure" ? t.sheets.structure : m === "roles" ? t.sheets.roles : t.sheets.excel}
                </button>
              );
            })}
          </div>
        </div>

        <div className="mb-2 flex flex-wrap items-center gap-1.5 text-xs">
          {sd && (sd.tables.length ? (
            <>
              <span className="text-zinc-500">{t.sheets.tablesOnSheet}</span>
              {sd.tables.map((tb) => (
                <button key={tb.table_id} onClick={() => selectTable(tb.table_id)}
                  className={`flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 transition ${focusTable === tb.table_id ? "bg-white/10 text-white" : "border-white/10 text-zinc-300 hover:bg-white/5"}`}
                  style={focusTable === tb.table_id ? { borderColor: tableColor(tb) } : undefined}>
                  <span className="size-2 rounded-full" style={{ background: tableColor(tb) }} />
                  {tb.name}
                  <span className="text-zinc-500">{rangeA1(tb)} · {t.sheets.rows(tb.row_end - tb.row_start + 1)}</span>
                  {tb.source === "user" && <span className="rounded bg-blue-500/20 px-1 text-[11px] text-blue-200">{t.sheets.edit.edited}</span>}
                </button>
              ))}
            </>
          ) : <span className="text-zinc-500">{t.sheets.noTables}</span>)}
        </div>

        {excel ? <p className="mb-2 text-xs text-zinc-500">{t.sheets.excelLegend}</p> : <Legend mode={view} />}

        <div ref={gridRef} className={`sgrid min-h-0 flex-1 overflow-auto rounded-lg border bg-surface/90 ${excel ? "excel" : ""} ${editing ? "editing border-blue-400/40" : "border-white/[0.07]"}`}>
          {error && <p className="p-4 text-sm text-rose-300">{error}</p>}
          {!sd && !error && <div className="grid h-40 place-items-center"><Loader2 className="size-5 animate-spin text-zinc-500" /></div>}
          {sd && grid && frame && (
            <>
              <table style={excel && look ? { width: frame.width, fontFamily: fontFamily(look.font[0]), fontSize: `${look.font[1]}pt` } : undefined}>
                {excel && look && (
                  <colgroup>
                    <col style={{ width: ROWHEAD_PX }} />
                    {frame.cols.map((c) => <col key={c} style={{ width: look.colPx(c) }} />)}
                  </colgroup>
                )}
                <thead>
                  <tr>
                    <th />
                    {frame.cols.map((c) => <th key={c} style={frame.left.has(c) ? { left: frame.left.get(c), zIndex: 8 } : undefined}>{colName(c)}</th>)}
                  </tr>
                </thead>
                <tbody>
                  {frame.rows.map((r, ri) => {
                    return (
                      <tr key={r} style={excel && look ? { height: look.rowPx(r) } : undefined}>
                        <th className="rh" style={frame.top.has(r) ? { top: frame.top.get(r), zIndex: 6 } : undefined}>{r}</th>
                        {frame.cols.map((c, ci) => {
                          const cell = grid.byPos.get(`${r}:${c}`);
                          const slot = excel ? undefined : grid.tables.get(`${r}:${c}`);
                          const xl = excel && look ? excelCell(look, grid, frame, ri, ci, showFormulas) : undefined;
                          if (xl === null) return null; // inside a merged range, drawn by its top-left cell
                          return (
                            <GridCell key={c} r={r} c={c} cell={cell} slot={slot} mode={view} showFormulas={showFormulas} xl={xl}
                              editing={editing} inSel={!!sel && r >= sel.r1 && r <= sel.r2 && c >= sel.c1 && c <= sel.c2}
                              onDown={dragStart} onOver={dragOver}
                              severity={cell ? grid.issues.get(cell.cell_id) : undefined}
                              param={cell ? grid.params.get(cell.cell_id) : undefined}
                              selected={cell ? cell.cell_id === selected : !!anchor && anchor.row === r && anchor.col === c}
                              precedent={!!cell && direct.has(cell.cell_id)}
                              inGroup={!!cell && group != null && cell.group_id === group}
                              focused={!!slot && slot.t.table_id === focusTable}
                              onClick={cell ? () => selectCell(cell.cell_id) : undefined} />
                          );
                        })}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
              {grid.capped && <p className="px-3 py-2 text-xs text-zinc-500">{t.sheets.capped(`${colName(grid.c0)}${grid.r0}:${colName(grid.c0 + grid.nC - 1)}${grid.r0 + grid.nR - 1}`)}</p>}
            </>
          )}
        </div>
      </section>

      <aside className="hidden w-[380px] shrink-0 overflow-y-auto rounded-lg border border-white/[0.07] bg-surface/90 p-5 text-sm lg:block">
        {editing && sd && draft ? (
          <TableEditor sheet={sheet!} draft={draft} declared={sd.tables.filter((x) => x.source === "listobject")} selection={sel}
            edited={edited} saving={saving} error={editError}
            onChange={(d) => { setDraft(d); setEditError(null); }} onSave={saveTables} onCancel={stopEditing} onReset={resetTables} />
        ) : focused && sd ? (
          <TableInspector table={focused} sheet={sheet!} onCell={selectCell} />
        ) : detail && sd ? (
          <CellInspector detail={detail} sheet={sd} onCell={(id) => (sheetOf(id) === sheet ? selectCell(id) : (setSheet(sheetOf(id)), selectCell(id)))}
            onTraceGraph={onTraceGraph} onAsk={onAsk} onResolve={onResolve} />
        ) : (
          <p className="text-zinc-500">{t.sheets.inspectorHint}</p>
        )}
      </aside>
    </div>
  );
}

/** Row and column of a cell id such as `'My Sheet'!AB12`. */
function posOf(cellId: string): { row: number; col: number } | null {
  const m = /^([A-Za-z]+)(\d+)$/.exec(cellId.slice(cellId.lastIndexOf("!") + 1).replace(/\$/g, ""));
  if (!m) return null;
  const col = [...m[1].toUpperCase()].reduce((n, ch) => n * 26 + ch.charCodeAt(0) - 64, 0);
  return { row: +m[2], col };
}

/** First index of a window of `size` over 1..extent that contains `at` (centred on it when it has to move). */
function windowStart(extent: number, size: number, at?: number) {
  if (!at || at <= size || extent <= size) return 1;
  return Math.max(1, Math.min(at - Math.floor(size / 2), extent - size + 1));
}

function buildGrid(sd: SheetData, shownTables: TableInfo[], anchor: { row: number; col: number } | null) {
  const byPos = new Map(sd.cells.map((c) => [`${c.row}:${c.col}`, c]));
  const issues = new Map<string, "high" | "medium" | "low">();
  for (const i of sd.issues) if (!issues.has(i.cell_id) || i.severity === "high") issues.set(i.cell_id, i.severity);
  const params = new Map(sd.params.map((p) => [p.cell_id, p]));
  const tables = new Map<string, Slot>();
  for (const tb of shownTables) {
    const top = tableTop(tb), bottom = tableBottom(tb);
    for (let r = top; r <= bottom; r++) for (let c = tb.col_start; c <= tb.col_end; c++) {
      const part: Part = r <= (tb.header_row ?? 0) ? "hdr" : r === tb.total_row ? "tot" : "body";
      tables.set(`${r}:${c}`, { t: tb, part, top: r === top, bottom: r === bottom, left: c === tb.col_start, right: c === tb.col_end });
    }
  }
  // A loop, not Math.max(...spread): a big sheet has more cells than a call can take as arguments.
  let extentR = 1, extentC = 1;
  for (const c of sd.cells) { if (c.row > extentR) extentR = c.row; if (c.col > extentC) extentC = c.col; }
  for (const x of shownTables) { extentR = Math.max(extentR, tableBottom(x)); extentC = Math.max(extentC, x.col_end); }
  for (const ref of sd.format?.merges ?? []) { // a title merged across the sheet reaches past its one value
    const m = rangeOf(ref);
    if (m) { extentR = Math.max(extentR, m.r2); extentC = Math.max(extentC, m.c2); }
  }
  // An opened cell may be empty and past the last stored one; still draw it.
  if (anchor) { extentR = Math.max(extentR, anchor.row); extentC = Math.max(extentC, anchor.col); }
  const r0 = windowStart(extentR, MAX_ROWS, anchor?.row), c0 = windowStart(extentC, MAX_COLS, anchor?.col);
  return {
    byPos, issues, params, tables, r0, c0,
    nR: Math.min(extentR - r0 + 1, MAX_ROWS), nC: Math.min(extentC - c0 + 1, MAX_COLS),
    capped: extentR > MAX_ROWS || extentC > MAX_COLS,
  };
}

type Grid = ReturnType<typeof buildGrid>;
type Frame = ReturnType<typeof frameOf>;

/** The rows and columns drawn; in Excel mode without the hidden ones, with where frozen rows and columns stay (their
 * offsets from the top and left: kept in view only when the window starts at the top of the sheet). */
function frameOf(grid: Grid, look: Look | null) {
  const span = (from: number, n: number) => Array.from({ length: n }, (_, i) => from + i);
  const rows = span(grid.r0, grid.nR).filter((r) => !look?.hiddenRows.has(r));
  const cols = span(grid.c0, grid.nC).filter((c) => !look?.hiddenCols.has(c));
  const top = new Map<number, number>(), left = new Map<number, number>();
  if (!look) return { rows, cols, top, left, width: 0 };
  if (grid.r0 === 1) {
    let y = HEADER_PX;
    for (const r of rows) { if (r > look.freeze[0]) break; top.set(r, y); y += look.rowPx(r); }
  }
  if (grid.c0 === 1) {
    let x = ROWHEAD_PX;
    for (const c of cols) { if (c > look.freeze[1]) break; left.set(c, x); x += look.colPx(c); }
  }
  return { rows, cols, top, left, width: cols.reduce((n, c) => n + look.colPx(c), ROWHEAD_PX) };
}

/** A cell drawn as Excel draws it. */
type XlCell = { css: React.CSSProperties; text: string; rowSpan: number; colSpan: number; spill?: number; formula: boolean };

/** The cell at the `ri`-th drawn row and `ci`-th drawn column in Excel mode: its text under its number format, its
 * style and edges, its span when it starts a merged range, and how far its text runs on over the empty cells to its
 * right. null for a cell inside a merged range, which its top-left cell covers. */
function excelCell(look: Look, grid: Grid, frame: Frame, ri: number, ci: number, showFormulas: boolean): XlCell | null {
  const { rows, cols } = frame;
  const r = rows[ri], c = cols[ci], key = `${r}:${c}`;
  const owner = look.covered.get(key);
  if (owner) {
    const [ar, ac] = owner.split(":").map(Number);
    if (rows.includes(ar) && cols.includes(ac)) return null;
  }
  const merged = look.anchors.get(key);
  let rs = 1, cs = 1;
  if (merged) {
    while (ri + rs < rows.length && rows[ri + rs] <= merged.r2) rs++;
    while (ci + cs < cols.length && cols[ci + cs] <= merged.c2) cs++;
  }
  const cell = grid.byPos.get(key);
  const v = cell ? shown(cell) : undefined;
  const formula = !!cell && cell.vtype === "formula" && (showFormulas || !hasValue(cell));
  const out = formula ? { text: cell!.formula ?? "", color: undefined } : formatExcel(v, cell?.number_format, cell?.vtype);
  const kind: ValueKind = formula ? "text"
    : typeof v === "number" || cell?.vtype === "date" || (typeof v === "string" && cell?.vtype === "formula" && /^\d{4}-\d{2}-\d{2}/.test(v)) ? "number"
    : typeof v === "boolean" || (typeof v === "string" && ERROR.test(v)) ? "center" : "text";
  const style = look.style(r, c);
  const edges = edgesOf(look, r, c, merged?.r2 ?? r, merged?.c2 ?? c, cols[ci + cs], rows[ri + rs], ri === 0, ci === 0);
  const css = cellCss(look, style, edges, kind, out.color);
  const t = frame.top.get(r), l = frame.left.get(c);
  // Layers, bottom up: cells; text running on (1); frozen cells (2), their text running on (3); the frozen corner
  // (4); row numbers (5, frozen 6); column letters (7, frozen 8); the top-left corner (9). globals.css has the headers.
  if (t !== undefined || l !== undefined) {
    Object.assign(css, { position: "sticky", top: t, left: l, zIndex: t !== undefined && l !== undefined ? 4 : 2 });
    css.background ??= "#fff";
  }
  // Text runs on over empty cells to its right, as far as the next cell with a value (Excel clips it there).
  // "Center across selection" (centerContinuous) centers it over the empty cells after it that are set the same way.
  let spill: number | undefined;
  const across = style?.h === "centerContinuous";
  if (kind === "text" && !formula && out.text && !style?.wrap && (css.textAlign === "left" || across) && !merged) {
    const empty = (cc: number) => {
      const next = grid.byPos.get(`${r}:${cc}`);
      // a formula stops it even when its result is empty text, as in Excel
      return (!next || (!hasValue(next) && next.vtype !== "formula")) && !look.covered.has(`${r}:${cc}`) && !look.anchors.has(`${r}:${cc}`)
        && (!across || look.style(r, cc)?.h === "centerContinuous");
    };
    let w = look.colPx(c), k = ci + 1;
    while (k < cols.length && k < ci + (across ? 64 : 16) && empty(cols[k]) && frame.left.has(cols[k]) === frame.left.has(c)) { w += look.colPx(cols[k]); k++; }
    if (k > ci + 1) spill = w - 6;
  }
  return { css, text: out.text, rowSpan: rs, colSpan: cs, spill, formula };
}

type CellProps = {
  r: number; c: number; editing: boolean; inSel: boolean; xl?: XlCell;
  onDown: (r: number, c: number) => void; onOver: (r: number, c: number) => void;
  cell?: SheetCell; slot?: Slot; mode: Mode; showFormulas: boolean; severity?: "high" | "medium" | "low";
  param?: SheetData["params"][number]; selected: boolean; precedent: boolean; inGroup: boolean; focused: boolean;
  onClick?: () => void;
};

function GridCell({ r, c, editing, inSel, xl, onDown, onOver, cell, slot, mode, showFormulas, severity, param, selected, precedent, inGroup, focused, onClick }: CellProps) {
  if (xl) return <ExcelGridCell {...{ xl, cell, severity, selected, precedent, inGroup, inSel, onClick: editing ? undefined : onClick }} />;
  const cls: string[] = [];
  const shadows: string[] = [];
  const style: React.CSSProperties & Record<string, string> = {};
  if (slot) {
    style["--tc"] = tableColor(slot.t);
    const w = focused ? 3 : 2;
    if (slot.top) shadows.push(`inset 0 ${w}px 0 var(--tc)`);
    if (slot.bottom) shadows.push(`inset 0 -${w}px 0 var(--tc)`);
    if (slot.left) shadows.push(`inset ${w}px 0 0 var(--tc)`);
    if (slot.right) shadows.push(`inset -${w}px 0 0 var(--tc)`);
    if (mode === "structure") {
      cls.push(`s-${slot.part}`);
      if (slot.part === "body" && slot.t.key_col === cell?.col) cls.push("s-key");
    } else if (slot.part === "hdr") cls.push("s-key");
  }
  if (cell) {
    if (mode === "roles") cls.push(`r-${cell.role}`);
    else if (!slot) cls.push(param ? "r-input" : cell.role === "output" || cell.role === "label" || cell.role === "orphan" ? `r-${cell.role}` : "");
    if (typeof shown(cell) === "number") cls.push("num");
    if (severity === "high" || severity === "medium") shadows.push(`inset 0 0 0 2px ${SEV_RING[severity]}`);
  }
  if (selected) cls.push("sel");
  if (precedent) cls.push("prec");
  if (inGroup) cls.push("grp");
  if (shadows.length) style.boxShadow = shadows.join(",");
  if (inSel) cls.push("insel");
  const mouse = editing
    ? { onMouseDown: (e: React.MouseEvent) => { e.preventDefault(); onDown(r, c); }, onMouseEnter: () => onOver(r, c) }
    : {};
  if (!cell) return <td className={cls.join(" ")} style={style} data-sel={selected || undefined} {...mouse} />;

  const formulaShown = cell.vtype === "formula" && (showFormulas || !hasValue(cell));
  if (formulaShown) cls.push("f");
  return (
    <td className={cls.join(" ")} style={style} data-id={cell.cell_id}
      data-t0={slot && slot.top && slot.left ? slot.t.table_id : undefined}
      title={cell.semantic || (param ? `params.${param.name}` : cell.a1)} onClick={editing ? undefined : onClick} {...mouse}>
      {formulaShown ? (showFormulas ? cell.formula : `ƒ ${cell.formula?.slice(1)}`) : fmt(shown(cell), cell.number_format)}
    </td>
  );
}

/** A cell in Excel mode: the workbook's own look, with SheetTwin's marks (issue ring, selection, the selected cell's
 * inputs and calculation) drawn over it. */
function ExcelGridCell({ xl, cell, severity, selected, precedent, inGroup, inSel, onClick }: {
  xl: XlCell; cell?: SheetCell; severity?: "high" | "medium" | "low"; selected: boolean; precedent: boolean; inGroup: boolean;
  inSel: boolean; onClick?: () => void;
}) {
  const cls = [selected && "sel", precedent && "prec", inGroup && "grp", inSel && "insel", xl.formula && "f"].filter(Boolean).join(" ");
  const style: React.CSSProperties = { ...xl.css };
  if (severity === "high" || severity === "medium") style.boxShadow = `inset 0 0 0 2px ${SEV_RING[severity]}`;
  if (xl.spill) { style.overflow = "visible"; style.zIndex = style.zIndex === undefined ? 1 : style.zIndex === 2 ? 3 : style.zIndex; }
  return (
    <td className={cls || undefined} style={style} rowSpan={xl.rowSpan > 1 ? xl.rowSpan : undefined} colSpan={xl.colSpan > 1 ? xl.colSpan : undefined}
      data-id={cell?.cell_id} data-sel={(!cell && selected) || undefined} title={cell ? cell.semantic || cell.a1 : undefined} onClick={onClick}>
      {xl.spill ? <div style={{ width: xl.spill, overflow: "hidden", whiteSpace: "nowrap" }}>{xl.text}</div> : xl.text}
    </td>
  );
}

function Legend({ mode }: { mode: Mode }) {
  const { t } = useI18n();
  const l = t.sheets.legend;
  const items: [string, string][] = mode === "structure"
    ? [["s-hdr", l.header], ["s-body", l.body], ["s-tot", l.total], ["r-input", l.param], ["r-output", l.output], ["iss", l.issue], ["grp", l.group]]
    : [["r-input", l.input], ["r-derived", l.derived], ["r-output", l.output], ["r-orphan", l.orphan], ["iss", l.issue], ["grp", l.group], ["prec", l.prec]];
  return (
    <div className="sgrid-legend mb-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-zinc-500" style={{ "--tc": TABLE_COLORS[0] } as React.CSSProperties}>
      {items.map(([k, label]) => <span key={k} className="flex items-center gap-1.5"><i className={k} />{label}</span>)}
    </div>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="mt-5">
      <h4 className="mb-2 text-[11px] font-medium uppercase tracking-wider text-zinc-500">{title}</h4>
      {children}
    </div>
  );
}

function CellLink({ id, onCell, children }: { id: string; onCell: (id: string) => void; children?: React.ReactNode }) {
  return <button onClick={() => onCell(id)} className="font-mono text-[12.5px] text-blue-300 hover:text-blue-200 hover:underline">{children ?? id}</button>;
}

function whereText(t: ReturnType<typeof useI18n>["t"], c: SheetCell, sd: SheetData) {
  const w = t.sheets.where;
  const p = sd.params.find((x) => x.cell_id === c.cell_id);
  if (p) return w.param(p.name, p.unit, p.label);
  const tb = c.table_id != null ? sd.tables.find((x) => x.table_id === c.table_id) : undefined;
  if (!tb) return c.role === "output" ? w.output : c.role === "label" ? w.label : c.role === "orphan" ? w.orphan : w.outside;
  const f = tb.fields.find((x) => x.col === c.col);
  if (c.row <= (tb.header_row ?? 0)) return w.header(tb.name, f?.name ?? null);
  if (c.row === tb.total_row) return w.total(tb.name, f?.name ?? null);
  const key = tb.key_col ? sd.cells.find((x) => x.row === c.row && x.col === tb.key_col) : undefined;
  return w.body(tb.name, key ? `“${fmt(shown(key)).trim()}”` : String(c.row), f?.name ?? colName(c.col), f?.kind === "derived");
}

/** A formula cell's value in the inspector, saying where it comes from when Excel saved none. */
function FormulaValue({ c, computed }: { c: CellDetail["cell"]; computed: unknown }) {
  const s = useI18n().t.sheets;
  if (c.cached !== null && c.cached !== undefined) return <>{fmt(c.cached, c.number_format)}</>;
  if (computed === null || computed === undefined) return <span className="text-zinc-500">{s.notCalculated}</span>;
  return <>{fmt(computed, c.number_format)} <span className="block text-[11px] text-zinc-500">{s.computed}</span></>;
}

function CellInspector({ detail, sheet, onCell, onTraceGraph, onAsk, onResolve }: {
  detail: CellDetail; sheet: SheetData; onCell: (id: string) => void; onTraceGraph: (c: string) => void; onAsk: (c: string) => void;
  onResolve: (target: ResolveTarget) => void;
}) {
  const { t } = useI18n();
  const s = t.sheets;
  const c = detail.cell;
  const tb = c.table_id != null ? sheet.tables.find((x) => x.table_id === c.table_id) : undefined;
  const roleLabel = (t.charts.roles as Record<string, string>)[c.role] ?? c.role;
  return (
    <div>
      <div className="flex items-center gap-2">
        <h3 className="font-mono text-base font-semibold text-white">{c.cell_id}</h3>
        <span className="rounded-full bg-white/5 px-2 py-0.5 text-[11px] text-zinc-400 ring-1 ring-white/10">{roleLabel}</span>
      </div>
      <p className="mt-1 break-all font-mono text-[12.5px] text-blue-300">{c.semantic || "—"}</p>
      {c.vtype && (
        <p className="mt-3 rounded-md bg-white/[0.04] px-3 py-2 text-[13px] text-zinc-200">
          {tb && <span className="mr-1.5 inline-block size-2 rounded-full align-middle" style={{ background: tableColor(tb) }} />}
          {whereText(t, c, sheet)}
        </p>
      )}
      <dl className="mt-4 grid grid-cols-[84px_1fr] gap-x-3 gap-y-2 text-[13px]">
        {c.vtype === "formula" ? (
          <>
            <dt className="text-zinc-500">{s.formula}</dt><dd className="break-all font-mono text-[12.5px] text-zinc-100">{c.formula}</dd>
            <dt className="text-zinc-500">{s.pattern}</dt>
            <dd className="break-all font-mono text-[12.5px] text-zinc-300">{c.r1c1} <span className="font-sans text-[11px] text-zinc-500">({s.patternHint})</span></dd>
            <dt className="text-zinc-500">{s.value}</dt>
            <dd className="text-zinc-200"><FormulaValue c={c} computed={sheet.cells.find((x) => x.cell_id === c.cell_id)?.computed} /></dd>
          </>
        ) : c.vtype ? (
          <>
            <dt className="text-zinc-500">{s.value}</dt><dd className="text-zinc-200">{fmt(c.value, c.number_format)}</dd>
            <dt className="text-zinc-500">{s.type}</dt><dd className="text-zinc-300">{c.vtype}</dd>
          </>
        ) : null}
        {detail.group && (
          <>
            <dt className="text-zinc-500">{s.calculation}</dt>
            <dd className="text-zinc-300">
              {detail.group.n_cells > 1 ? (
                <>{s.sameAs(detail.group.n_cells - 1)}: <CellLink id={detail.group.anchor} onCell={onCell} /> → <CellLink id={detail.group.last} onCell={onCell} /></>
              ) : s.onlyHere}
              <span className="text-zinc-500"> (#{detail.group.group_id})</span>
            </dd>
          </>
        )}
      </dl>

      <div className="mt-4 flex flex-wrap gap-2">
        <button onClick={() => onTraceGraph(c.cell_id)} className="flex items-center gap-1.5 rounded-lg bg-white/5 px-2.5 py-1 text-xs text-zinc-300 ring-1 ring-white/10 hover:bg-white/10">
          <Network className="size-3.5" />{s.traceGraph}
        </button>
        <button onClick={() => onAsk(c.cell_id)} className="flex items-center gap-1.5 rounded-lg bg-white/5 px-2.5 py-1 text-xs text-zinc-300 ring-1 ring-white/10 hover:bg-white/10">
          <MessageSquareText className="size-3.5" />{s.askChat}
        </button>
      </div>

      {detail.issues.length > 0 && (
        <Section title={s.issues}>
          <div className="space-y-2">
            {detail.issues.map((i, n) => (
              <div key={n} className="rounded-r-lg border-l-2 bg-white/[0.03] px-3 py-2" style={{ borderColor: i.severity === "high" ? SEV_RING.high : i.severity === "medium" ? SEV_RING.medium : "#898781" }}>
                <div className="flex items-center gap-2">
                  <span className="text-[13px] font-medium text-zinc-100">{kindTitle(t, i.kind)}</span>
                  <button onClick={() => onResolve({ cell: c.cell_id, kind: i.kind, detail: i.detail })}
                    className="ml-auto rounded-md bg-white/5 px-2 py-0.5 text-[11px] text-zinc-200 ring-1 ring-white/10 hover:bg-white/10">
                    {t.issues.resolve}
                  </button>
                </div>
                <div className="mt-0.5 text-xs text-zinc-400">{t.issueHelp[i.kind] ?? ""}</div>
                <TechnicalDetail label={t.issues.technical} detail={i.detail} />
              </div>
            ))}
          </div>
        </Section>
      )}

      {detail.precedents.length > 0 && (
        <Section title={s.from(detail.precedents.length)}>
          <div className="space-y-0.5">
            {detail.precedents.slice(0, 150).map((p) => (
              <div key={p.cell_id} className="truncate text-[12.5px]" style={{ paddingLeft: (p.depth - 1) * 14 }}>
                <CellLink id={p.cell_id} onCell={onCell} /> <span className="text-zinc-500">{p.semantic}</span>
              </div>
            ))}
            {detail.precedents.length > 150 && <div className="text-xs text-zinc-500">{s.more(detail.precedents.length - 150)}</div>}
          </div>
        </Section>
      )}

      {detail.dependents.length > 0 && (
        <Section title={s.usedBy(detail.dependents.length)}>
          <div className="space-y-0.5">
            {detail.dependents.slice(0, 80).map((p) => (
              <div key={p.cell_id} className="truncate text-[12.5px]"><CellLink id={p.cell_id} onCell={onCell} /> <span className="text-zinc-500">{p.semantic}</span></div>
            ))}
          </div>
        </Section>
      )}
    </div>
  );
}

function TableInspector({ table, sheet, onCell }: { table: TableInfo; sheet: string; onCell: (id: string) => void }) {
  const { t } = useI18n();
  const s = t.sheets.table;
  return (
    <div>
      <div className="flex items-center gap-2">
        <Table2 className="size-4" style={{ color: tableColor(table) }} />
        <h3 className="text-base font-semibold text-white">{table.name}</h3>
      </div>
      <p className="mt-1 font-mono text-[12.5px] text-blue-300">{sheet}!{rangeA1(table)}</p>
      <p className="mt-3 rounded-md bg-white/[0.04] px-3 py-2 text-[13px] text-zinc-200">
        {table.source === "listobject" ? s.listobject : table.source === "user" ? s.user : s.detected(table.confidence)}
        {table.kind === "parameter_list" ? ` ${s.paramList}` : ""}
      </p>
      <dl className="mt-4 grid grid-cols-[84px_1fr] gap-x-3 gap-y-2 text-[13px]">
        <dt className="text-zinc-500">{s.header}</dt>
        <dd className="text-zinc-200">{table.header_row ? s.rowsRange(table.header_top || table.header_row, table.header_row) : s.none}</dd>
        <dt className="text-zinc-500">{s.body}</dt><dd className="text-zinc-200">{s.rowsRange(table.row_start, table.row_end)}</dd>
        <dt className="text-zinc-500">{s.total}</dt>
        <dd className="text-zinc-200">{table.total_row ? <CellLink id={cellIdFor(sheet, table.total_row, table.col_start)} onCell={onCell}>{s.rowsRange(table.total_row, table.total_row)}</CellLink> : s.none}</dd>
        <dt className="text-zinc-500">{s.key}</dt>
        <dd className="text-zinc-200">{table.key_col ? s.keyCol(colName(table.key_col), table.name) : s.byPosition}</dd>
      </dl>
      <Section title={s.fields(table.fields.length)}>
        <table className="w-full text-[12.5px]">
          <thead>
            <tr className="text-left text-zinc-500">{s.colHead.map((h) => <th key={h} className="pb-1.5 font-medium">{h}</th>)}</tr>
          </thead>
          <tbody>
            {table.fields.map((f) => (
              <tr key={f.col} className="border-t border-white/5">
                <td className="py-1.5 text-zinc-500">{colName(f.col)}</td>
                <td className="py-1.5 font-mono text-zinc-100">{f.name}{f.unit && <span className="font-sans text-zinc-500"> ({f.unit})</span>}</td>
                <td className="py-1.5 text-zinc-300">{f.header}</td>
                <td className="py-1.5 text-zinc-400">{f.kind === "derived" ? s.calc : s.data}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Section>
    </div>
  );
}
