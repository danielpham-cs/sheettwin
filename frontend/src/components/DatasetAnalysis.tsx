"use client";

import { AlertTriangle, ChevronDown, ChevronRight, Info, Loader2, Microscope } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import {
  Bar, BarChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import {
  api, type DatasetCompare, type DatasetCoverage, type DatasetFinding, type DatasetQuality, type DatasetSource,
  type DatasetSummary, type DatasetTrend,
} from "@/lib/api";
import { columnTitle } from "@/lib/datasetScope";
import { useI18n } from "@/lib/i18n";
import { useChartPalette } from "@/lib/theme";

type Props = {
  workbookId: string;
  info: DatasetSummary | null;
  /** Open rows in the data browser (an example of a finding). */
  onOpenRows: (source: DatasetSource) => void;
};

const fmt = (v: number | null | undefined, locale: string) =>
  v === null || v === undefined ? "—" : Math.abs(v) >= 1e6 || (v !== 0 && Math.abs(v) < 1e-4)
    ? v.toExponential(3) : v.toLocaleString(locale, { maximumFractionDigits: 4 });

const card = "rounded-lg border border-white/10 bg-white/[0.02] p-4";
const select = "rounded-md border border-white/10 bg-zinc-900 px-2 py-1 text-xs text-zinc-200";

/** A dataset's data quality and the charts to see it with (sheetir/dataset_report.py): what to look at, the trend of a
 * column over the layers, rows per layer, which layers have values, a comparison by a column with few values, and each
 * column's quality. The same findings are in the report the exports offer. */
export function DatasetAnalysis({ workbookId, info, onOpenRows }: Props) {
  const { t } = useI18n();
  const a = t.dataset.analysis;
  const { CAT, INK } = useChartPalette();
  const [quality, setQuality] = useState<{ id: string; data?: DatasetQuality; error?: string } | null>(null);
  const [coverage, setCoverage] = useState<{ id: string; data: DatasetCoverage } | null>(null);
  const q = quality && quality.id === workbookId ? quality.data : undefined;
  const labelOf = useMemo(() => new Map((info?.columns ?? []).map((c) => [c.name, c.label ?? null])), [info]);
  const words = (name: string) => columnTitle(name, labelOf.get(name));

  useEffect(() => {
    let live = true;
    api.datasetQuality(workbookId).then((d) => live && setQuality({ id: workbookId, data: d }),
      (e: Error) => live && setQuality({ id: workbookId, error: e.message }));
    api.datasetCoverage(workbookId).then((d) => live && setCoverage({ id: workbookId, data: d }), () => {});
    return () => { live = false; };
  }, [workbookId]);

  if (!q) {
    const error = quality && quality.id === workbookId ? quality.error : null;
    return (
      <div className="grid flex-1 place-items-center p-6 text-sm text-zinc-400">
        {error ? <p role="alert" className="text-rose-300">{error}</p>
          : <span className="flex items-center gap-2"><Loader2 className="size-4 animate-spin" />{a.computing}</span>}
      </div>
    );
  }
  const axis = { stroke: INK.muted, tick: { fill: INK.secondary, fontSize: 11 } };
  const tip = <Tooltip contentStyle={{ background: INK.popover, border: `1px solid ${INK.border}`, borderRadius: 12, fontSize: 12 }} />;
  const far = q.findings.filter((f) => f.kind === "outliers");
  const listed = q.findings.filter((f) => f.kind !== "outliers");
  const cov = coverage && coverage.id === workbookId ? coverage.data : null;

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-6xl space-y-5 px-4 py-6 md:px-8">
        <header>
          <h1 className="flex items-center gap-2 text-xl font-semibold"><Microscope className="size-5 text-cyan-300" />{a.title} · {q.name}</h1>
          <p className="mt-1 text-xs text-zinc-500">{a.sub}</p>
        </header>

        <section className={card}>
          <h2 className="mb-2 text-sm font-medium text-zinc-200">{a.findings}</h2>
          {listed.length === 0 && far.length === 0 && <p className="text-sm text-zinc-400">{a.noFindings}</p>}
          <ul className="space-y-1.5 text-sm">
            {listed.map((f, i) => (
              <li key={i} className="flex items-start gap-2">
                {f.severity === "warning"
                  ? <AlertTriangle className="mt-0.5 size-4 shrink-0 text-amber-300" />
                  : <Info className="mt-0.5 size-4 shrink-0 text-zinc-400" />}
                <span>
                  <span className={`mr-1.5 rounded px-1.5 text-[11px] ${f.severity === "warning" ? "bg-amber-400/10 text-amber-200" : "bg-white/5 text-zinc-400"}`}>{a.sev[f.severity]}</span>
                  {findingText(f, a.kinds, words)}
                  <Examples f={f} onOpenRows={onOpenRows} />
                </span>
              </li>
            ))}
          </ul>
          {far.length > 0 && <FarTable rows={far} words={words} onOpenRows={onOpenRows} />}
        </section>

        <TrendCard workbookId={workbookId} q={q} info={info} words={words} axis={axis} tip={tip} color={CAT[0]} grid={INK.grid} />

        <div className="grid gap-5 lg:grid-cols-2">
          <section className={card}>
            <h2 className="mb-2 text-sm font-medium text-zinc-200">{a.layerRows}</h2>
            <div className="h-52">
              <ResponsiveContainer>
                <BarChart data={q.layers.map((x) => ({ layer: x.layer ?? "—", rows: x.rows }))}>
                  <CartesianGrid stroke={INK.grid} strokeDasharray="3 3" vertical={false} />
                  <XAxis dataKey="layer" {...axis} minTickGap={16} /><YAxis {...axis} width={56} />
                  {tip}<Bar dataKey="rows" name={a.rows} fill={CAT[2]} isAnimationActive={false} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </section>
          {q.groups.length > 0 && <CompareCard workbookId={workbookId} q={q} words={words} axis={axis} tip={tip} color={CAT[1]} grid={INK.grid} />}
        </div>

        {cov && cov.layers.length > 0 && (
          <section className={card}>
            <h2 className="text-sm font-medium text-zinc-200">{a.coverage}</h2>
            <p className="mb-2 text-xs text-zinc-500">{a.coverageHint}</p>
            <div className="overflow-x-auto">
              <div className="grid gap-y-1" style={{ gridTemplateColumns: `10rem repeat(${cov.layers.length}, minmax(3px, 1fr))` }}>
                {cov.groups.map((g, gi) => (
                  <Row key={g.key} label={g.label ?? a.plain} cells={cov.layers.map((l) => ({ v: l.share[gi], title: `${g.label ?? a.plain} · ${l.layer}: ${Math.round(l.share[gi] * 100)}%` }))} color={CAT[0]} />
                ))}
              </div>
            </div>
            <p className="mt-1 flex justify-between pl-40 text-[11px] text-zinc-500"><span>{cov.layers[0].layer}</span><span>{cov.layers[cov.layers.length - 1].layer}</span></p>
          </section>
        )}

        <section className={card}>
          <h2 className="mb-2 text-sm font-medium text-zinc-200">{a.quality}</h2>
          <div className="max-h-[28rem] overflow-auto">
            <table className="w-full text-xs">
              <thead className="sticky top-0 bg-zinc-900 text-left text-zinc-400">
                <tr>{[a.q.column, a.q.values, a.q.empty, a.q.zeros, a.q.range, a.q.avg, a.q.far, a.q.negative].map((h) => <th key={h} className="px-2 py-1.5 font-medium">{h}</th>)}</tr>
              </thead>
              <tbody className="tabular-nums">
                {q.columns.map((c) => (
                  <tr key={c.name} className="border-t border-white/[0.05]">
                    <td className="px-2 py-1" title={c.name}>{words(c.name)}{c.unit && c.unit !== "N/A" && <span className="text-zinc-500"> ({c.unit})</span>}</td>
                    <td className="px-2 py-1">{c.count.toLocaleString(t.locale)}</td>
                    <td className="px-2 py-1 text-amber-200/90">{c.empty_layers}</td>
                    <td className="px-2 py-1">{c.zeros ? `${c.zero_share}%` : ""}</td>
                    <td className="whitespace-nowrap px-2 py-1">{fmt(c.min, t.locale)} – {fmt(c.max, t.locale)}</td>
                    <td className="px-2 py-1">{fmt(c.mean, t.locale)}</td>
                    <td className="px-2 py-1">{c.outliers ? c.outliers.toLocaleString(t.locale) : ""}</td>
                    <td className="px-2 py-1 text-amber-200/90">{c.negative ? c.negative.toLocaleString(t.locale) : ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </div>
  );
}

function Row({ label, cells, color }: { label: string; cells: { v: number; title: string }[]; color: string }) {
  return (
    <>
      <span className="truncate pr-2 text-xs text-zinc-400" title={label}>{label}</span>
      {cells.map((c, i) => (
        <span key={i} title={c.title} className="h-4" style={{ background: color, opacity: c.v === 0 ? 0 : 0.2 + 0.8 * c.v }} />
      ))}
    </>
  );
}

function findingText(f: DatasetFinding, k: ReturnType<typeof useI18n>["t"]["dataset"]["analysis"]["kinds"], words: (n: string) => string): string {
  const cols = f.columns && !f.columns.includes("–") ? words(f.columns) : f.columns ?? "";
  switch (f.kind) {
    case "empty_layers": return k.empty_layers(cols, f.layers ?? "");
    case "empty_all": return k.empty_all(cols);
    case "zeros": return k.zeros(cols, f.share ?? 0);
    case "constant": return k.constant(cols, f.value ?? 0);
    case "negative": return k.negative(cols, f.rows ?? 0, f.min ?? 0);
    case "missing_layers": return k.missing_layers(f.part ?? 0, f.layers ?? "");
    case "short_layers": return k.short_layers(f.part ?? 0, f.layers ?? "", f.median ?? 0);
    default: return "";
  }
}

function Examples({ f, onOpenRows }: { f: DatasetFinding; onOpenRows: (s: DatasetSource) => void }) {
  const { t } = useI18n();
  if (!f.examples?.length) return null;
  return (
    <span className="ml-1.5 text-xs text-zinc-500">
      {f.examples.map((x, i) => (
        <button key={i} onClick={() => onOpenRows({ file: x.file, complete: true,
          filters: f.kind === "negative" && f.columns ? [`${f.columns}:lt:0`] : [] })}
          className="mr-2 text-blue-300 hover:underline">{t.dataset.analysis.line(x.file.split("/").pop() ?? x.file, x.line)}</button>
      ))}
    </span>
  );
}

function FarTable({ rows, words, onOpenRows }: { rows: DatasetFinding[]; words: (n: string) => string; onOpenRows: (s: DatasetSource) => void }) {
  const { t } = useI18n();
  const a = t.dataset.analysis;
  const [open, setOpen] = useState(false);
  return (
    <div className="mt-3 border-t border-white/5 pt-2">
      <button onClick={() => setOpen((o) => !o)} className="flex items-center gap-1 text-xs text-zinc-400 hover:text-zinc-200">
        {open ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}{a.far(rows.length)}
      </button>
      {open && (
        <table className="mt-2 w-full text-xs">
          <thead className="text-left text-zinc-500">
            <tr>{[a.farHead.column, a.farHead.rows, a.farHead.share, a.farHead.usual, a.farHead.examples].map((h) => <th key={h} className="px-2 py-1 font-medium">{h}</th>)}</tr>
          </thead>
          <tbody className="tabular-nums">
            {rows.map((f) => (
              <tr key={f.columns} className="border-t border-white/[0.05]">
                <td className="px-2 py-1" title={f.columns}>{words(f.columns ?? "")}</td>
                <td className="px-2 py-1">{(f.rows ?? 0).toLocaleString(t.locale)}</td>
                <td className="px-2 py-1">{f.share}%</td>
                <td className="whitespace-nowrap px-2 py-1">{fmt(f.low, t.locale)} – {fmt(f.high, t.locale)}</td>
                <td className="px-2 py-1"><Examples f={f} onOpenRows={onOpenRows} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

type ChartBits = { axis: { stroke: string; tick: { fill: string; fontSize: number } }; tip: React.ReactElement; color: string; grid: string };

function TrendCard({ workbookId, q, info, words, axis, tip, color, grid }: ChartBits & {
  workbookId: string; q: DatasetQuality; info: DatasetSummary | null; words: (n: string) => string;
}) {
  const { t } = useI18n();
  const a = t.dataset.analysis;
  const cols = (info?.columns ?? []).map((c) => c.name);
  const [column, setColumn] = useState(q.key_column ?? cols[0] ?? "");
  const [zeros, setZeros] = useState(q.zero_columns.includes(q.key_column ?? ""));
  const [data, setData] = useState<{ key: string; d: DatasetTrend } | null>(null);
  const key = `${workbookId}|${column}|${zeros}`;
  useEffect(() => {
    if (!column) return;
    let live = true;
    api.datasetTrend(workbookId, column, zeros).then((d) => live && setData({ key, d }), () => {});
    return () => { live = false; };
  }, [workbookId, column, zeros, key]);
  const d = data && data.key === key ? data.d : null;
  const pts = (d?.points ?? []).filter((p) => p.avg !== null);
  const lo = pts.length ? pts.reduce((m, p) => (p.avg! < m.avg! ? p : m)) : null;
  const hi = pts.length ? pts.reduce((m, p) => (p.avg! > m.avg! ? p : m)) : null;
  return (
    <section className={card}>
      <div className="mb-2 flex flex-wrap items-center gap-3">
        <h2 className="text-sm font-medium text-zinc-200">{a.trend}</h2>
        <label className="flex items-center gap-1.5 text-xs text-zinc-400">{a.column}
          <select value={column} onChange={(e) => { setColumn(e.target.value); setZeros(q.zero_columns.includes(e.target.value)); }} className={select}>
            {cols.map((c) => <option key={c} value={c}>{words(c)}</option>)}
          </select>
        </label>
        <label className="flex items-center gap-1.5 text-xs text-zinc-400">
          <input type="checkbox" checked={zeros} onChange={(e) => setZeros(e.target.checked)} />{a.excludeZeros}
        </label>
      </div>
      <div className="h-64">
        {d ? (
          <ResponsiveContainer>
            <LineChart data={pts.map((p) => ({ layer: p.layer, avg: p.avg }))}>
              <CartesianGrid stroke={grid} strokeDasharray="3 3" vertical={false} />
              <XAxis dataKey="layer" {...axis} minTickGap={16} /><YAxis {...axis} width={70} domain={["auto", "auto"]} />
              {tip}<Line dataKey="avg" name={a.avg} stroke={color} strokeWidth={1.5} dot={false} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
        ) : <div className="grid h-full place-items-center"><Loader2 className="size-5 animate-spin text-zinc-500" /></div>}
      </div>
      {lo && hi && (
        <p className="mt-2 text-xs text-zinc-400">
          {a.lowest}：layer {lo.layer} = <b className="text-zinc-100">{fmt(lo.avg, t.locale)}</b>
          <span className="ml-4">{a.highest}：layer {hi.layer} = <b className="text-zinc-100">{fmt(hi.avg, t.locale)}</b></span>
        </p>
      )}
    </section>
  );
}

function CompareCard({ workbookId, q, words, axis, tip, color, grid }: ChartBits & {
  workbookId: string; q: DatasetQuality; words: (n: string) => string;
}) {
  const { t } = useI18n();
  const a = t.dataset.analysis;
  const [by, setBy] = useState(q.groups[0].column);
  const [column, setColumn] = useState(q.key_column ?? q.columns[0]?.name ?? "");
  const [data, setData] = useState<{ key: string; d: DatasetCompare } | null>(null);
  const zeros = q.zero_columns.includes(column);
  const key = `${workbookId}|${by}|${column}`;
  useEffect(() => {
    let live = true;
    api.datasetCompare(workbookId, by, column, zeros).then((d) => live && setData({ key, d }), () => {});
    return () => { live = false; };
  }, [workbookId, by, column, zeros, key]);
  const d = data && data.key === key ? data.d : null;
  return (
    <section className={card}>
      <div className="mb-2 flex flex-wrap items-center gap-3">
        <h2 className="text-sm font-medium text-zinc-200">{a.compare}</h2>
        <label className="flex items-center gap-1.5 text-xs text-zinc-400">{a.by}
          <select value={by} onChange={(e) => setBy(e.target.value)} className={select}>
            {q.groups.map((g) => <option key={g.column} value={g.column}>{words(g.column)}</option>)}
          </select>
        </label>
        <label className="flex items-center gap-1.5 text-xs text-zinc-400">{a.column}
          <select value={column} onChange={(e) => setColumn(e.target.value)} className={select}>
            {q.columns.map((c) => <option key={c.name} value={c.name}>{words(c.name)}</option>)}
          </select>
        </label>
      </div>
      <div className="h-52">
        {d ? (
          <ResponsiveContainer>
            <BarChart data={d.groups.map((g) => ({ value: fmt(g.value, t.locale), avg: g.avg, rows: g.rows }))}>
              <CartesianGrid stroke={grid} strokeDasharray="3 3" vertical={false} />
              <XAxis dataKey="value" {...axis} /><YAxis {...axis} width={70} />
              {tip}<Bar dataKey="avg" name={a.avg} fill={color} radius={[4, 4, 0, 0]} maxBarSize={48} isAnimationActive={false} />
            </BarChart>
          </ResponsiveContainer>
        ) : <div className="grid h-full place-items-center"><Loader2 className="size-5 animate-spin text-zinc-500" /></div>}
      </div>
      {d && <p className="mt-1 text-xs text-zinc-500">{d.groups.map((g) => `${fmt(g.value, t.locale)}: ${g.rows.toLocaleString(t.locale)} ${a.rows}`).join(" · ")}{zeros ? ` · ${a.excludeZeros}` : ""}</p>}
    </section>
  );
}
