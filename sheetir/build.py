"""Pipeline: workbook -> SheetIR (L0..L3) -> self-checks -> SQLite."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl.formula.translate import Translator

from . import __version__, store
from .convert import as_xlsx
from .formula import STRUCTURAL_ARGS, ParsedFormula, parse_formula
from .groups import group_formulas
from .loader import CellKey, RawWorkbook, load
from .refs import Ref, addr, num_to_col, parse_ref
from .relations import Relation, extract_relations
from .store import dumps
from .structure import (
    Table, assign_field_keys, cell_in, classify_roles, detect_tables,
    field_anomalies, find_label, split_label, unique,
)
from .tablemodel import get_scorer
from .verify import NOT_UNDERSTOOD

TRIVIAL_LITERALS = {0.0, 1.0, -1.0, 2.0, 12.0, 100.0, 1000.0}


def number_text(v: float) -> str:
    """A number as written in a formula: 1700000, not 1.7e+06; 1.15, not 1.1499999999999999."""
    return str(int(v)) if float(v).is_integer() and abs(v) < 1e15 else f"{v:.15g}"

SEVERITY = {
    "inconsistent_formula": "high", "hardcoded_in_formula_column": "high", "missing_formula": "medium",
    "row_mismatch": "high", "col_mismatch": "high", "range_omits_adjacent": "high",
    "broken_ref": "high", "external_link": "high", "unknown_sheet": "high", "parse_error": "high",
    "dynamic_ref": "medium", "volatile": "low", "unresolved_ref": "medium", "unresolved_name": "medium",
    "array_formula": "low", "data_table": "high", "cycle": "high",
    "hardcoded_constant": "medium", "approximate_lookup": "medium", "orphan": "low",
}


class WorkbookResolver:
    """Resolves sheet names, defined names and structured (Table[Col]) references."""

    _STRUCT = re.compile(r"^(?P<table>[^\[\]]+)?\[(?P<body>.*)\]$")

    def __init__(self, raw: RawWorkbook):
        self._sheets = {s.lower(): s for s in raw.sheets}
        self._names = {}
        for n in raw.names:
            self._names[(n.scope, n.name.upper())] = n.refers_to
        self._tables = {}
        for t in raw.tables:
            ref = parse_ref(t.ref)
            if ref is not None:
                self._tables[t.name.upper()] = (t, ref.with_sheet(t.sheet))

    def sheet(self, name: str) -> str | None:
        return self._sheets.get(name.lower())

    def name(self, name: str, host_sheet: str) -> list[Ref] | None:
        text = self._names.get((host_sheet, name.upper())) or self._names.get((None, name.upper()))
        if text is None:
            hit = self._tables.get(name.upper())
            return [self._data_area(*hit)] if hit else None
        out = []
        for part in text.split(","):
            ref = parse_ref(part)
            if ref is None or ref.sheet is None or self.sheet(ref.sheet) is None:
                return None  # constant or formula name: not a plain range
            out.append(ref.with_sheet(self.sheet(ref.sheet)))
        return out

    def structured(self, text: str, host_sheet: str, row: int, col: int) -> list[Ref] | None:
        m = self._STRUCT.match(text)
        if not m:
            return None
        if m.group("table"):
            hit = self._tables.get(m.group("table").upper())
        else:
            hit = next(((t, r) for t, r in self._tables.values()
                        if r.sheet == host_sheet and r.contains(row, col)), None)
        if hit is None:
            return None
        tdef, area = hit
        body = m.group("body")
        this_row = body.startswith("@") or "#THIS ROW" in body.upper()
        parts = re.findall(r"\[([^\[\]]+)\]", body) or [body]
        cols = [p.lstrip("@").strip() for p in parts if not p.startswith("#")]
        data = self._data_area(tdef, area)
        if not cols:
            return [data]
        out = []
        for name in cols:
            idx = next((i for i, c in enumerate(tdef.columns) if c.upper() == name.upper()), None)
            if idx is None:
                return None
            c = area.c1 + idx
            r1, r2 = (row, row) if this_row else (data.r1, data.r2)
            out.append(Ref(area.sheet, r1, c, r2, c))
        return out

    @staticmethod
    def _data_area(tdef, area: Ref) -> Ref:
        return Ref(area.sheet, area.r1 + tdef.header_rows, area.c1, area.r2 - tdef.totals_rows, area.c2)


@dataclass
class BuildResult:
    db_path: Path
    counts: dict[str, int]
    checks: list[tuple[str, bool, str, str]]
    issues_by_kind: dict[str, int] = field(default_factory=dict)
    verification: dict | None = None  # sheetir.verify report: status, checks, coverage


def _expand(ref: Ref, cells_by_sheet: dict[str, dict[tuple[int, int], CellKey]]) -> list[CellKey]:
    """Non-empty cells covered by a reference (never materializes empty cells)."""
    sheet_cells = cells_by_sheet.get(ref.sheet, {})
    if ref.r1 is not None and ref.c1 is not None and ref.area <= len(sheet_cells):
        return [sheet_cells[(r, c)] for r in range(ref.r1, ref.r2 + 1)
                for c in range(ref.c1, ref.c2 + 1) if (r, c) in sheet_cells]
    return sorted(k for (r, c), k in sheet_cells.items() if ref.contains(r, c))


def _range_id(ref: Ref | None) -> str | None:
    """Sheet-qualified A1 text without `$` anchors, so equal ranges compare equal."""
    return None if ref is None else Ref(ref.sheet, ref.r1, ref.c1, ref.r2, ref.c2).a1()


def _locate(ref: Ref | None, tables: list[Table], axis: str = "col") -> tuple[Table | None, str | None]:
    """Table a range falls in, and the field when the range is one column of it."""
    if ref is None:
        return None, None
    for t in tables:
        top, bottom = t.top, t.bottom
        if (t.sheet == ref.sheet
                and (ref.r1 is None or (ref.r1 <= bottom and ref.r2 >= top))
                and (ref.c1 is None or (ref.c1 <= t.c2 and ref.c2 >= t.c1))):
            field = None
            if axis == "col" and ref.c1 is not None and ref.c1 == ref.c2:
                field = next((f.name for f in t.fields if f.col == ref.c1), None)
            return t, field
    return None, None


def _norm(formula: str) -> str:
    """Whitespace-insensitive, case-insensitive (outside string literals) comparison form."""
    out, in_str = [], False
    for ch in formula:
        if ch == '"':
            in_str = not in_str
        if in_str:
            out.append(ch)
        elif not ch.isspace():
            out.append(ch.upper())
    return "".join(out)


def _side_by_side_labels(t, cells) -> list[int]:
    """The label columns of a table that holds several 'label | value' pairs side by side on the same rows, as a form
    or calculator does ('Local generation: 540 | Projected load: 780'), so that each value is named after the label
    on its left rather than after one key column for the whole row. Empty unless there are at least two: a column of
    text on at least half the data rows, its labels nearly all different, with a number or formula just right of it
    on most of those rows, and either no header of its own (the pairs share a title, or a repeated 'Item') or labels
    written as labels ('Total load:', 'Next hour ='). An ordinary table, with one key column or with text columns
    under their own headers ('Product | Price | Supplier | Qty'), keeps its naming."""
    rows = list(t.data_rows())
    if len(rows) < 3:
        return []
    header = {f.col: (f.header or "").strip().lower() for f in t.fields}
    found = []
    for c in range(t.c1, t.c2):
        texts = [cells[(t.sheet, r, c)] for r in rows if (t.sheet, r, c) in cells]
        labels = [str(x.value).strip() for x in texts if x.vtype == "text" and x.value is not None and str(x.value).strip()]
        if len(labels) * 2 < len(rows) or len(labels) < len(texts) or len(set(labels)) < 0.8 * len(labels):
            continue
        valued = 0
        for r in rows:
            if (t.sheet, r, c) not in cells:
                continue
            right = next((cells[(t.sheet, r, k)] for k in range(c + 1, t.c2 + 1) if (t.sheet, r, k) in cells), None)
            valued += right is not None and right.vtype in ("number", "formula")
        if valued * 2 < len(labels):
            continue
        written = sum(1 for x in labels if x.endswith((":", "=")))
        found.append((c, written * 2 >= len(labels)))
    if len(found) < 2:
        return []
    heads = {header.get(c, "") for c, _ in found}
    shared = len(heads) == 1 or heads <= {""}
    if not shared and not all(w for _, w in found):
        return []
    return [c for c, _ in found]


def build_ir(xlsx: str | Path, db_path: str | Path, table_scorer: str = "hand", verify: bool = True,
             user_tables: dict[str, list[dict]] | None = None, ignored: list[dict] | None = None) -> BuildResult:
    """Parse `xlsx` into a SheetIR database. `table_scorer` picks how header rows are recognized:
    "hand" (hand-set weights) or "model" (classifiers trained on StatSheets). With `verify`, the database is then
    checked against the workbook re-read independently (sheetir.verify), and the report stored in its meta table.
    `user_tables` (sheet -> table specs) replaces table detection on those sheets with the user's tables.
    `ignored` ({"cell", "kind", "detail", "note"?, "at"?} each) lists issues the user marked as intended: an issue
    matching one on all three of cell, kind and detail goes to the ignored_issues table instead of issues. Formulas
    SheetIR cannot follow (sheetir.verify.NOT_UNDERSTOOD) are never ignored, so the check's coverage stays honest.
    `xlsx` may also be a .csv, .xls or .ods file: it is converted to an .xlsx first (sheetir.convert), and both the
    parse and the check read that conversion."""
    with tempfile.TemporaryDirectory() as tmp:
        book, notes = as_xlsx(Path(xlsx), Path(tmp))
        return _build(Path(xlsx), book, notes, db_path, table_scorer, verify, user_tables, ignored or [])


def _build(src: Path, book: Path, notes: list[str], db_path: str | Path, table_scorer: str, verify: bool,
           user_tables: dict[str, list[dict]] | None, ignored: list[dict]) -> BuildResult:
    raw = load(book)
    if book != src:
        raw.path, raw.sha256 = src, hashlib.sha256(src.read_bytes()).hexdigest()
    raw.warnings = notes + raw.warnings
    cells = raw.cells
    resolver = WorkbookResolver(raw)

    # ---- L1: parse formulas -------------------------------------------------
    parsed: dict[CellKey, ParsedFormula] = {}
    for ck, c in cells.items():
        if c.formula is not None:
            parsed[ck] = parse_formula(c.formula, c.sheet, c.row, c.col, resolver)
    keys = {ck: pf.key for ck, pf in parsed.items()}
    refs_of = {ck: pf.refs for ck, pf in parsed.items()}

    # ---- L2: groups, tables, references, roles -------------------------------
    groups = group_formulas(keys)
    group_of = {ck: g.group_id for g in groups for ck in g.cells}

    unknown = sorted(set(user_tables or {}) - set(raw.sheets))
    if unknown:
        raise ValueError(f"user tables name sheets that do not exist: {unknown}")
    tables = detect_tables(raw, refs_of, {g.anchor for g in groups if g.axis == "col"}, get_scorer(table_scorer),
                           user_tables)
    for t in tables:
        assign_field_keys(t, keys)

    cells_by_sheet: dict[str, dict[tuple[int, int], CellKey]] = defaultdict(dict)
    for ck in cells:
        cells_by_sheet[ck[0]][(ck[1], ck[2])] = ck

    referenced: set[CellKey] = set()
    direct_refs: set[CellKey] = set()
    ranges: dict[str, Ref] = {}
    range_members: dict[str, list[CellKey]] = {}
    edges: list[tuple] = []
    precedents: dict[CellKey, set[CellKey]] = defaultdict(set)
    for ck, pf in parsed.items():
        dst = addr(*ck)
        for ref, via in pf.refs:
            if ref.is_cell:
                src = (ref.sheet, ref.r1, ref.c1)
                edges.append(("cell", addr(*src), dst, via))
                if src in cells:
                    referenced.add(src)
                    direct_refs.add(src)
                    precedents[ck].add(src)
            else:
                rid = ref.a1()
                if rid not in ranges:
                    ranges[rid] = ref
                    range_members[rid] = _expand(ref, cells_by_sheet)
                edges.append(("range", rid, dst, via))
                referenced.update(range_members[rid])
                precedents[ck].update(range_members[rid])

    roles = classify_roles(cells, referenced)

    table_of: dict[CellKey, Table] = {}
    for t in tables:
        for r in range(t.top, t.bottom + 1):
            for c in range(t.c1, t.c2 + 1):
                table_of[(t.sheet, r, c)] = t
        # A 2-column "label | value" block whose values are referenced one by one
        # is a parameter list, not an entity table.
        value_fields = [f for f in t.fields if f.col != t.key_col]
        labelled = t.key_col is not None and all((t.sheet, r, t.key_col) in cells for r in t.data_rows())
        if labelled and len(value_fields) == 1 and value_fields[0].kind == "data":
            vals = [(t.sheet, r, value_fields[0].col) for r in t.data_rows()]
            if sum(v in direct_refs for v in vals) * 2 >= len(vals):
                t.kind = "parameter_list"

    # ---- relations: lookups and conditional aggregates --------------------------
    relations: list[Relation] = extract_relations(parsed)
    relation_rows = []
    for rel in relations:
        to_t, key_field = _locate(rel.key, tables, rel.key_axis)
        ret_t, ret_field = _locate(rel.ret, tables, rel.key_axis)
        from_t = table_of.get(rel.value_cell) if rel.value_cell else None
        from_field = next((f.name for f in from_t.fields if f.col == rel.value_cell[2]), None) if from_t else None
        relation_rows.append((
            None, addr(*rel.cell), group_of.get(rel.cell), rel.function, rel.kind, rel.match, rel.value,
            addr(*rel.value_cell) if rel.value_cell else None,
            _range_id(rel.key), _range_id(rel.ret),
            from_t.table_id if from_t else None, from_field,
            to_t.table_id if to_t else None, key_field,
            ret_field if ret_t is not None and ret_t is to_t else None,
        ))

    # ---- L3: semantic names --------------------------------------------------
    semantic: dict[CellKey, str] = {}
    params: list[tuple] = []
    taken: set[str] = set()
    names_by_cell: dict[CellKey, str] = {}
    for n in raw.names:
        refs = resolver.name(n.name, n.scope or "")
        if refs and len(refs) == 1 and refs[0].is_cell:
            names_by_cell[(refs[0].sheet, refs[0].r1, refs[0].c1)] = n.name

    def add_param(ck: CellKey, label: str | None):
        guess, unit = split_label(label) if label else (f"{ck[0]}_{num_to_col(ck[2])}{ck[1]}".lower(), None)
        name = unique(split_label(names_by_cell[ck])[0] if ck in names_by_cell else guess, taken)
        domain = next((v.rule for v in raw.validations
                       if v.sheet == ck[0] and cell_in(
                           [r.with_sheet(v.sheet) for r in map(parse_ref, v.sqref.split()) if r], *ck)), None)
        params.append((None, addr(*ck), label, name, unit, dumps(domain)))
        semantic[ck] = f"params.{name}"

    for t in tables:
        if t.kind == "parameter_list":
            vf = next(f for f in t.fields if f.col != t.key_col)
            for r in t.data_rows():
                ck = (t.sheet, r, vf.col)
                if ck in cells:
                    add_param(ck, str(cells[(t.sheet, r, t.key_col)].value))
            continue
        fname = {f.col: f.name for f in t.fields}
        # 'Local generation: 540 | Load: 780' side by side: each value is named after the label on its left
        pairs = _side_by_side_labels(t, cells)
        row_keys: dict[int | None, set[str]] = {}
        for r in t.data_rows():
            row_name: dict[int | None, str] = {}
            for c in range(t.c1, t.c2 + 1):
                if (t.sheet, r, c) not in cells:
                    continue
                label_col = max((k for k in pairs if k <= c), default=pairs[0]) if pairs else t.key_col
                if label_col not in row_name:
                    key_cell = cells.get((t.sheet, r, label_col)) if label_col else None
                    # a label column (structure._label_col) may leave a row unnamed or name two rows alike
                    if pairs:  # a pair without its label (a blank beside a value) is named by its position
                        text = str(key_cell.value).strip() if key_cell and key_cell.value is not None else ""
                        key = text or str(r - t.row_start)
                    else:
                        key = str(key_cell.value).strip() if key_cell else str(r - t.row_start)
                    row_name[label_col] = unique(key, row_keys.setdefault(label_col, set()))
                semantic[(t.sheet, r, c)] = f'{t.name}["{row_name[label_col]}"].{fname[c]}'
        if t.total_row:
            for c in range(t.c1, t.c2 + 1):
                if (t.sheet, t.total_row, c) in cells:
                    semantic[(t.sheet, t.total_row, c)] = f"{t.name}.total.{fname[c]}"

    calc_taken: set[str] = set()
    for ck in sorted(cells):
        if ck in table_of:
            continue
        if roles[ck] == "input":
            add_param(ck, find_label(cells, *ck))
        elif roles[ck] in ("derived", "output"):
            label = names_by_cell.get(ck) or find_label(cells, *ck)
            if label:
                prefix = "outputs" if roles[ck] == "output" else "calc"
                semantic[ck] = f"{prefix}.{unique(split_label(label)[0], calc_taken)}"

    # ---- issues --------------------------------------------------------------
    issues: list[tuple] = []

    def issue(kind, detail, cell=None, group=None, severity=None):
        issues.append((None, addr(*cell) if cell else None, group, kind, severity or SEVERITY.get(kind, "low"), detail))

    for ck, pf in parsed.items():
        for kind, detail in pf.issues:
            issue(kind, detail, ck)
        for flag in cells[ck].flags:
            issue(flag, cells[ck].formula, ck)
    off_row = _row_mismatches(parsed, cells)
    off_col = _col_mismatches(parsed, cells)
    # A formula both rules see is told by the one whose evidence is written like it: G61 reads F38 where the other
    # depreciation formulas of row 61 read row 38 in their own column, while what column G reads on its own rows
    # (G60 = (F60-F61)*G38) is another computation.
    for ck in set(off_row) & set(off_col):
        if _row_backed(parsed, ck, off_row[ck][0][2]):
            del off_col[ck]
        else:
            del off_row[ck]
    for ck, (src, own) in sorted(off_row.items()):
        issue("row_mismatch", f"reads {addr(*src)} from row {src[1]}; the other formulas of column "
              f"{num_to_col(ck[2])} read column {num_to_col(src[2])} on their own row ({addr(*own)} here)", ck)
    for ck, (src, own) in sorted(off_col.items()):
        issue("col_mismatch", f"reads {addr(*src)} from column {num_to_col(src[2])}; the other formulas of row "
              f"{ck[1]} written like it read row {src[1]} in their own column ({addr(*own)} here)", ck)
    short = _range_omissions(parsed, cells, keys, precedents, range_members, table_of)
    for ck, (fn, ref, runs, wider) in sorted(short.items()):
        issue("range_omits_adjacent", omission_detail(fn, ref, runs, wider), ck)
    left_out = {n for _, _, runs, _ in short.values() for run in runs for n in run}
    # A formula that breaks its column is one problem, however many rules see it: the more specific one reports it.
    wrong_formula = set(off_row) | set(off_col)
    for t in tables:
        if t.kind == "data":
            for ck, kind, detail, strong in field_anomalies(t, cells, keys, refs_of):
                if kind == "inconsistent_formula" and (ck in off_row or ck in off_col):
                    continue
                # in a column that mixes formulas, a different one may be intended: worth a look, not an alarm
                issue(kind, detail, ck, severity=None if strong else "medium")
                if kind == "inconsistent_formula":
                    wrong_formula.add(ck)
    # One issue per constant and formula pattern, however many groups the pattern is split into (a cell that breaks
    # a column splits it), and none for the one formula already reported as wrong: its constant is what differs.
    constants: dict[tuple[str, float], list] = defaultdict(list)
    for g in groups:
        pf = parsed[g.anchor]
        for v in sorted({v for v, fn in pf.literals if v not in TRIVIAL_LITERALS and fn not in STRUCTURAL_ARGS}):
            constants[(g.key, v)].append(g)
    for (key, v), gs in sorted(constants.items(), key=lambda kv: (min(g.anchor for g in kv[1]), kv[0][1])):
        first = min(gs, key=lambda g: g.anchor)
        n = sum(len(g.cells) for g in gs)
        if n == 1 and first.anchor in wrong_formula:
            continue
        issue("hardcoded_constant", f"literal {number_text(v)} in {key} (applies to {n} cells)", first.anchor,
              first.group_id)
    flagged_groups: set[int] = set()
    for rel in relations:
        if rel.kind != "lookup" or rel.match != "approximate" or rel.key is None:
            continue
        g = group_of.get(rel.cell)
        if g in flagged_groups:
            continue
        keys_in_range = [cells[k] for k in _expand(rel.key, cells_by_sheet)]
        if sum(c.vtype == "text" for c in keys_in_range) * 2 > len(keys_in_range):
            flagged_groups.add(g)
            issue("approximate_lookup", f"{rel.function} uses approximate match on text keys in {_range_id(rel.key)}; "
                  "unsorted keys give wrong answers, add an exact-match argument", rel.cell, g)
    for ck in _unused_inputs(cells, roles, referenced, table_of):
        if ck not in left_out:  # the total that stops short of it says why nothing uses it
            issue("orphan", f"constant {cells[ck].value!r} is not used by any formula", ck)

    waived = {(i["cell"], i["kind"], i["detail"]): i for i in ignored if i["kind"] not in NOT_UNDERSTOOD}
    ignored_rows = []
    for row in list(issues):
        w = waived.get((row[1], row[3], row[5]))
        if w is not None:
            issues.remove(row)
            ignored_rows.append((row[1], row[2], row[3], row[4], row[5], w.get("note"), w.get("at")))

    # ---- self-checks -----------------------------------------------------------
    checks: list[tuple[str, bool, str, str]] = []
    missing = [ck for ck in parsed if ck not in group_of]
    checks.append(("formula_coverage", not missing, "error",
                   f"{len(parsed) - len(missing)}/{len(parsed)} formula cells assigned to a group"))

    # Independent oracle: openpyxl's Translator must re-derive every member from its anchor.
    bad = []
    for g in groups:
        if len(g.cells) < 2:
            continue
        a_sheet, a_row, a_col = g.anchor
        anchor_formula = cells[g.anchor].formula
        for ck in g.cells[1:]:
            moved = Translator(anchor_formula, origin=f"{num_to_col(a_col)}{a_row}").translate_formula(
                f"{num_to_col(ck[2])}{ck[1]}")
            if _norm(moved) != _norm(cells[ck].formula):
                bad.append(f"{addr(*ck)}: {cells[ck].formula} != {moved}")
    checks.append(("group_translation", not bad, "error",
                   f"{sum(len(g.cells) - 1 for g in groups)} members re-derived; mismatches: {bad[:5]}"))

    cyc = _find_cycle_cells(parsed, precedents)
    for ck in cyc:
        issue("cycle", "cell is part of a circular reference", ck)
    checks.append(("acyclic", not cyc, "error", f"{len(cyc)} cells in cycles"))

    unresolved = sum(1 for i in issues if i[3] in ("unresolved_ref", "unresolved_name", "unknown_sheet"))
    checks.append(("references_resolved", unresolved == 0, "warn", f"{unresolved} unresolved references"))
    no_cache = sum(1 for ck in parsed if cells[ck].cached is None)
    checks.append(("cached_values_present", no_cache == 0, "warn",
                   f"{no_cache}/{len(parsed)} formula cells have no cached value"))

    # ---- persist ---------------------------------------------------------------
    cell_rows = []
    for ck, c in sorted(cells.items()):
        t = table_of.get(ck)
        cell_rows.append((
            addr(*ck), c.sheet, c.row, c.col, f"{num_to_col(c.col)}{c.row}", c.vtype, roles[ck],
            dumps(c.value), dumps(c.cached), c.formula, keys.get(ck), group_of.get(ck),
            t.table_id if t else None, semantic.get(ck), c.number_format,
        ))
    group_rows = [
        (g.group_id, g.sheet, g.axis, addr(*g.anchor), addr(*g.cells[-1]), len(g.cells), g.key,
         dumps(parsed[g.anchor].template))
        for g in groups
    ]
    rows = {
        "meta": [("source", str(raw.path)), ("sha256", raw.sha256), ("sheetir_version", __version__),
                 ("ir_schema", str(store.IR_SCHEMA)), ("table_scorer", table_scorer), ("sheets", dumps(raw.sheets)),
                 ("load_warnings", dumps(raw.warnings)), ("user_tables", dumps(user_tables or {})),
                 ("built_at", dt.datetime.now().isoformat(timespec="seconds"))],
        "cells": cell_rows,
        "formula_groups": group_rows,
        "ranges": [(rid, r.sheet, r.r1, r.c1, r.r2, r.c2) for rid, r in ranges.items()],
        "range_cells": [(rid, addr(*ck)) for rid, members in range_members.items() for ck in members],
        "edges": edges,
        "literals": [(addr(*ck), v, fn) for ck, pf in parsed.items() for v, fn in pf.literals],
        "tables": [(t.table_id, t.sheet, t.name, t.kind, t.source, t.header_row, t.row_start, t.row_end,
                    t.c1, t.c2, t.key_col, t.total_row, t.header_top, t.confidence, dumps(t.gap_rows))
                   for t in tables],
        "merges": [(s, ref) for s, ref in raw.merged],
        "filters": [(s, ref) for s, ref in raw.filters],
        "fields": [(None, t.table_id, f.col, f.header, f.name, f.unit, f.kind, f.key, f.number_format)
                   for t in tables for f in t.fields],
        "params": params,
        "relations": relation_rows,
        "names": [(n.name, n.scope, n.refers_to) for n in raw.names],
        "issues": issues,
        "ignored_issues": ignored_rows,
        "checks": [(n, int(p), s, d) for n, p, s, d in checks],
        "styles": [(i + 1, dumps(spec)) for i, spec in enumerate(raw.formats.styles)],
        "cell_styles": raw.formats.cells,
        "sheet_layout": [(sheet, dumps(layout)) for sheet, layout in raw.formats.layouts.items()],
    }
    store.write(db_path, rows)

    by_kind: dict[str, int] = defaultdict(int)
    for i in issues:
        by_kind[i[3]] += 1
    counts = {
        "sheets": len(raw.sheets), "cells": len(cells), "formula_cells": len(parsed),
        "formula_groups": len(groups), "tables": len(tables), "params": len(params),
        "edges": len(edges), "relations": len(relations), "issues": len(issues),
    }
    report = None
    if verify:
        from . import verify as independent
        try:
            report = independent.verify(book, db_path)
        except Exception as exc:  # noqa: BLE001 - a failed check must not lose the parse result
            report = {"status": "unverified", "error": f"{type(exc).__name__}: {exc}", "checks": {}, "coverage": None}
        independent.record(db_path, report)
    return BuildResult(Path(db_path), counts, checks, dict(by_kind), report)


def _row_mismatches(parsed: dict[CellKey, ParsedFormula], cells) -> dict[CellKey, tuple[CellKey, CellKey]]:
    """Formulas that read a cell of another row from a column the other formulas of their own column read on their own
    row: F10 = D5*1500 where F4 = $D$4*1700000, F5 = $D$5*1500 and F15 = D15*1500 read rows 4, 5 and 15. Usually a
    copied formula whose reference was not moved to its row. Only a reference with no `$` on its row counts as
    misplaced (an anchored row is deliberate), and so does not a formula that reads that column on its own row too
    (D10 - D9 compares two rows on purpose). The column must read its own row in at least two other cells and three
    times as often as not, and on the formula's own row that column must hold a value.
    Returns {formula cell: (the cell it reads, the cell of that column on its own row)}."""
    reads: dict[tuple[str, int, int], list[tuple[CellKey, CellKey | None]]] = defaultdict(list)
    for ck, pf in parsed.items():
        sheet, row, col = ck
        rows_read: dict[int, set[tuple[int, bool]]] = defaultdict(set)  # column read -> (row, anchored)
        for ref, via in pf.refs:
            if via == "direct" and ref.is_cell and ref.sheet == sheet and ref.c1 != col:
                rows_read[ref.c1].add((ref.r1, ref.ar1))
        for read_col, rs in rows_read.items():
            if any(r == row for r, _ in rs):
                reads[(sheet, col, read_col)].append((ck, None))
            else:
                reads[(sheet, col, read_col)] += [(ck, (sheet, r, read_col)) for r, anchored in rs if not anchored]
    out: dict[CellKey, tuple[CellKey, CellKey]] = {}
    for (sheet, _, read_col), hits in reads.items():
        own = sum(src is None for _, src in hits)
        off = [(ck, src) for ck, src in hits if src is not None]
        if not off or own < 2 or own < 3 * len(off):
            continue
        for ck, src in off:
            mine = (sheet, ck[1], read_col)
            if ck not in out and mine in cells and cells[mine].vtype != "text":
                out[ck] = (src, mine)
    return out



def _shape(pf: ParsedFormula) -> tuple:
    """A formula's text without its references: formulas copied from one another have the same shape."""
    return tuple(v if k == "t" else None for k, v in pf.template)


