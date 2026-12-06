"use client";

import { Eye, ListChecks, Loader2 } from "lucide-react";
import { useEffect, useState } from "react";
import { IssueGrid } from "@/components/IssueGrid";
import { TechnicalDetail, type ResolveTarget } from "@/components/ResolveDialog";
import { api, type IssuePage, type Severity } from "@/lib/api";
import { kindTitle, useI18n } from "@/lib/i18n";

const PAGE_SIZE = 50;
const FILTERS = [null, "high", "medium", "low"] as const;
const DOT = { high: "bg-rose-400", medium: "bg-amber-300", low: "bg-zinc-500" } as Record<string, string>;

type Props = {
  workbookId: string | null;
  reloads: number; // bumped when the workbook was re-parsed (an issue ignored or reported again)
  onResolve: (target: ResolveTarget) => void;
  onOpenCell: (cell: string) => void;
  onChanged: () => Promise<void>;
};

/** Every open issue, most severe first, each with a way to resolve it; and the issues the user ignored. */
export function IssuesView({ workbookId, reloads, onResolve, onOpenCell, onChanged }: Props) {
  const { t, lang } = useI18n();
  const s = t.issues;
  const [result, setResult] = useState<{ key: string; data?: IssuePage; error?: string } | null>(null);
  const [filter, setFilter] = useState<Severity | null>(null);
  const [page, setPage] = useState(0);
  const [restoring, setRestoring] = useState<string | null>(null);
  const offset = page * PAGE_SIZE;
  const key = JSON.stringify([workbookId, reloads, filter, offset]);

  useEffect(() => {
    if (!workbookId) return;
    const request = new AbortController();
    api.issuePage(workbookId, offset, PAGE_SIZE, filter, request.signal)
      .then((data) => !request.signal.aborted && setResult({ key, data }))
      .catch((error: Error) => !request.signal.aborted && setResult({ key, error: error.message }));
    return () => request.abort();
  }, [workbookId, offset, filter, key]);

  if (!workbookId) return <div className="grid flex-1 place-items-center text-sm text-zinc-500">{t.query.empty}</div>;
  const current = result?.key === key ? result : null;
  const data = current?.data;
  const counts = data?.counts ?? result?.data?.counts ?? {};
  const all = Object.values(counts).reduce((sum, count) => sum + count, 0);
  const total = filter ? counts[filter] ?? 0 : all;

  async function reportAgain(key: { cell: string; kind: string; detail: string }) {
    setRestoring(key.cell + key.kind);
    try {
      await api.unignoreIssue(workbookId!, key);
      await onChanged();
    } finally {
      setRestoring(null);
    }
  }

  return (
    <div className="min-h-0 flex-1 overflow-y-auto p-4 md:p-6">
      <div className="mx-auto max-w-4xl">
        <h2 className="flex items-center gap-2 text-base font-semibold text-white"><ListChecks className="size-4 text-blue-300" />{s.title}</h2>
        <p className="mt-0.5 text-xs text-zinc-500">{s.sub}</p>

        <div className="mt-4 flex flex-wrap gap-1.5">
          {FILTERS.map((k) => (
            <button key={k ?? "all"} onClick={() => { setFilter(k); setPage(0); }} aria-pressed={filter === k} disabled={k !== null && !counts[k]}
              className={`flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs transition disabled:opacity-40 ${filter === k ? "border-blue-400/50 bg-blue-500/15 text-white" : "border-white/10 text-zinc-300 hover:bg-white/5"}`}>
              {k && <span className={`size-1.5 rounded-full ${DOT[k]}`} />}
              {k ? s.severity[k] : s.all} <span className="text-zinc-500">{k ? counts[k] ?? 0 : all}</span>
            </button>
          ))}
        </div>

        {current?.error ? (
          <p role="alert" className="mt-4 rounded-md bg-rose-500/10 px-3 py-2 text-sm text-rose-200">{current.error}</p>
        ) : !data ? (
          <div className="mt-8 grid place-items-center"><Loader2 className="size-5 animate-spin text-zinc-500" /></div>
        ) : !data.issues.length ? (
          <p className="mt-8 text-center text-sm text-zinc-400">{s.empty}</p>
        ) : (
          <ul className="mt-4 space-y-2">
            {data.issues.map((i) => (
              <li key={`${i.cell}|${i.kind}|${i.detail}`} className="flex items-start gap-3 rounded-md border border-white/[0.07] bg-surface/90 px-4 py-3">
                <span className={`mt-1.5 size-2 shrink-0 rounded-full ${DOT[i.severity]}`} title={s.severity[i.severity]} />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span className="text-sm font-medium text-zinc-100">{kindTitle(t, i.kind)}</span>
                    <button onClick={() => onOpenCell(i.cell)} className="-my-1 py-1 font-mono text-xs text-blue-300 hover:underline">{i.cell}</button>
                  </div>
                  <p className="mt-1 text-[13px] leading-relaxed text-zinc-300">{i.explain?.[lang]?.text ?? t.issueHelp[i.kind] ?? ""}</p>
                  {i.explain?.[lang]?.impact && <p className="mt-0.5 text-xs text-zinc-500">{i.explain[lang].impact}</p>}
                  {i.grid && <IssueGrid grid={i.grid} />}
                  <TechnicalDetail label={s.technical} detail={i.detail} />
                </div>
                <button onClick={() => onResolve({ cell: i.cell, kind: i.kind, detail: i.detail })}
                  className="shrink-0 rounded-lg bg-white/5 px-3 py-1 text-xs text-zinc-200 ring-1 ring-white/10 hover:bg-white/10">
                  {s.resolve}
                </button>
              </li>
            ))}
          </ul>
        )}

        {(page > 0 || total > PAGE_SIZE) && (
          <div className="mt-4 flex flex-wrap items-center gap-2 text-xs text-zinc-400">
            <span className="mr-auto" aria-live="polite">
              {offset < total && s.pageRange(offset + 1, Math.min(offset + PAGE_SIZE, total), total)}
            </span>
            <button type="button" disabled={!data || page === 0} onClick={() => setPage(page - 1)}
              className="rounded-md border border-white/10 px-2.5 py-1 hover:bg-white/5 disabled:opacity-40">{s.previous}</button>
            <button type="button" disabled={!data || offset + PAGE_SIZE >= total} onClick={() => setPage(page + 1)}
              className="rounded-md border border-white/10 px-2.5 py-1 hover:bg-white/5 disabled:opacity-40">{s.next}</button>
          </div>
        )}

        {!!data?.ignored.length && (
          <section className="mt-8">
            <h3 className="text-sm font-medium text-zinc-300">{s.ignoredTitle(data.ignored.length)}</h3>
            <p className="text-xs text-zinc-500">{s.ignoredHint}</p>
            <ul className="mt-2 space-y-1.5">
              {data.ignored.map((i) => (
                <li key={`${i.cell}|${i.kind}|${i.detail}`} className="flex items-start gap-3 rounded-md bg-white/[0.02] px-4 py-2 ring-1 ring-white/5">
                  <div className="min-w-0 flex-1 text-xs">
                    <span className="text-zinc-400">{kindTitle(t, i.kind)}</span>
                    <button onClick={() => onOpenCell(i.cell)} className="ml-2 py-1 font-mono text-blue-300/80 hover:underline">{i.cell}</button>
                    {i.note && <p className="mt-0.5 text-zinc-500">“{i.note}”</p>}
                  </div>
                  <button onClick={() => reportAgain(i)} disabled={restoring !== null}
                    className="flex shrink-0 items-center gap-1 rounded-lg px-2 py-1 text-xs text-zinc-400 hover:bg-white/5 hover:text-white disabled:opacity-50">
                    {restoring === i.cell + i.kind ? <Loader2 className="size-3.5 animate-spin" /> : <Eye className="size-3.5" />}{s.reportAgain}
                  </button>
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>
    </div>
  );
}
