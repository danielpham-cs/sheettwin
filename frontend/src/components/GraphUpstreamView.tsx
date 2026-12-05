"use client";

import { Background, Controls, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import { ArrowLeft, ChevronDown, ChevronRight, Crosshair, Loader2, Network, X } from "lucide-react";
import { useEffect, useState } from "react";
import { api, type GraphCell, type GraphPage } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { useTheme } from "@/lib/theme";

const PAGE_SIZE = 24;
const GRAPH_PAGE_SIZE = 8;
const button = "inline-flex items-center gap-2 rounded-lg border border-white/10 px-3 py-1.5 text-sm hover:bg-white/5 disabled:opacity-40";

function usePage<T>(fetchPage: (id: string, params: URLSearchParams, signal: AbortSignal) => Promise<T>,
                    workbook: string, query: string | null) {
  const key = JSON.stringify([workbook, query]);
  const [response, setResponse] = useState<{ key: string; data?: T; error?: string }>();
  useEffect(() => {
    if (query === null) return;
    const request = new AbortController();
    fetchPage(workbook, new URLSearchParams(query), request.signal)
      .then((data) => { if (!request.signal.aborted) setResponse({ key, data }); })
      .catch((error: Error) => { if (!request.signal.aborted) setResponse({ key, error: error.message }); });
    return () => request.abort();
  }, [fetchPage, key, workbook, query]);
  return response?.key === key ? response : undefined;
}

function PageStatus({ error }: { error?: string }) {
  return error
    ? <p role="alert" className="text-sm text-rose-300">{error}</p>
    : <Loader2 role="status" className="size-5 animate-spin text-blue-300" />;
}

function Pagination({ page, data, onPage, label }: {
  page: number; data: GraphPage<unknown>; onPage: (page: number) => void; label?: string;
}) {
  const { t } = useI18n();
  if (!page && !data.more) return null;
  return (
    <div className="flex items-center gap-2" role={label ? "group" : undefined} aria-label={label}>
      {label && <span className="text-xs text-zinc-400">{label}</span>}
      <button className={button} disabled={!page} onClick={() => onPage(page - 1)}>{t.graph.resultView.previous}</button>
      <button className={button} disabled={!data.more} onClick={() => onPage(page + 1)}>{t.graph.resultView.next}</button>
    </div>
  );
}

function CellLabel({ cell }: { cell: GraphCell }) {
  return (
    <span className="min-w-0 flex-1 text-left">
      <span className="block truncate text-sm text-zinc-100" title={cell.label}>{cell.label}</span>
      {cell.label !== cell.id && <span className="block break-all font-mono text-xs text-zinc-400">{cell.id}</span>}
    </span>
  );
}

export function GraphOutputPicker({ workbook, sheets, onOpen, onClose }: {
  workbook: string; sheets: string[]; onOpen: (cell: string) => void; onClose: () => void;
}) {
  const { t } = useI18n();
  const s = t.graph.resultView;
  const [draft, setDraft] = useState("");
  return (
    <aside aria-label={s.outputs} className="absolute inset-y-0 right-0 z-20 w-full max-w-[22rem] overflow-auto border-l border-white/10 bg-zinc-950 p-4 shadow-xl">
      <div className="mb-4 flex justify-end">
        <button className={button} aria-label={s.close} onClick={onClose}><X className="size-4" /></button>
      </div>
      <form className="mb-4 flex gap-2" onSubmit={(event) => {
        event.preventDefault();
        if (draft.trim()) onOpen(draft.trim());
      }}>
        <input className="field min-w-0 flex-1 rounded-lg px-3 py-2 text-sm" value={draft}
          onChange={(event) => setDraft(event.target.value)} aria-label={t.graph.tracePlaceholder}
          placeholder={t.graph.tracePlaceholder} />
        <button className={`${button} shrink-0`} disabled={!draft.trim()}>{s.go}</button>
      </form>
      <Outputs workbook={workbook} sheets={sheets} onOpen={onOpen} />
    </aside>
  );
}

type Props = {
  workbook: string;
  initialCell: string;
  onOverview: () => void;
  onChooseAnother: () => void;
  onTrace: (cell: string) => void;
};

export function GraphUpstreamView({ workbook, initialCell, onOverview, onChooseAnother, onTrace }: Props) {
  const { t } = useI18n();
  const s = t.graph.resultView;
  const [path, setPath] = useState<GraphCell[]>([]);
  const cell = path.at(-1)?.id ?? initialCell;

  function open(target: GraphCell, source: GraphCell) {
    const current = [...path.slice(0, -1), target];
    const index = current.findIndex((node) => node.id === source.id);
    setPath(index >= 0 ? current.slice(0, index + 1) : [...current, source]);
  }

  return (
    <section className="flex min-h-0 min-w-0 flex-1 flex-col">
      <div className="flex flex-wrap items-center gap-2 border-b border-white/10 p-3">
        <button className={button} onClick={onOverview}><Network className="size-4" />{t.graph.overview}</button>
        <button className={button} onClick={onChooseAnother}>{s.outputs}</button>
        {path.length > 1 && (
          <button className={button} onClick={() => setPath(path.slice(0, -1))}>
            <ArrowLeft className="size-4" />{s.back}
          </button>
        )}
      </div>
      <DirectSources key={cell} workbook={workbook} cell={cell} downstream={path.slice(0, -1)}
        onOpen={open} onTrace={onTrace} />
    </section>
  );
}

function Outputs({ workbook, sheets, onOpen }: { workbook: string; sheets: string[]; onOpen: (cell: string) => void }) {
  const { t } = useI18n();
  const s = t.graph.resultView;
  const [sheet, setSheet] = useState("");
  const [page, setPage] = useState(0);
  const params = new URLSearchParams({ offset: String(page * PAGE_SIZE) });
  if (sheet) params.set("sheet", sheet);
  const result = usePage(api.graphOutputs, workbook, params.toString());
  const data = result?.data;
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-zinc-200">{s.outputs}</h3>
        {sheets.length > 1 && (
          <select className="field max-w-full rounded-lg px-2 py-1.5 text-sm" aria-label={t.graph.sheet} value={sheet}
            onChange={(event) => { setSheet(event.target.value); setPage(0); }}>
            <option value="">{t.graph.allSheets}</option>
            {sheets.map((name) => <option key={name}>{name}</option>)}
          </select>
        )}
      </div>
      {!data ? <PageStatus error={result?.error} /> : !data.items.length ? (
        <p className="text-sm text-zinc-400">{s.noOutputs}</p>
      ) : (
        <>
          <ul className="grid gap-2">
            {data.items.map((cell) => (
              <li key={cell.id}>
                <button className={`${button} w-full py-2.5`} onClick={() => onOpen(cell.id)}>
                  <CellLabel cell={cell} /><ChevronRight className="size-4 shrink-0 text-zinc-500" />
                </button>
              </li>
            ))}
          </ul>
          <Pagination page={page} data={data} onPage={setPage} />
        </>
      )}
    </>
  );
}