def _col_mismatches(parsed: dict[CellKey, ParsedFormula], cells) -> dict[CellKey, tuple[CellKey, CellKey]]:
    """_row_mismatches across a row: formulas that read a cell of another column from a row the other formulas of their
    own row, written like them, read in their own column. G61 = IF(C8=1,((C4-C7)/C6)*F38, ...G38...) where F61, H61
    and L61 read F38, H38 and L38 alone: a formula copied across the years whose reference was not moved to its column.
    Only formulas of the same shape (the same text but for their references) are compared, so that a formula reading a
    row in two columns on purpose (G5 = G4-F4) is compared with its kind only; and a reading in several columns counts
    against the pattern (G61 reads G38 too, the cell it should read). Only a reference with no `$` on its column counts
    as misplaced. The row's formulas of that shape must read that row in their own column alone in at least two other
    cells and three times as often as not, and in the formula's own column that row must hold a value.
    Returns {formula cell: (the cell it reads, the cell of that row in its own column)}."""
    reads: dict[tuple, list[tuple[CellKey, CellKey | None]]] = defaultdict(list)
    for ck, pf in parsed.items():
        sheet, row, col = ck
        cols_read: dict[int, set[int]] = defaultdict(set)  # row read -> columns read there
        for ref, via in pf.refs:
            if via == "direct" and ref.is_cell and ref.sheet == sheet and ref.r1 != row and not ref.ac1:
                cols_read[ref.r1].add(ref.c1)
        shape = _shape(pf) if cols_read else None
        for read_row, cs in cols_read.items():
            others = [c for c in cs if c != col]
            src = (sheet, read_row, min(others, key=lambda c: (abs(c - col), c))) if others else None
            reads[(sheet, row, shape, read_row)].append((ck, src))
    out: dict[CellKey, tuple[CellKey, CellKey]] = {}
    for (sheet, _, _, read_row), hits in reads.items():
        own = sum(src is None for _, src in hits)
        off = [(ck, src) for ck, src in hits if src is not None]
        if not off or own < 2 or own < 3 * len(off):
            continue
        for ck, src in off:
            mine = (sheet, read_row, ck[2])
            if ck not in out and mine in cells and cells[mine].vtype != "text":
                out[ck] = (src, mine)
    return out


