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