type TraceNodeData = {
  label: string;
  detail?: string;
  formula?: string | null;
  issues?: number;
  active?: boolean;
  expanded?: boolean;
  onOpen?: () => void;
  ariaLabel?: string;
};
type TraceNode = Node<TraceNodeData, "trace">;
const WIDTH = 224;
const HEIGHT = 72;
const COLUMN = 310;
const ROW = 92;

function TraceNodeView({ data }: NodeProps<TraceNode>) {
  const { t } = useI18n();
  const content = (
    <>
      <span className="flex items-center justify-between gap-1 text-xs text-zinc-400">
        <span className="truncate">{data.detail}</span>
        {data.expanded !== undefined && (data.expanded
          ? <ChevronDown className="size-3.5 shrink-0" /> : <ChevronRight className="size-3.5 shrink-0" />)}
      </span>
      <span className="block truncate font-medium text-zinc-100">{data.label}</span>
      {data.formula && <span className="block truncate font-mono text-xs text-zinc-400">{data.formula}</span>}
      {!!data.issues && <span className="block text-xs text-rose-300">{t.graph.resultView.issues(data.issues)}</span>}
    </>
  );
  const frame = `flex size-full flex-col justify-center rounded-lg border px-3 text-left text-sm shadow-lg ${data.active
    ? "border-emerald-400/60 bg-zinc-900 ring-1 ring-emerald-400/20" : "border-white/15 bg-zinc-900"}`;
  return (
    <div style={{ width: WIDTH, height: HEIGHT }}>
      <Handle type="target" position={Position.Left} className="!border-0 !bg-blue-400" />
      {data.onOpen ? (
        <button type="button" title={data.label} aria-label={data.ariaLabel} aria-expanded={data.expanded}
          onClick={data.onOpen} className={`nodrag ${frame} hover:border-blue-400`}>{content}</button>
      ) : <div title={data.label} className={frame}>{content}</div>}
      <Handle type="source" position={Position.Right} className="!border-0 !bg-blue-400" />
    </div>
  );
}

const nodeTypes = { trace: TraceNodeView };