def _row_backed(parsed: dict[CellKey, ParsedFormula], ck: CellKey, read_col: int) -> bool:
    """Whether another formula of ck's column, written like it, reads column read_col on its own row: the evidence
    _row_mismatches has for ck, counted among formulas of its kind only."""
    sheet, _, col = ck
    shape = _shape(parsed[ck])
    return any(other != ck and other[0] == sheet and other[2] == col and _shape(pf) == shape
               and any(via == "direct" and ref.is_cell and ref.sheet == sheet and ref.c1 == read_col
                       and ref.r1 == other[1] for ref, via in pf.refs)
               for other, pf in parsed.items())

# Functions that take the cells of a plain range one by one: a value left out of the range is lost to the result.
AGGREGATES = frozenset({"SUM", "AVERAGE", "MIN", "MAX", "COUNT", "PRODUCT", "SUBTOTAL"})


def _range_omissions(parsed: dict[CellKey, ParsedFormula], cells, keys: dict[CellKey, str],
                     precedents: dict[CellKey, set[CellKey]], range_members: dict[str, list[CellKey]],
                     table_of: dict[CellKey, Table]) -> dict[CellKey, tuple[str, Ref, list[list[CellKey]], Ref]]:
    """Totals that stop short of the values right next to their range: I34 = SUM(I9:I33) while I8 holds the formula of
    I9:I31 (Excel's "formula omits adjacent cells"; the commonest kind of mistake documented in the Enron corpus).

    Only what reads as the total of a block: a formula that is one call of SUM, AVERAGE, MIN, MAX, COUNT, PRODUCT or
    SUBTOTAL (=-SUM(B12:B15)+SUM(B53:B55) picks its cells), over plain ranges of its own sheet in line with it: the
    column it sits below or above, the row it ends or starts (a running total such as C5 = SUM($B$2:B5) is not in
    line). Looked at: the values just past the range nearest the formula, between it and the total, and for a column
    the values just before the range farthest from it; what precedes a row's range describes the row (its volume, its
    price), and cells between two ranges of the call are skipped on purpose. A value there is left out when it is like
    the values the ranges hold (the same formula as one of them, or a typed-in number among typed-in numbers) and
      - it neither heads nor totals a table, nor is a year above numbers that are not years (2024 heading a column);
      - the formula does not read it anyway (=SUM(B2:B5,B6));
      - between the range and the total, no other formula deals with it: one that adds it to the total (Total = B7 + B6,
        shipping kept out of the goods), one on the same line that uses it, or the total of another block along the
        line (B10 = SUM(B5:B7) beside B9 = SUM(B2:B4)). A total over the whole line (AC18 = SUM(C18:AA18)) or across it
        (a column's total, for a row) does not;
      - before the far end, no formula reads it at all (the years before an average of the last three).
    Such values are followed while they last: N12:V12 for W12 = SUM(C12:M12). Returns {formula cell: (function, range,
    runs of values left out, the range widened over them)}."""
    reads_of: dict[CellKey, list[tuple[CellKey, str, Ref | None]]] = defaultdict(list)  # value -> (formula, how, range)
    for f, pf in parsed.items():
        for ref, _ in pf.refs:
            if ref.is_cell:
                reads_of[(ref.sheet, ref.r1, ref.c1)].append((f, "cell", None))
                continue
            how = "col" if ref.c1 is not None and ref.c1 == ref.c2 else \
                "row" if ref.r1 is not None and ref.r1 == ref.r2 else "area"
            for m in range_members.get(ref.a1(), ()):
                reads_of[m].append((f, how, ref))

    def kind(ck: CellKey) -> str | None:
        c = cells.get(ck)
        if c is None:
            return None
        if c.formula is not None:
            return keys.get(ck)
        return "number" if c.vtype == "number" else None

    def year(ck: CellKey) -> bool:
        c = cells[ck]
        return c.vtype == "number" and float(c.value).is_integer() and 1900 <= c.value <= 2100

    def members(ref: Ref) -> list[CellKey]:
        # G25:G25 is read as the cell G25, so it has no entry among the ranges
        return [m for m in [(ref.sheet, ref.r1, ref.c1)] if m in cells] if ref.is_cell else \
            range_members.get(ref.a1(), [])

    def covers(a: Ref, b: Ref) -> bool:
        return ((a.r1 is None or a.r1 <= b.r1) and (a.r2 is None or a.r2 >= b.r2)
                and (a.c1 is None or a.c1 <= b.c1) and (a.c2 is None or a.c2 >= b.c2))

    def dealt_with(n: CellKey, total: CellKey, ours: Ref, axis: str, between: bool) -> bool:
        for f, how, rng in reads_of.get(n, ()):
            if f == total:
                continue
            if not between or total in precedents[f]:
                return True
            if how == "cell":
                if (f[2] == n[2]) if axis == "col" else (f[1] == n[1]):
                    return True
            elif how in (axis, "area") and not covers(rng, ours):
                return True
        return False

    def walk(total: CellKey, ours: Ref, start: tuple[int, int], d: tuple[int, int], axis: str, like: set,
             years: bool, between: bool) -> list[CellKey]:
        """The values left out of `total`'s range `ours` from `start` on, in direction `d`."""
        run, (r, c) = [], start
        while r >= 1 and c >= 1:
            n = (total[0], r, c)
            if n == total or n in precedents[total] or kind(n) not in like or (year(n) and not years):
                break
            t = table_of.get(n)
            if (t is not None and (r < t.row_start or r == t.total_row)) or dealt_with(n, total, ours, axis, between):
                break
            run.append(n)
            r, c = r + d[0], c + d[1]
        return run

    out: dict[CellKey, tuple[str, Ref, list[list[CellKey]], Ref]] = {}
    for ck, pf in parsed.items():
        call = pf.calls[-1] if pf.calls else None  # the outermost call closes last
        if call is None or call.function not in AGGREGATES:
            continue
        body = re.sub(r"\s+", "", cells[ck].formula).lstrip("=").lstrip("+").upper()
        if body != f"{call.function}({','.join(a.text for a in call.args)})".upper():
            continue
        sheet, row, col = ck
        lines: dict[str, list[Ref]] = defaultdict(list)
        for arg in call.args:
            if arg.tokens != 1 or len(arg.refs) != 1 or ":" not in arg.text:
                continue
            ref, via = arg.refs[0]
            if via != "direct" or ref.sheet != sheet or None in (ref.r1, ref.c1, ref.r2, ref.c2):
                continue
            if ref.c1 == ref.c2 == col and not ref.r1 <= row <= ref.r2:
                lines["col"].append(ref)
            elif ref.r1 == ref.r2 == row and not ref.c1 <= col <= ref.c2:
                lines["row"].append(ref)
        for axis, refs in lines.items():
            lo, hi = (lambda r: r.r1, lambda r: r.r2) if axis == "col" else (lambda r: r.c1, lambda r: r.c2)
            at = row if axis == "col" else col
            if all(hi(r) < at for r in refs):  # the total after its ranges: below them, or right of them
                near_ref, far_ref, step = max(refs, key=hi), min(refs, key=lo), 1
                near, far = hi(near_ref) + 1, lo(far_ref) - 1
            elif all(lo(r) > at for r in refs):
                near_ref, far_ref, step = min(refs, key=lo), max(refs, key=hi), -1
                near, far = lo(near_ref) - 1, hi(far_ref) + 1
            else:
                continue
            d = (step, 0) if axis == "col" else (0, step)
            near, far = ((near, col), (far, col)) if axis == "col" else ((row, near), (row, far))
            cells_in = [m for r in refs for m in members(r)]
            like, years = {kind(m) for m in cells_in} - {None}, any(year(m) for m in cells_in)
            near_run = walk(ck, near_ref, near, d, axis, like, years, between=True)
            far_run = walk(ck, far_ref, far, (-d[0], -d[1]), axis, like, years, between=False) \
                if axis == "col" else []
            if far_ref is near_ref:
                target, runs = near_ref, [x for x in (near_run, far_run) if x]
            else:
                target, runs = (near_ref, [near_run]) if near_run else (far_ref, [far_run] if far_run else [])
            if not runs:
                continue
            runs = sorted(sorted(x) for x in runs)
            gone = [n for x in runs for n in x]
            wider = Ref(sheet, min([target.r1] + [n[1] for n in gone]), min([target.c1] + [n[2] for n in gone]),
                        max([target.r2] + [n[1] for n in gone]), max([target.c2] + [n[2] for n in gone]),
                        target.ar1, target.ac1, target.ar2, target.ac2)
            out[ck] = (call.function, target, runs, wider)
            break
    return out


