"use client";

import { Loader2 } from "lucide-react";
import { useEffect, useState } from "react";
import { fmtCell } from "@/components/IssueGrid";
import { api, type PreviewResult, type PreviewRow } from "@/lib/api";
import { useI18n } from "@/lib/i18n";

const SHOWN = 8;

function signed(d: number | null, nf: string | null): string {
  if (d === null || d === 0) return d === 0 ? "0" : "";
  return `${d > 0 ? "+" : "−"}${fmtCell(Math.abs(d), nf)}`;
}

/** A cell's value now. Neither saved by Excel nor computable by the twin (=INDIRECT(...) in a file Excel never
 * calculated): pycel's value, marked, or a dash saying it is unknown, never a blank that reads as an empty cell. */
function Before({ r }: { r: PreviewRow }) {
  const p = useI18n().t.preview;
  if (r.base_from === "reference") {
    return <span title={p.fromReference} className="cursor-help underline decoration-zinc-600 decoration-dotted underline-offset-2">{fmtCell(r.base, r.nf)}</span>;
  }
  if ((r.base === null || r.base === undefined) && r.status === "not_recomputed") {
    return <span title={p.unknownBefore} className="cursor-help text-zinc-600">—</span>;
  }
  return <>{fmtCell(r.base, r.nf)}</>;
}

/** What applying `edits` would change, before anything is written: the twin recomputes the workbook with them (POST
 * /preview) and the edited cells, then the cells whose values change, are listed now → after. Recomputed, after a
 * short pause, whenever the edits change. */
export function ImpactPreview({ workbookId, edits }: { workbookId: string; edits: Record<string, string> }) {
  const { t } = useI18n();
  const p = t.preview;
  const key = JSON.stringify(edits);
  const [state, setState] = useState<{ key: string; data?: PreviewResult; error?: string } | null>(null);

  useEffect(() => {
    if (key === "{}") return;
    let live = true;
    const timer = setTimeout(() => {
      api.preview(workbookId, JSON.parse(key)).then(
        (data) => live && setState({ key, data }),
        (e) => live && setState({ key, error: (e as Error).message }));
    }, 400);
    return () => { live = false; clearTimeout(timer); };
  }, [workbookId, key]);

  if (key === "{}") return null;
  const now = state && state.key === key ? state : null;
  const rows = now?.data ? now.data.cells.slice(0, SHOWN) : [];
  const listedOthers = rows.filter((r) => !r.edited).length;
  const hidden = now?.data ? now.data.n_changed - listedOthers : 0;

  return (
    <section>
      <h4 className="mb-1.5 text-[11px] font-medium uppercase tracking-wider text-zinc-500">{p.title}</h4>
      {!now ? (
        <p className="flex items-center gap-2 text-xs text-zinc-500"><Loader2 className="size-3.5 animate-spin" />{p.computing}</p>
      ) : now.error ? (
        <p className="text-xs text-zinc-500">{p.failed(now.error)}</p>
      ) : (
        <>
          <div className="overflow-x-auto rounded-md ring-1 ring-white/10">
            <table className="w-full border-collapse text-xs">
              <thead className="bg-white/[0.04] text-left text-zinc-500">
                <tr>
                  <th className="px-2.5 py-1.5 font-normal">{p.cell}</th>
                  <th className="px-2.5 py-1.5 font-normal">{p.what}</th>
                  <th className="px-2.5 py-1.5 text-right font-normal">{p.now}</th>
                  <th className="px-2.5 py-1.5 text-right font-normal">{p.after}</th>
                  <th className="px-2.5 py-1.5 text-right font-normal">{p.change}</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.cell} className={`border-t border-white/5 ${r.edited ? "bg-emerald-400/[0.07]" : ""}`}>
                    <td className="whitespace-nowrap px-2.5 py-1.5 font-mono text-blue-300">{r.cell}</td>
                    <td className="px-2.5 py-1.5 text-zinc-300">{r.caption ?? ""}</td>
                    <td className="whitespace-nowrap px-2.5 py-1.5 text-right tabular-nums text-zinc-400"><Before r={r} /></td>
                    <td className="whitespace-nowrap px-2.5 py-1.5 text-right font-semibold tabular-nums text-zinc-100">{fmtCell(r.value, r.nf)}</td>
                    <td className="whitespace-nowrap px-2.5 py-1.5 text-right tabular-nums text-zinc-300">{signed(r.delta, r.nf)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="mt-1.5 text-xs text-zinc-500">{hidden > 0 ? p.more(hidden) : listedOthers === 0 ? p.none : ""}</p>
          {now.data?.notices.map((n) => (
            <p key={n.code} className="mt-1 text-xs text-zinc-500">
              {n.code === "not_checked" ? p.notChecked : n.code === "untranslated_reads" ? p.untranslated(n.n) : ""}
            </p>
          ))}
        </>
      )}
    </section>
  );
}
