/**
 * A sheet drawn the way Excel draws it, from the formatting SheetIR keeps (sheetir/formatting.py): column widths and
 * row heights in pixels, hidden rows and columns, merged ranges, frozen panes, and each cell's font, fill, borders and
 * alignment as CSS. Borders follow Excel's rule that two cells share an edge: each cell draws its right and bottom
 * edge, the heavier of its own and its neighbour's, and the first row and column also draw their top and left.
 */

import type { CSSProperties } from "react";
import type { BorderSide, CellStyle, SheetFormat, SheetLayout } from "@/lib/api";

export const HEADER_PX = 20; // the column letters
export const ROWHEAD_PX = 44; // the row numbers
const GRIDLINE = "1px solid #dadada";
const NO_LINE = "1px solid transparent";
const WIDTH: Record<string, number> = {
  hair: 1, thin: 1, dotted: 1, dashed: 1, dashDot: 1, dashDotDot: 1,
  medium: 2, mediumDashed: 2, mediumDashDot: 2, mediumDashDotDot: 2, slantDashDot: 2, thick: 3, double: 3,
};
const H_ALIGN: Record<string, CSSProperties["textAlign"]> = {
  left: "left", center: "center", centerContinuous: "center", right: "right", justify: "justify", distributed: "justify", fill: "left",
};
const V_ALIGN: Record<string, CSSProperties["verticalAlign"]> = { top: "top", center: "middle", justify: "middle", distributed: "middle" };

export type Look = {
  style: (r: number, c: number) => CellStyle | undefined;
  /** Merged ranges by their top-left cell ("row:col"), and each other cell of a range pointing at that one. */
  anchors: Map<string, { r2: number; c2: number }>;
  covered: Map<string, string>;
  hiddenRows: Set<number>;
  hiddenCols: Set<number>;
  colPx: (c: number) => number;
  rowPx: (r: number) => number;
  freeze: [number, number];
  grid: boolean;
  font: [string, number];
};

/** Rows and columns of an A1 range such as B2:D4 (or one cell). */
export function rangeOf(a1: string) {
  const m = /^\$?([A-Z]+)\$?(\d+)(?::\$?([A-Z]+)\$?(\d+))?$/i.exec(a1);
  if (!m) return null;
  const col = (s: string) => [...s.toUpperCase()].reduce((n, ch) => n * 26 + ch.charCodeAt(0) - 64, 0);
  return { r1: +m[2], c1: col(m[1]), r2: +(m[4] ?? m[2]), c2: col(m[3] ?? m[1]) };
}

export function buildLook(f: SheetFormat): Look {
  const layout = f.layout as Partial<SheetLayout>;
  const byPos = new Map<string, CellStyle>();
  for (const [r, c, s] of f.cells) {
    const st = f.styles[String(s)];
    if (st) byPos.set(`${r}:${c}`, st);
  }
  const anchors = new Map<string, { r2: number; c2: number }>();
  const covered = new Map<string, string>();
  for (const ref of f.merges) {
    const m = rangeOf(ref);
    if (!m || (m.r1 === m.r2 && m.c1 === m.c2)) continue;
    const key = `${m.r1}:${m.c1}`;
    anchors.set(key, { r2: m.r2, c2: m.c2 });
    for (let r = m.r1; r <= m.r2; r++) for (let c = m.c1; c <= m.c2; c++) if (r !== m.r1 || c !== m.c1) covered.set(`${r}:${c}`, key);
  }
  const colPx = layout.col_px ?? 64, rowPx = layout.row_px ?? 20;
  return {
    style: (r, c) => byPos.get(`${r}:${c}`),
    anchors, covered,
    hiddenRows: new Set(layout.hidden_rows ?? []),
    hiddenCols: new Set(layout.hidden_cols ?? []),
    colPx: (c) => layout.cols?.[String(c)] ?? colPx,
    rowPx: (r) => layout.rows?.[String(r)] ?? rowPx,
    freeze: layout.freeze ?? [0, 0],
    grid: layout.grid !== false,
    font: layout.font ?? ["Calibri", 11],
  };
}

export const fontFamily = (name: string) => `"${name}", Calibri, Carlito, Arial, sans-serif`;

function line(side: BorderSide | undefined): string | undefined {
  if (!side) return undefined;
  const [style, color] = side;
  const kind = style === "double" ? "double" : /dash/i.test(style) ? "dashed" : style === "dotted" || style === "hair" ? "dotted" : "solid";
  return `${WIDTH[style] ?? 1}px ${kind} ${color}`;
}

/** The edge two cells share: the heavier border of the two, the first one's when they weigh the same. */
const heavier = (a?: BorderSide, b?: BorderSide) => (!b ? a : !a ? b : (WIDTH[b[0]] ?? 1) > (WIDTH[a[0]] ?? 1) ? b : a);

/** What kind of value a cell holds, for Excel's General alignment: numbers right, TRUE/FALSE and errors centred. */
export type ValueKind = "number" | "text" | "center";

export type Edges = { right?: BorderSide; bottom?: BorderSide; left?: BorderSide; top?: BorderSide };

/** The edges of the cell at (r, c) spanning to (r2, c2), with its neighbours past them (`right`: the next drawn
 * column, `below`: the next drawn row), and whether it starts the drawn rows or columns. */
export function edgesOf(look: Look, r: number, c: number, r2: number, c2: number, right: number | undefined,
  below: number | undefined, firstRow: boolean, firstCol: boolean): Edges {
  const own = look.style(r, c);
  return {
    right: heavier(look.style(r, c2)?.br, right !== undefined ? look.style(r, right)?.bl : undefined),
    bottom: heavier(look.style(r2, c)?.bb, below !== undefined ? look.style(below, c)?.bt : undefined),
    left: firstCol ? own?.bl : undefined,
    top: firstRow ? own?.bt : undefined,
  };
}

/** The CSS of a cell: its own style, its edges, and the alignment Excel gives its kind of value. */
export function cellCss(look: Look, s: CellStyle | undefined, e: Edges, kind: ValueKind, color?: string): CSSProperties {
  const none = look.grid ? GRIDLINE : NO_LINE;
  const css: CSSProperties = {
    borderRight: line(e.right) ?? none,
    borderBottom: line(e.bottom) ?? none,
    textAlign: s?.h ? H_ALIGN[s.h] : kind === "number" ? "right" : kind === "center" ? "center" : "left",
    verticalAlign: (s?.v && V_ALIGN[s.v]) || "bottom",
  };
  if (e.left) css.borderLeft = line(e.left);
  if (e.top) css.borderTop = line(e.top);
  if (!s) return color ? { ...css, color } : css;
  if (s.fill) css.background = s.fill;
  if (s.b) css.fontWeight = 700;
  if (s.i) css.fontStyle = "italic";
  const deco = [s.u ? "underline" : "", s.s ? "line-through" : ""].filter(Boolean).join(" ");
  if (deco) { css.textDecorationLine = deco; if (s.u === "double") css.textDecorationStyle = "double"; }
  if (s.font) css.fontFamily = fontFamily(s.font);
  if (s.size) css.fontSize = `${s.size}pt`;
  if (color ?? s.color) css.color = color ?? s.color;
  if (s.wrap) { css.whiteSpace = "pre-wrap"; css.wordBreak = "break-word"; }
  if (s.indent) css[css.textAlign === "right" ? "paddingRight" : "paddingLeft"] = 3 + 9 * s.indent;
  return css;
}
