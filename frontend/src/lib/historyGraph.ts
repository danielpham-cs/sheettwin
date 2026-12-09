import type { HistoryRecord, Workbook } from "./api";

/**
 * A file's history as a git-style graph, newest row first.
 *
 * - Lane 0 is the main line: the file's versions, each joined to the version before it.
 * - Every record grows on a branch. An analysis forks from the version it was computed on; one continued from an
 *   earlier analysis ("continue from here") grows on that analysis's branch, or forks from it when the branch
 *   already went on. A change (correction, revert, edit) forks from the version it was made on and, once applied,
 *   merges back into the main line at the version it became.
 * - Lanes are reused once a branch has ended, as `git log --graph` does.
 */

export type GraphNode = {
  key: string;
  row: number;
  lane: number;
  /** The branch the node is on (-1: the main line). */
  chain: number;
  version?: Workbook;
  record?: HistoryRecord;
  /** An applied change whose version already existed (its contents brought an earlier version back): no merge line. */
  mergedInto?: Workbook;
  /** An analysis continued from one made on another version (reapplied): drawn on its own branch. */
  continuesFrom?: HistoryRecord;
};

export type EdgeKind = "main" | "branch" | "fork" | "merge";
export type GraphEdge = { kind: EdgeKind; from: { row: number; lane: number }; to: { row: number; lane: number }; chain: number; lane: number; dashed?: boolean };
export type Graph = { nodes: GraphNode[]; edges: GraphEdge[]; lanes: number };

const CHANGES = new Set(["correction", "revert", "edit"]);
const at = (iso: string | null | undefined) => (iso ? Date.parse(iso) : 0) || 0;

