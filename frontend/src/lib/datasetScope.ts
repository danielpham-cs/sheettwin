import type { DatasetScope } from "@/lib/api";

const slug = (s: string) => s.toLowerCase().replace(/[^0-9a-z]+/g, "_").replace(/^_+|_+$/g, "");

/** What tells a named column apart from others of the same name (sheetir/dictionary.py): c11_melt_pool_length_t80
 * with label "Melt pool length" -> "t80"; "" when nothing does. */
export function columnSuffix(name: string, label?: string | null): string {
  if (!label) return "";
  const rest = name.replace(/^c\d+_/, "");
  const base = slug(label);
  return rest.startsWith(base + "_") ? rest.slice(base.length + 1) : "";
}

/** A column in words: "Melt pool length · t80", or its name when it has no label. */
export function columnTitle(name: string, label?: string | null): string {
  if (!label) return name;
  const suffix = columnSuffix(name, label);
  return suffix ? `${label} · ${suffix}` : label;
}

const OPS: Record<string, string> = { eq: "=", ne: "≠", gt: ">", ge: "≥", lt: "<", le: "≤" };

/** "c11_melt_pool_length_t80:gt:0" -> "Melt pool length · t80 > 0" */
export function filterText(f: string, labelOf: (name: string) => string | null | undefined): string {
  const m = /^(.*):(eq|ne|gt|ge|lt|le):(.*)$/.exec(f);
  if (!m) return f;
  return `${columnTitle(m[1], labelOf(m[1]))} ${OPS[m[2]]} ${m[3]}`;
}

type ScopeWords = {
  all: string; layer: (n: string) => string; layers: (a: string, b: string) => string;
  from: (a: string) => string; to: (b: string) => string; part: (n: number) => string;
};

/** The files a scope picks, in words: "Layer 7", "Layers 1–50", "Part 2 · All layers", a file name. */
export function scopeText(scope: DatasetScope, w: ScopeWords, withPart = true): string {
  const out: string[] = [];
  if (scope.file) out.push(scope.file.split("/").pop() ?? scope.file);
  if (withPart && scope.part !== null && scope.part !== undefined) out.push(w.part(scope.part));
  if (scope.layers?.length) out.push(w.layer(scope.layers.join(", ")));
  else if (scope.layer_min != null && scope.layer_max != null) out.push(w.layers(String(scope.layer_min), String(scope.layer_max)));
  else if (scope.layer_min != null) out.push(w.from(String(scope.layer_min)));
  else if (scope.layer_max != null) out.push(w.to(String(scope.layer_max)));
  else if (!scope.file) out.push(w.all);
  return out.join(" · ");
}
