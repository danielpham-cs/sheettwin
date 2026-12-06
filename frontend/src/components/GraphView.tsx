"use client";

import dagre from "@dagrejs/dagre";
import {
  Background, BackgroundVariant, Controls, Handle, MarkerType, Position, ReactFlow,
  type Edge, type Node, type NodeProps,
} from "@xyflow/react";
import { AlertTriangle, Crosshair, Layers, Loader2, MessageSquareText, Network, Search, X } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { useEffect, useMemo, useState } from "react";
import { api, type GraphData, type GraphNode, type NodeKind } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { useTheme } from "@/lib/theme";
import { GraphOutputPicker, GraphUpstreamView } from "./GraphUpstreamView";

const NODE_W = 210;
const NODE_H = 62;

const KIND: Record<NodeKind, { color: string; ring: string; dot: string }> = {
  param: { color: "var(--color-violet-400)", ring: "ring-violet-400/40", dot: "bg-violet-400" },
  input: { color: "var(--color-cyan-400)", ring: "ring-cyan-400/40", dot: "bg-cyan-400" },
  formula: { color: "var(--color-indigo-400)", ring: "ring-indigo-400/30", dot: "bg-indigo-400" },
  output: { color: "var(--color-emerald-400)", ring: "ring-emerald-400/40", dot: "bg-emerald-400" },
};
// KIND colors are CSS variables (globals.css darkens them in light mode); severity and edge colors go into hex
// alpha suffixes and SVG markers, so they are picked per theme here.
const SEV_COLOR = { high: "#fb7185", medium: "#fbbf24", low: "#a1a1aa" };
const SEV_TEXT_LIGHT = { high: "#be123c", medium: "#b45309", low: "#52525b" };

type BlockData = GraphNode & { dim: boolean; selected: boolean };
type BlockNode = Node<BlockData, "block">;

function BlockNodeView({ data }: NodeProps<BlockNode>) {
  const { t } = useI18n();
  const k = KIND[data.kind];
  return (
    <div
      title={data.label}
      style={{ width: NODE_W, height: NODE_H, opacity: data.dim ? 0.18 : 1 }}
      className={`relative flex flex-col justify-center rounded-lg border bg-zinc-900/90 px-3.5 py-2 shadow-xl transition-all duration-200
        ${data.selected ? "border-white/40 ring-2 " + k.ring : "border-white/10"}
        ${data.focus ? "shadow-[0_0_40px_-4px] ring-2 ring-blue-400/70" : ""}`}
    >
      <span className="absolute inset-y-2 left-0 w-1 rounded-r-full" style={{ background: k.color }} />
      <Handle type="target" position={Position.Left} className="!size-2 !border-0 !bg-white/30" />
      <div className="flex items-center gap-2">
        <span className="shrink-0 whitespace-nowrap text-xs font-medium uppercase tracking-wide" style={{ color: k.color }}>{t.graph.kinds[data.kind]}</span>
        {data.cells > 1 && <span className="shrink-0 rounded bg-white/5 px-1 font-mono text-xs text-zinc-400">×{data.cells}</span>}
        <span className="ml-auto truncate font-mono text-xs text-zinc-500">{data.range}</span>
      </div>
      <div className="mt-0.5 truncate font-mono text-[12.5px] text-zinc-100">{data.label}</div>
      {data.issues && (
        <span
          className="absolute -right-2 -top-2 flex items-center gap-0.5 rounded-full px-1.5 py-0.5 text-xs font-semibold text-night shadow-lg"
          style={{ background: SEV_COLOR[data.issues.severity] }}
        >
          <AlertTriangle className="size-2.5" />
          {data.issues.count}
        </span>
      )}
      <Handle type="source" position={Position.Right} className="!size-2 !border-0 !bg-white/30" />
    </div>
  );
}

const nodeTypes = { block: BlockNodeView };

function layout(data: GraphData): Record<string, { x: number; y: number }> {
  const g = new dagre.graphlib.Graph();
  g.setGraph({ rankdir: "LR", nodesep: 16, ranksep: 56, marginx: 20, marginy: 20 });
  g.setDefaultEdgeLabel(() => ({}));
  data.nodes.forEach((n) => g.setNode(n.id, { width: NODE_W, height: NODE_H }));
  data.edges.forEach((e) => g.setEdge(e.source, e.target));
  dagre.layout(g);
  return Object.fromEntries(data.nodes.map((n) => {
    const p = g.node(n.id);
    return [n.id, { x: p.x - NODE_W / 2, y: p.y - NODE_H / 2 }];
  }));
}