export function layoutHistory(versions: Workbook[], records: HistoryRecord[]): Graph {
  const byVersion = new Map(versions.map((v) => [v.id, v]));
  const vtime = (v: Workbook) => at(v.first_uploaded);
  const mine = records.filter((r) => byVersion.has(r.workbook));
  const byId = new Map(mine.map((r) => [r.id, r]));

  // When a node happened. An applied change sits just below the version it became, even when (an edit applied
  // directly) it was recorded a moment after that version was stored.
  const rtime = (r: HistoryRecord) => {
    const t = at(r.created);
    const target = r.applied_as ? byVersion.get(r.applied_as) : undefined;
    const base = byVersion.get(r.workbook);
    if (target && base && vtime(target) > vtime(base) && t >= vtime(target)) return vtime(target) - 0.5;
    return t;
  };

  type Item = { key: string; time: number; version?: Workbook; record?: HistoryRecord };
  const items: Item[] = [
    ...versions.map((v) => ({ key: `v:${v.id}`, time: vtime(v), version: v })),
    ...mine.map((r) => ({ key: `r:${r.ref}`, time: rtime(r), record: r })),
  ];
  // Oldest first for the layout; ties: versions before records, then by number.
  items.sort((a, b) => a.time - b.time || (a.version ? 0 : 1) - (b.version ? 0 : 1)
    || (a.version?.version ?? a.record?.id ?? 0) - (b.version?.version ?? b.record?.id ?? 0));
  const idx = new Map(items.map((it, i) => [it.key, i]));
  const vkey = (id: string) => `v:${id}`;

  // Branches: each record joins its parent's branch when it is the parent's first continuation.
  type Chain = { id: number; keys: string[]; anchor?: string; start: number; end: number; lane: number };
  const chains: Chain[] = [];
  const chainOf = new Map<string, number>();
  const continued = new Set<number>();
  const continuesFrom = new Map<string, HistoryRecord>();
  for (const it of items) {
    const r = it.record;
    if (!r) continue;
    const p = r.parent != null ? byId.get(r.parent) : undefined;
    const i = idx.get(it.key)!;
    if (p && p.workbook === r.workbook && idx.get(`r:${p.ref}`)! < i) {
      const pc = chainOf.get(`r:${p.ref}`)!;
      if (!continued.has(p.id) && chains[pc].keys.at(-1) === `r:${p.ref}`) {
        chains[pc].keys.push(it.key); chainOf.set(it.key, pc); continued.add(p.id);
        continue;
      }
      continued.add(p.id);
      chains.push({ id: chains.length, keys: [it.key], anchor: `r:${p.ref}`, start: idx.get(`r:${p.ref}`)!, end: i, lane: 0 });
    } else {
      if (p) continuesFrom.set(it.key, p);
      const anchor = vkey(r.workbook);
      chains.push({ id: chains.length, keys: [it.key], anchor, start: idx.get(anchor)!, end: i, lane: 0 });
    }
    chainOf.set(it.key, chains.length - 1);
  }

  // Where each branch ends: its newest node, or the version an applied change became.
  const mergeOf = new Map<string, string>();
  for (const c of chains) {
    const tip = items[idx.get(c.keys.at(-1)!)!].record!;
    c.end = idx.get(c.keys.at(-1)!)!;
    if (CHANGES.has(tip.kind) && tip.status === "approved" && tip.applied_as && byVersion.has(tip.applied_as)) {
      const m = idx.get(vkey(tip.applied_as))!;
      if (m > c.end) { c.end = m; mergeOf.set(`r:${tip.ref}`, vkey(tip.applied_as)); }
    }
  }

  // Lanes: the lowest one free since the branch's fork point.
  const laneEnd: number[] = [];
  for (const c of [...chains].sort((a, b) => a.start - b.start || a.id - b.id)) {
    // A branch that ends at a version (merging into it) frees its lane for one forking from that same version.
    const fromVersion = !!c.anchor?.startsWith("v:");
    let lane = laneEnd.findIndex((e) => e < c.start || (fromVersion && e === c.start));
    if (lane < 0) { lane = laneEnd.length; laneEnd.push(c.end); } else laneEnd[lane] = c.end;
    c.lane = lane + 1;
  }

  const n = items.length;
  const row = (key: string) => n - 1 - idx.get(key)!;
  const laneOf = (key: string) => (key.startsWith("v:") ? 0 : chains[chainOf.get(key)!].lane);
  const nodes: GraphNode[] = items.map((it) => {
    const r = it.record;
    const node: GraphNode = { key: it.key, row: row(it.key), lane: laneOf(it.key), chain: r ? chainOf.get(it.key)! : -1, version: it.version, record: r };
    if (r && CHANGES.has(r.kind) && r.status === "approved" && r.applied_as && !mergeOf.has(it.key)) node.mergedInto = byVersion.get(r.applied_as);
    if (continuesFrom.has(it.key)) node.continuesFrom = continuesFrom.get(it.key);
    return node;
  }).sort((a, b) => a.row - b.row);

  const edges: GraphEdge[] = [];
  const at_ = (key: string) => ({ row: row(key), lane: laneOf(key) });
  // The main line: each version to the one before it (or, if that one is gone, to the next older version).
  const vs = [...versions].sort((a, b) => idx.get(vkey(a.id))! - idx.get(vkey(b.id))!);
  vs.forEach((v, i) => {
    const prev = v.previous && byVersion.has(v.previous) ? v.previous : vs[i - 1]?.id;
    if (prev && prev !== v.id && idx.get(vkey(prev))! < idx.get(vkey(v.id))!) {
      edges.push({ kind: "main", from: at_(vkey(prev)), to: at_(vkey(v.id)), chain: -1, lane: 0 });
    }
  });
  for (const c of chains) {
    if (c.anchor) edges.push({ kind: "fork", from: at_(c.anchor), to: at_(c.keys[0]), chain: c.id, lane: c.lane });
    for (let i = 1; i < c.keys.length; i++) edges.push({ kind: "branch", from: at_(c.keys[i - 1]), to: at_(c.keys[i]), chain: c.id, lane: c.lane });
    const tip = c.keys.at(-1)!;
    const m = mergeOf.get(tip);
    if (m) edges.push({ kind: "merge", from: at_(tip), to: at_(m), chain: c.id, lane: c.lane });
  }
  return { nodes, edges, lanes: laneEnd.length + 1 };
}