def omission_detail(fn: str, ref: Ref, runs: list[list[CellKey]], wider: Ref) -> str:
    """The issue detail of a range that leaves out values next to it, read back by sheetir.explain.OMIT_DETAIL:
    SUM(I9:I33) leaves out I8, next to its range and like the cells it adds; I8:I33 would include it."""
    def plain(r: Ref) -> str:
        return f"{num_to_col(r.c1)}{r.r1}:{num_to_col(r.c2)}{r.r2}"

    def span(run: list[CellKey]) -> str:
        a, b = run[0], run[-1]
        return f"{num_to_col(a[2])}{a[1]}" + ("" if a == b else f":{num_to_col(b[2])}{b[1]}")

    n = sum(len(x) for x in runs)
    return (f"{fn}({plain(ref)}) leaves out {' and '.join(span(x) for x in runs)}, next to its range and like the cells "
            f"it adds; {plain(wider)} would include {'it' if n == 1 else 'them'}")


def _unused_inputs(cells, roles: dict[CellKey, str], referenced: set[CellKey],
                   table_of: dict[CellKey, Table]) -> list[CellKey]:
    """Values no formula uses that sit among values formulas do use, so likely a leftover or a forgotten reference: at
    least half of the other values of their column (in their table, or on their sheet outside tables) are read by a
    formula. A column of plain data that nothing computes from (a table of records, a sheet of measurements) is data,
    not a leftover, and is not reported."""
    def column_of(ck: CellKey) -> tuple:
        t = table_of.get(ck)
        return ck[0], ck[2], t.table_id if t else None

    values, used = Counter(), Counter()
    for ck, c in cells.items():
        if c.vtype not in ("formula", "text"):
            values[column_of(ck)] += 1
            used[column_of(ck)] += ck in referenced
    return sorted(ck for ck, role in roles.items() if role == "orphan"
                  and used[column_of(ck)] and 2 * used[column_of(ck)] >= values[column_of(ck)] - 1)


