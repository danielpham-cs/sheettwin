"use client";

import { Fragment, useState } from "react";
import type { GridMark, IssueGridData } from "@/lib/api";
import { useI18n } from "@/lib/i18n";

/** A cell's value as Excel would show it: its number format's percent and decimals, thousands separators. */
export function fmtCell(v: unknown, nf?: string | null): string {
  if (v === null || v === undefined) return "";
  if (typeof v === "number") {
    // the format's first section (positive numbers): `_($* #,##0.00_);…` has two decimals
    const section = (nf ?? "").split(";")[0].replace(/"[^"]*"/g, "");
    const dec = /[0#]\.([0#]+)/.exec(section)?.[1].length;
    if (section.includes("%")) return `${(v * 100).toFixed(dec ?? 0)}%`;
    if (dec !== undefined) return v.toLocaleString(undefined, { minimumFractionDigits: dec, maximumFractionDigits: dec });
    if (/[#0],[#0]/.test(section) || /^0+$/.test(section.trim())) return v.toLocaleString(undefined, { maximumFractionDigits: 0 });
    return Number.isInteger(v) ? v.toLocaleString() : (+v.toFixed(4)).toLocaleString(undefined, { maximumFractionDigits: 4 });
  }
  if (typeof v === "boolean") return v ? "TRUE" : "FALSE";
  return String(v);
}

const MARK: Record<GridMark, string> = {
  bad: "bg-rose-500/15 font-semibold text-rose-200 ring-2 ring-inset ring-rose-400",
  ok: "bg-emerald-400/10 text-zinc-200",
  ok_row: "bg-emerald-400/10 text-zinc-200",
  ref_bad: "bg-rose-500/10 text-rose-200 outline-2 outline-dashed -outline-offset-[3px] outline-rose-400",
  ref_good: "bg-emerald-400/10 text-emerald-200 outline-2 outline-dashed -outline-offset-[3px] outline-emerald-400",
  warn: "bg-amber-400/15 text-amber-100",
};
const SWATCH: Record<GridMark, string> = {
  bad: "bg-rose-500/30 ring-2 ring-inset ring-rose-400",
  ok: "bg-emerald-400/25",
  ok_row: "bg-emerald-400/25",
  ref_bad: "outline-2 outline-dashed outline-rose-400",
  ref_good: "outline-2 outline-dashed outline-emerald-400",
  warn: "bg-amber-400/30",
};
const ORDER: GridMark[] = ["bad", "ok", "ok_row", "ref_bad", "ref_good", "warn"];

/** `text` with each of `parts` highlighted (the part of a formula that differs from its column's). */
function Highlighted({ text, parts }: { text: string; parts: string[] }) {
  const wanted = parts.filter((p) => p && text.includes(p));
  if (!wanted.length) return <>{text}</>;
  const re = new RegExp(`(${wanted.map((p) => p.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`);
  return (
    <>
      {text.split(re).map((piece, i) => (wanted.includes(piece)
        ? <mark key={i} className="rounded bg-rose-500/25 px-0.5 font-semibold text-rose-200">{piece}</mark>
        : <Fragment key={i}>{piece}</Fragment>))}
    </>
  );
}

/** An issue drawn in place: a few rows of its sheet as Excel shows them, the problem cell and what to compare it with
 * marked, its formula above with the differing part highlighted, and a switch between values and formulas. */
export function IssueGrid({ grid }: { grid: IssueGridData }) {
  const { t } = useI18n();
  const g = t.grid;
  const [formulas, setFormulas] = useState(false);
  const compare = grid.mode === "compare";
  const focus = grid.cells[grid.focus];
  const legend = ORDER.filter((m) => Object.values(grid.marks).includes(m));
  const span = grid.cols.length + (compare ? 2 : 1);
  const toggle = (on: boolean, label: string) => (
    <button onClick={() => setFormulas(on)} aria-pressed={formulas === on}
      className={`px-2 py-0.5 transition ${formulas === on ? "bg-white/10 text-zinc-100" : "text-zinc-500 hover:text-zinc-300"}`}>
      {label}
    </button>
  );

  return (
    <div className="mt-2.5 min-w-0">
      {compare && <p className="mb-1 text-[11px] text-zinc-500">{g.compare}</p>}
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex min-w-0 flex-1 items-center gap-2 rounded-md bg-white/[0.04] px-2.5 py-1 ring-1 ring-white/10">
          <span className="shrink-0 font-mono text-[11px] text-zinc-500">{grid.focus}</span>
          <span className="shrink-0 text-xs italic text-zinc-500">fx</span>
          <span className="min-w-0 truncate font-mono text-xs text-zinc-200">
            <Highlighted text={focus?.f ?? fmtCell(focus?.v, focus?.nf)} parts={grid.highlight} />
          </span>
        </div>
        <div className="flex shrink-0 overflow-hidden rounded-md text-[11px] ring-1 ring-white/10" role="group">
          {toggle(false, g.values)}{toggle(true, g.formulas)}
        </div>
      </div>
      <div className="mt-1.5 overflow-x-auto rounded-md ring-1 ring-white/10">
        <table className="w-full border-collapse text-xs">
          <thead>
            <tr className="bg-white/[0.04] text-zinc-500">
              <th className="w-9 border border-white/10 px-1.5 py-1 font-normal" />
              {compare && <th className="border border-white/10 px-2 py-1 text-left font-normal">{g.row}</th>}
              {grid.cols.map((c) => (
                <th key={c.col} className="border border-white/10 px-2 py-1 text-center font-normal">
                  <span className="font-mono">{c.letter}</span>
                  {c.label && <span className="block max-w-[14rem] truncate text-[11px] text-zinc-400">{c.label}</span>}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {grid.rows.map((r, i) => (
              <Fragment key={r}>
                {i > 0 && r !== grid.rows[i - 1] + 1 && (
                  <tr><td colSpan={span} className="border border-white/10 py-0 text-center leading-4 text-zinc-600">⋯</td></tr>
                )}
                <tr>
                  <td className="border border-white/10 bg-white/[0.04] px-1.5 py-1 text-center tabular-nums text-zinc-500">{r}</td>
                  {compare && <td className="whitespace-nowrap border border-white/10 px-2 py-1 text-zinc-300">{grid.row_labels[String(r)] ?? ""}</td>}
                  {grid.cols.map((c) => {
                    const a1 = `${c.letter}${r}`;
                    const cell = grid.cells[a1];
                    const mark = grid.marks[a1];
                    const asFormula = !!cell?.f && (formulas || cell.v === null || cell.v === undefined);
                    const text = !cell ? "" : asFormula ? (cell.f as string) : fmtCell(cell.v, cell.nf);
                    const num = !asFormula && typeof cell?.v === "number";
                    return (
                      <td key={a1} title={cell?.f ?? undefined}
                        className={`whitespace-nowrap border border-white/10 px-2 py-1 ${num ? "text-right tabular-nums" : ""} ${asFormula ? "font-mono text-[11px]" : ""} ${mark ? MARK[mark] : "text-zinc-300"}`}>
                        {a1 === grid.focus && asFormula ? <Highlighted text={text} parts={grid.highlight} /> : text}
                      </td>
                    );
                  })}
                </tr>
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
      {legend.length > 0 && (
        <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-zinc-500">
          {legend.map((m) => <span key={m} className="flex items-center gap-1.5"><i className={`inline-block size-2.5 rounded-sm ${SWATCH[m]}`} />{g.legend[m]}</span>)}
        </div>
      )}
    </div>
  );
}