function DirectSources({ workbook, cell, downstream, onOpen, onTrace }: {
  workbook: string; cell: string; downstream: GraphCell[];
  onOpen: (target: GraphCell, source: GraphCell) => void; onTrace: (cell: string) => void;
}) {
  const { t } = useI18n();
  const [theme] = useTheme();
  const s = t.graph.resultView;
  const [page, setPage] = useState(0);
  const [expanded, setExpanded] = useState<string>();
  const [sourcePage, setSourcePage] = useState(0);
  const query = new URLSearchParams({ cell, offset: String(page * GRAPH_PAGE_SIZE), limit: String(GRAPH_PAGE_SIZE) });
  const result = usePage(api.graphGroups, workbook, query.toString());
  const data = result?.data;
  const groupId = (group: { sheet: string; field_id: number | null }) => `group:${JSON.stringify([group.sheet, group.field_id])}`;
  const group = data?.items.find((part) => groupId(part) === expanded);
  const params = group && data ? new URLSearchParams({
    cell: data.target.id, source_sheet: group.sheet, offset: String(sourcePage * GRAPH_PAGE_SIZE), limit: String(GRAPH_PAGE_SIZE),
  }) : null;
  if (params && group?.field_id != null) params.set("field_id", String(group.field_id));
  const members = usePage(api.graphSources, workbook, params?.toString() ?? null);

  if (!data) return <div className="p-4"><PageStatus error={result?.error} /></div>;
  const middle = Math.max(0, (data.items.length + (members?.data?.items.length ?? 0) - 1) * ROW / 2);
  const nodes: TraceNode[] = [];
  const edges: Edge[] = [];
  function addNode(id: string, x: number, y: number, data: TraceNodeData) {
    nodes.push({ id, type: "trace", position: { x, y }, data });
  }
  function connect(source: string, target: string, grouped = false) {
    const color = theme === "light" ? "#3b5689" : "#87a9ef";
    edges.push({
      id: JSON.stringify([source, target]), source, target,
      markerEnd: { type: MarkerType.ArrowClosed, color },
      style: { stroke: color, strokeWidth: 1.7, strokeDasharray: grouped ? "5 4" : undefined },
    });
  }

  const current = `path:${data.target.id}`;
  addNode(current, 2 * COLUMN, middle, {
    label: data.target.label, detail: data.target.id, formula: data.target.formula, active: true,
  });
  let previous = current;
  [...downstream].reverse().forEach((node, index) => {
    const id = `path:${node.id}`;
    addNode(id, (index + 3) * COLUMN, middle, { label: node.label, detail: node.id, formula: node.formula });
    connect(previous, id);
    previous = id;
  });
  let sourceRow = 0;
  for (const part of data.items) {
    const id = groupId(part);
    addNode(id, COLUMN, sourceRow++ * ROW, {
      label: part.field ? [part.table_name, part.field].filter(Boolean).join(" · ") : part.sheet || s.unresolved,
      detail: part.field ? `${part.sheet} · ${s.cells(part.cells)}` : s.cells(part.cells),
      issues: part.issues,
      expanded: expanded === id,
      onOpen: () => { setExpanded(expanded === id ? undefined : id); setSourcePage(0); },
    });
    if (expanded !== id || !members?.data) {
      connect(id, current, true);
      continue;
    }
    for (const source of members.data.items) {
      const sourceId = `source:${source.id}`;
      addNode(sourceId, COLUMN, sourceRow++ * ROW, {
        label: source.label, detail: source.id, formula: source.formula, issues: source.issues,
        ariaLabel: t.graph.traceThis(source.id),
        onOpen: source.exists_in_workbook && source.id !== data.target.id
          ? () => onOpen(data.target, source) : undefined,
      });
      connect(sourceId, current);
    }
  }
  return (
    <>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 px-3 py-2">
        <h3 className="text-sm font-semibold text-zinc-200">{s.directSources}</h3>
        {!data.items.length && <span className="text-sm text-zinc-400">{s.noSources}</span>}
        <Pagination page={page} data={data} onPage={(next) => { setExpanded(undefined); setPage(next); }} />
        {group && (members?.data
          ? <Pagination page={sourcePage} data={members.data} onPage={setSourcePage} label={s.sourcePages} />
          : <PageStatus error={members?.error} />)}
        <button className={`${button} ml-auto`} onClick={() => onTrace(data.target.id)}>
          <Crosshair className="size-4" />{t.graph.trace}
        </button>
      </div>
      <div className="min-h-[260px] flex-1">
        <ReactFlow
          key={JSON.stringify([cell, page, expanded, sourcePage, !!members?.data])}
          nodes={nodes} edges={edges} nodeTypes={nodeTypes} colorMode={theme}
          fitView fitViewOptions={{ padding: 0.16, maxZoom: 1.05, minZoom: 0.15 }} minZoom={0.15}
          nodesDraggable={false} nodesConnectable={false} proOptions={{ hideAttribution: true }}
        >
          <Background gap={22} size={1} />
          <Controls showInteractive={false} position="bottom-right" />
        </ReactFlow>
      </div>
    </>
  );
}
