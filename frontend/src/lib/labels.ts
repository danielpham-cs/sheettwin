/**
 * Cell labels as a person reads them.
 *
 * SheetIR names cells it understood with a path: the table, the row's key and the column, e.g.
 * `quote["Fan bracket"].material_cost` or `outputs.lowest_margin`. Those read better as
 * "Quote › Fan bracket › Material cost" and "Outputs › Lowest margin". A label taken from the sheet itself
 * ("Copper price (TWD/kg)") is already readable and is left as it is.
 */

const PATH = /^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*|\["[^"]*"\]|\[\d+\])*$/;
const PART = /([A-Za-z_]\w*)|\["([^"]*)"\]|\[(\d+)\]/g;

const word = (id: string) => {
  const s = id.replace(/_+/g, " ").trim();
  return s ? s[0].toUpperCase() + s.slice(1) : id;
};

/** A semantic path as words joined by "›"; any other label unchanged; null for none. */
export function niceLabel(label?: string | null): string | null {
  if (!label) return null;
  const s = label.trim();
  if (!PATH.test(s) || !/[.[_]/.test(s)) return s;
  const parts: string[] = [];
  for (const m of s.matchAll(PART)) parts.push(m[1] !== undefined ? word(m[1]) : m[2] ?? m[3]);
  return parts.join(" › ");
}

/** A cell's name as a person reads it: a parameter's label; else its column's header, after the text naming its row
 * ("Fan bracket · Material cost"); else that text alone; else its semantic name in words. Null when nothing names it. */
export function cellTitle(n?: {
  param: string | null; header: string | null; row_label: string | null; semantic: string | null;
} | null): string | null {
  if (!n) return null;
  if (n.param) return n.param;
  const row = typeof n.row_label === "string" && n.row_label.trim() ? n.row_label.trim() : null;
  if (n.header) return row ? `${row} · ${n.header}` : n.header;
  return row ?? niceLabel(n.semantic);
}

const IDENT = /(?<![\w./\\-])([a-z][a-z0-9]*(?:_[a-z0-9]+)+)(?![\w./\\-])/g;

/** A word written as a program would (`southeast_sabine`, `sonat_2`) in words ("Southeast sabine", "Sonat 2");
 * `terms` turns known field names into a phrase. Anything else is returned as it is. */
export function wordsFor(id: string, terms: Record<string, string> = {}): string {
  if (terms[id]) return terms[id];
  return niceLabel(id) ?? id;
}

/** Markdown with the program-style words in its prose said in words, leaving code (fenced blocks and `inline`) as
 * it is: those are handled where they are drawn. File names and paths are left alone (a word next to "." or "/"). */
export function humanizeProse(md: string, terms: Record<string, string> = {}): string {
  // "可能的錯誤（likely_mistakes_total）": a known field name in brackets only repeats the words before it.
  const bare = md.replace(/\s?[（(]\s*`?([a-z_]+)`?\s*[）)]/g, (m, id: string) => (terms[id] ? "" : m));
  return bare.split(/(```[\s\S]*?```|`[^`\n]*`)/g)
    .map((part, i) => (i % 2 ? part : part.replace(IDENT, (w) => wordsFor(w, terms))))
    .join("");
}