def _find_cycle_cells(parsed, precedents) -> list[CellKey]:
    """Formula cells that are part of a circular reference: Kahn's algorithm leaves the cells in a cycle and those
    that merely depend on one; of these, a cell is in a cycle when it reads itself or shares a strongly connected
    component with another (Tarjan's algorithm, iterative). The cells behind a cycle are not flagged: their formulas
    are fine, and listing them hid the few cells to fix."""
    deps = {ck: {p for p in precedents.get(ck, ()) if p in parsed} for ck in parsed}
    dependents: dict[CellKey, list[CellKey]] = defaultdict(list)
    for ck, ps in deps.items():
        for p in ps:
            dependents[p].append(ck)
    indeg = {ck: len(ps) for ck, ps in deps.items()}
    ready = [ck for ck, n in indeg.items() if n == 0]
    while ready:
        ck = ready.pop()
        for d in dependents[ck]:
            indeg[d] -= 1
            if indeg[d] == 0:
                ready.append(d)
    left = {ck for ck, n in indeg.items() if n > 0}
    index: dict[CellKey, int] = {}
    low: dict[CellKey, int] = {}
    on_stack: set[CellKey] = set()
    stack: list[CellKey] = []
    out: set[CellKey] = set()
    for root in sorted(left):
        if root in index:
            continue
        work = [(root, iter(sorted(deps[root] & left)))]
        index[root] = low[root] = len(index)
        stack.append(root)
        on_stack.add(root)
        while work:
            node, it = work[-1]
            nxt = next(it, None)
            if nxt is not None:
                if nxt not in index:
                    index[nxt] = low[nxt] = len(index)
                    stack.append(nxt)
                    on_stack.add(nxt)
                    work.append((nxt, iter(sorted(deps[nxt] & left))))
                elif nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                component = []
                while True:
                    w = stack.pop()
                    on_stack.discard(w)
                    component.append(w)
                    if w == node:
                        break
                if len(component) > 1 or node in deps[node]:
                    out.update(component)
    return sorted(out)