/** Every node upstream or downstream of id (the whole calculation chain through it). */
function chainOf(id: string, edges: GraphData["edges"]): Set<string> {
  const out = new Set([id]);
  for (const [from, to] of [["target", "source"], ["source", "target"]] as const) {
    const stack = [id];
    while (stack.length) {
      const cur = stack.pop()!;
      for (const e of edges) {
        if (e[from] === cur && !out.has(e[to])) { out.add(e[to]); stack.push(e[to]); }
      }
    }
  }
  return out;
}

type Props = {
  workbookId: string | null;
  sheets: string[];
  focusCell: string | null;
  onFocusChange: (cell: string | null) => void;
  onAsk: (cell: string) => void;
};

export function GraphView({ workbookId, sheets, focusCell, onFocusChange, onAsk }: Props) {
  const [groupedCell, setGroupedCell] = useState<string | null>(null);
  const [showOutputs, setShowOutputs] = useState(false);
  const [shownSheet, setShownSheet] = useState("");
  const sheet = !focusCell && sheets.includes(shownSheet) ? shownSheet : "";
  const key = JSON.stringify([workbookId, focusCell, sheet]);
  const [result, setResult] = useState<{ key: string; data?: GraphData; error?: string } | null>(null);
  const [hovered, setHovered] = useState<string | null>(null);
  const [selected, setSelected] = useState<{ key: string; id: string } | null>(null);
  const [draft, setDraft] = useState("");
  const { t } = useI18n();
  const [theme] = useTheme();

  useEffect(() => {
    if (!workbookId || groupedCell) return;
    const request = new AbortController();
    api.graph(workbookId, focusCell ?? undefined, sheet || undefined, request.signal)
      .then((data) => !request.signal.aborted && setResult({ key, data }))
      .catch((e) => !request.signal.aborted && setResult({ key, error: e.message }));
    return () => request.abort();
  }, [workbookId, focusCell, key, sheet, groupedCell]);

  const current = result?.key === key ? result : null;
  const data = current?.data ?? null;
  const positions = useMemo(() => (data ? layout(data) : {}), [data]);
  const lit = useMemo(() => (data && hovered ? chainOf(hovered, data.edges) : null), [data, hovered]);
  const selectedNode = data?.nodes.find((n) => selected?.key === key && n.id === selected.id) ?? null;

  const nodes: BlockNode[] = useMemo(() => (data?.nodes ?? []).map((n) => ({
    id: n.id,
    type: "block",
    position: positions[n.id],
    data: { ...n, dim: !!lit && !lit.has(n.id), selected: n.id === selectedNode?.id },
  })), [data, positions, lit, selectedNode]);

  const maxW = Math.max(1, ...(data?.edges.map((e) => e.weight) ?? [1]));
  const edges: Edge[] = useMemo(() => (data?.edges ?? []).map((e) => {
    const on = !!lit && lit.has(e.source) && lit.has(e.target);
    const color = theme === "light" ? (on ? "#2563eb" : "rgba(0,0,0,0.25)") : (on ? "#60a5fa" : "rgba(255,255,255,0.22)");
    return {
      id: `${e.source}->${e.target}`,
      source: e.source,
      target: e.target,
      animated: on,
      style: { stroke: color, strokeWidth: 1.2 + 2.2 * Math.log1p(e.weight) / Math.log1p(maxW), opacity: lit && !on ? 0.12 : 1 },
      markerEnd: { type: MarkerType.ArrowClosed, color, width: 16, height: 16 },
    };
  }), [data, lit, maxW, theme]);

  const issueCount = data?.nodes.reduce((s, n) => s + (n.issues ? 1 : 0), 0) ?? 0;

  function startGrouped(cell: string) {
    setSelected(null);
    setShowOutputs(false);
    setGroupedCell(cell);
  }

  if (groupedCell && workbookId) {
    return <GraphUpstreamView key={JSON.stringify([workbookId, groupedCell])} workbook={workbookId} initialCell={groupedCell}
      onOverview={() => { setGroupedCell(null); onFocusChange(null); }}
      onChooseAnother={() => { setGroupedCell(null); setShowOutputs(true); onFocusChange(null); }}
      onTrace={(cell) => { setGroupedCell(null); onFocusChange(cell); }} />;
  }

  return (
    <div className="relative flex min-h-0 min-w-0 flex-1">
      <div className="relative min-w-0 flex-1">
        {/* Toolbar */}
        <div className="absolute left-4 right-4 top-4 z-10 flex flex-wrap items-center gap-3">
          <div className="flex rounded-lg border border-white/10 bg-zinc-900/80 p-1">
            {[
              { on: !focusCell, label: t.graph.overview, icon: Network, click: () => { setShowOutputs(false); onFocusChange(null); } },
              { on: showOutputs, label: t.graph.resultView.title, icon: Layers, click: () => setShowOutputs(!showOutputs) },
              { on: !!focusCell, label: t.graph.trace, icon: Crosshair, click: () => onFocusChange(focusCell ?? selectedNode?.anchor ?? data?.nodes[0]?.anchor ?? null) },
            ].map(({ on, label, icon: Icon, click }) => (
              <button
                key={label}
                onClick={click}
                className={`flex items-center gap-1.5 rounded-md px-3 py-1.5 text-sm transition ${on ? "bg-white/10 text-white" : "text-zinc-400 hover:text-white"}`}
              >
                <Icon className="size-4" />{label}
              </button>
            ))}
          </div>
          {!focusCell && sheets.length > 1 && (
            <select
              value={sheet}
              onChange={(event) => setShownSheet(event.target.value)}
              aria-label={t.graph.sheet}
              className="field max-w-48 rounded-lg bg-zinc-900/80 px-2 py-2 text-sm text-zinc-100"
            >
              <option value="">{t.graph.allSheets}</option>
              {sheets.map((name) => <option key={name} value={name}>{name}</option>)}
            </select>
          )}
          <form
            onSubmit={(e) => { e.preventDefault(); if (draft.trim()) { onFocusChange(draft.trim()); setDraft(""); } }}
            className="field flex items-center gap-2 rounded-lg bg-zinc-900/80 px-3 py-2 text-sm"
          >
            <Search className="size-4 text-zinc-500" />
            <input
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              aria-label={t.graph.tracePlaceholder}
              placeholder={focusCell ?? t.graph.tracePlaceholder}
              className="w-52 bg-transparent font-mono text-zinc-100 outline-none placeholder:font-sans placeholder:text-zinc-500"
            />
          </form>
          {data && (
            <span className="text-xs text-zinc-500">
              {focusCell ? t.graph.traceInfo(focusCell) : ""}
              {t.graph.counts(data.nodes.length, data.edges.length)}
              {issueCount > 0 && <> · <span className="text-rose-300">{t.graph.issueNodes(issueCount)}</span></>}

            </span>
          )}
          {data?.truncated && (
            <p className="w-full rounded-md border border-amber-400/20 bg-zinc-900/95 px-2.5 py-1.5 text-xs text-amber-200" role="status">
              {data.mode === "overview"
                ? t.graph.overviewLimited(data.total_nodes ?? data.nodes.length, data.total_edges ?? data.edges.length)
                : t.graph.truncated}
            </p>
          )}
        </div>

        {/* Legend */}
        <div className="absolute bottom-4 left-4 z-10 flex flex-wrap gap-3 rounded-lg border border-white/10 bg-zinc-900/80 px-4 py-2 text-xs text-zinc-400">
          {(Object.keys(KIND) as NodeKind[]).map((kind) => (
            <span key={kind} className="flex items-center gap-1.5"><span className={`size-2 rounded-full ${KIND[kind].dot}`} />{t.graph.kinds[kind]}</span>
          ))}
          <span className="flex items-center gap-1.5"><AlertTriangle className="size-3 text-rose-300" />{t.graph.hasIssue}</span>
          <span className="text-zinc-600">{t.graph.thickness}</span>
        </div>

        {!workbookId ? (
          <div className="grid h-full place-items-center text-sm text-zinc-500">{t.graph.empty}</div>
        ) : current?.error ? (
          <div className="grid h-full place-items-center px-6 text-center text-sm text-rose-200">{current.error}</div>
        ) : !data ? (
          <div className="grid h-full place-items-center"><Loader2 className="size-8 animate-spin text-blue-300" /></div>
        ) : !data.nodes.length ? (
          <div className="grid h-full place-items-center px-6 text-center text-sm text-zinc-500">{t.graph.noDependencies}</div>
        ) : (
          <ReactFlow
            key={key}
            nodes={nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            colorMode={theme}
            fitView
            fitViewOptions={{ padding: 0.08 }}
            minZoom={0.15}
            nodesConnectable={false}
            proOptions={{ hideAttribution: true }}
            onNodeMouseEnter={(_, n) => setHovered(n.id)}
            onNodeMouseLeave={() => setHovered(null)}
            onNodeClick={(_, n) => setSelected({ key, id: n.id })}
            onPaneClick={() => setSelected(null)}
            style={{ background: "transparent" }}
          >
            <Background variant={BackgroundVariant.Dots} gap={22} size={1} color={theme === "light" ? "rgba(0,0,0,0.12)" : "rgba(255,255,255,0.07)"} />
            <Controls showInteractive={false} position="bottom-right" />
          </ReactFlow>
        )}
      </div>

      {showOutputs && workbookId && (
        <GraphOutputPicker workbook={workbookId} sheets={sheets} onOpen={startGrouped} onClose={() => setShowOutputs(false)} />
      )}

      {/* Detail panel */}
      <AnimatePresence>
        {selectedNode && (
          <motion.aside
            initial={{ x: 24, opacity: 0 }}
            animate={{ x: 0, opacity: 1 }}
            exit={{ x: 24, opacity: 0 }}
            transition={{ type: "spring", stiffness: 380, damping: 34 }}
            className="w-80 shrink-0 overflow-y-auto border-l border-white/10 bg-zinc-950/80 p-5"
          >
            <div className="flex items-start justify-between gap-2">
              <span className="text-xs font-medium uppercase tracking-wider" style={{ color: KIND[selectedNode.kind].color }}>
                {t.graph.kinds[selectedNode.kind]}{selectedNode.cells > 1 ? t.graph.cells(selectedNode.cells) : ""}
              </span>
              <button onClick={() => setSelected(null)} className="rounded-lg p-1 text-zinc-500 hover:bg-white/5 hover:text-white">
                <X className="size-4" />
              </button>
            </div>
            <h3 className="mt-1 break-all font-mono text-sm text-white">{selectedNode.label}</h3>
            <p className="mt-1 font-mono text-xs text-zinc-500">{selectedNode.range}</p>

            <dl className="mt-5 space-y-3 text-sm">
              {selectedNode.example && <Field label={selectedNode.cells > 1 ? t.graph.formulaFirst : t.graph.formula} mono>{selectedNode.example}</Field>}
              {selectedNode.formula && (
                <Field label={selectedNode.cells > 1 ? t.graph.r1c1Group : selectedNode.example ? "R1C1" : t.graph.formula} mono>{selectedNode.formula}</Field>
              )}
              {selectedNode.value !== undefined && selectedNode.value !== null && <Field label={t.graph.value} mono>{String(selectedNode.value)}</Field>}
              <Field label={t.graph.upDown}>
                {t.graph.upDownCounts(data!.edges.filter((e) => e.target === selectedNode.id).length, data!.edges.filter((e) => e.source === selectedNode.id).length)}
              </Field>
              {selectedNode.issues && (
                <Field label={t.graph.issues}>
                  <div className="flex flex-wrap gap-1.5">
                    {selectedNode.issues.kinds.map((k) => (
                      <span key={k} className="rounded-md px-1.5 py-0.5 font-mono text-xs" style={{ background: `${SEV_COLOR[selectedNode.issues!.severity]}22`, color: (theme === "light" ? SEV_TEXT_LIGHT : SEV_COLOR)[selectedNode.issues!.severity] }}>{k}</span>
                    ))}
                  </div>
                </Field>
              )}
            </dl>

            <div className="mt-6 space-y-2">
              <button
                onClick={() => startGrouped(selectedNode.anchor)}
                className="flex w-full items-center justify-center gap-2 rounded-md border border-white/10 bg-white/[0.03] py-2 text-sm text-zinc-200 transition hover:bg-white/[0.07]"
              >
                <Layers className="size-4" />{t.graph.resultView.grouped}
              </button>
              {!selectedNode.focus && (
                <button
                  onClick={() => onFocusChange(selectedNode.anchor)}
                  className="flex w-full items-center justify-center gap-2 rounded-md bg-blue-600 py-2 text-sm font-medium text-snow shadow-lg transition hover:brightness-110"
                >
                  <Crosshair className="size-4" />{t.graph.traceThis(selectedNode.anchor)}
                </button>
              )}
              <button
                onClick={() => onAsk(selectedNode.anchor)}
                className="flex w-full items-center justify-center gap-2 rounded-md border border-white/10 bg-white/[0.03] py-2 text-sm text-zinc-200 transition hover:bg-white/[0.07]"
              >
                <MessageSquareText className="size-4" />{t.graph.ask}
              </button>
            </div>
          </motion.aside>
        )}
      </AnimatePresence>
    </div>
  );
}

function Field({ label, mono, children }: { label: string; mono?: boolean; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-xs text-zinc-500">{label}</dt>
      <dd className={`mt-0.5 break-all text-zinc-200 ${mono ? "rounded-lg bg-white/[0.04] px-2 py-1 font-mono text-xs" : ""}`}>{children}</dd>
    </div>
  );
}
