"""Provenance of an answer (design §7.4): the sheets and ranges its query results were read from.

The tables and views each result's SQL reads (from the guard); a family view expands to its member sheets, and only to
those its WHERE clause selects when it filters on the discriminator or _source_sheet with = or IN.

A dataset (sheetir.dataset) has no sheets: its source is the rows the query read, as the data browser can show them
(sheetir.dataset_rows): the layers, part or file it kept, and its comparisons of a column with a number. A condition
this cannot read (an OR, a comparison of two columns, a function) is left out and the source says it is incomplete,
so the browser never claims to show rows the query did not use.
"""

from __future__ import annotations

import math

import sqlglot
from sqlglot import exp

from ..dataset import is_dataset_card

_FILTER_COLUMNS = {"period", "part", "_source_sheet"}


def _filter_values(sql: str) -> set[str] | None:
    """Values a query keeps for period/part/_source_sheet, or None when it does not filter on them (or in a way this
    cannot read, such as a range)."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.ParseError:
        return None
    where = tree.find(exp.Where)
    if where is None:
        return None
    values: set[str] = set()
    found = False
    for node in where.walk():
        if isinstance(node, exp.EQ):
            col, lit = node.find(exp.Column), node.find(exp.Literal)
            if col is not None and lit is not None and col.name in _FILTER_COLUMNS:
                values.add(lit.this)
                found = True
        elif isinstance(node, exp.In):
            col = node.this if isinstance(node.this, exp.Column) else None
            if col is not None and col.name in _FILTER_COLUMNS:
                lits = [e for e in node.expressions if isinstance(e, exp.Literal)]
                if len(lits) == len(node.expressions):
                    values |= {lit.this for lit in lits}
                    found = True
        elif isinstance(node, (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between, exp.Like)):
            col = node.find(exp.Column)
            if col is not None and col.name in _FILTER_COLUMNS:
                return None
    return values if found else None


_FLIP = {exp.GT: "lt", exp.GTE: "le", exp.LT: "gt", exp.LTE: "ge", exp.EQ: "eq", exp.NEQ: "ne"}
_OP = {exp.GT: "gt", exp.GTE: "ge", exp.LT: "lt", exp.LTE: "le", exp.EQ: "eq", exp.NEQ: "ne"}


def _number(node) -> float | None:
    if isinstance(node, exp.Paren):
        return _number(node.this)
    if isinstance(node, exp.Neg):
        v = _number(node.this)
        return None if v is None else -v
    if isinstance(node, exp.Literal) and not node.is_string:
        try:
            return float(node.this)
        except ValueError:
            return None
    return None


def _conjuncts(node) -> list | None:
    """The conditions ANDed together, or None when the condition has an OR (what it keeps cannot be listed)."""
    if isinstance(node, exp.Paren):
        return _conjuncts(node.this)
    if isinstance(node, exp.And):
        a, b = _conjuncts(node.left), _conjuncts(node.right)
        return None if a is None or b is None else a + b
    if isinstance(node, exp.Or) or node.find(exp.Or) is not None:
        return None
    return [node]


def dataset_scope(sql: str, columns: set[str]) -> dict | None:
    """The rows of a dataset a query read: {"layers", "layer_min", "layer_max", "part", "file", "filters"
    ["column:op:number"], "complete"}; None when the SQL cannot be read. HAVING is left out: it picks groups, not
    rows."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.ParseError:
        return None
    scope = {"layers": None, "layer_min": None, "layer_max": None, "part": None, "file": None, "filters": [],
             "complete": True}
    for where in tree.find_all(exp.Where):
        conds = _conjuncts(where.this)
        if conds is None:
            scope["complete"] = False
            continue
        for c in conds:
            if not _read(c, scope, columns):
                scope["complete"] = False
    scope["filters"] = list(dict.fromkeys(scope["filters"]))
    return scope


def _read(c, scope: dict, columns: set[str]) -> bool:
    """Put one condition into `scope`; False when it is not one this can show."""
    if isinstance(c, exp.Between) and isinstance(c.this, exp.Column):
        lo, hi = _number(c.args.get("low")), _number(c.args.get("high"))
        if c.this.name == "layer" and lo is not None and hi is not None:
            scope["layer_min"], scope["layer_max"] = int(lo), int(hi)
            return True
        if c.this.name in columns and lo is not None and hi is not None:
            scope["filters"] += [f"{c.this.name}:ge:{lo:g}", f"{c.this.name}:le:{hi:g}"]
            return True
        return False
    if isinstance(c, exp.In) and isinstance(c.this, exp.Column) and c.this.name in ("layer", "part"):
        vals = [_number(e) for e in c.expressions]
        if not vals or any(v is None for v in vals):
            return False
        if c.this.name == "layer":
            scope["layers"] = sorted({int(v) for v in vals})
        elif len(vals) == 1:
            scope["part"] = int(vals[0])
        else:
            return False
        return True
    kind = type(c)
    if kind not in _OP:
        return False
    left, right = c.left, c.right
    if isinstance(left, exp.Column) and _number(right) is not None:
        col, op, v = left.name, _OP[kind], _number(right)
    elif isinstance(right, exp.Column) and _number(left) is not None:
        col, op, v = right.name, _FLIP[kind], _number(left)
    elif isinstance(left, exp.Column) and left.name == "source_file" and isinstance(right, exp.Literal) \
            and right.is_string and kind is exp.EQ:
        scope["file"] = right.this
        return True
    else:
        return False
    if col == "layer":  # layers are whole numbers: layer > 6.5 and layer >= 7 both start at 7
        if op == "eq" and v == int(v):
            scope["layers"] = [int(v)]
        elif op in ("gt", "ge"):
            scope["layer_min"] = math.floor(v) + 1 if op == "gt" else math.ceil(v)
        elif op in ("lt", "le"):
            scope["layer_max"] = math.ceil(v) - 1 if op == "lt" else math.floor(v)
        else:
            return False
        return True
    if col == "part" and op == "eq":
        scope["part"] = int(v)
        return True
    if col in columns:
        scope["filters"].append(f"{col}:{op}:{v:g}")
        return True
    return False


def _part(value) -> int | None:
    """A source's part number; None for a folder with no number in its name (a dataset of sensors/*.csv)."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _dataset_sources(card, sql: str) -> list[dict]:
    """One source per part folder the query read (only the parts its WHERE keeps), each with the rows it read."""
    scope = dataset_scope(sql, {c.name for c in card.columns} - {"layer", "part", "source_file"})
    values = _filter_values(sql)
    out = []
    for s in card.sources:
        if values is not None and s.get("value") not in values and s["sheet"] not in values:
            continue
        src = {"sheet": s["sheet"], "range": s["range"], "table_title": card.title, "card_id": card.card_id,
               **{k: s[k] for k in ("workbook", "workbook_id") if k in s}}
        if scope is not None:
            part = scope["part"] if scope["part"] is not None else _part(s.get("value"))
            src["dataset"] = {**scope, "part": part}
            src["range"] = _scope_text(scope)
        out.append(src)
    return out


def _scope_text(scope: dict) -> str:
    """The scope in a few words, for a client that does not read `dataset` (the part is the source's sheet)."""
    parts = []
    if scope["file"]:
        parts.append(scope["file"])
    if scope["layers"]:
        parts.append("layer " + ", ".join(map(str, scope["layers"])))
    elif scope["layer_min"] is not None or scope["layer_max"] is not None:
        parts.append(f"layers {scope['layer_min'] if scope['layer_min'] is not None else ''}–"
                     f"{scope['layer_max'] if scope['layer_max'] is not None else ''}")
    else:
        parts.append("all layers")
    ops = {"eq": "=", "ne": "≠", "gt": ">", "ge": "≥", "lt": "<", "le": "≤"}
    parts += [f"{c} {ops[o]} {v}" for c, o, v in (f.rsplit(":", 2) for f in scope["filters"])]
    return " · ".join(parts)


def provenance(catalog, results: list[dict]) -> list[dict]:
    """[{sheet, range, table_title, card_id}] for the given run_sql results, without duplicates; for a dataset also
    `dataset`, the rows the query read (dataset_scope)."""
    out, seen = [], set()
    for res in results:
        if not res.get("sql"):  # not a query: a what-if result (no source), or cells a workbook tool read
            for src in res.get("sources") or []:
                key = (src.get("workbook_id"), src["sheet"], src["range"])
                if key not in seen:
                    seen.add(key)
                    out.append(src)
            continue
        values = _filter_values(res["sql"])
        for t in res.get("tables", []):
            card = catalog.card(t)
            if card is not None and is_dataset_card(card):
                for src in _dataset_sources(card, res["sql"]):
                    key = (src.get("card_id"), src["sheet"], repr(src.get("dataset")))
                    if key not in seen:
                        seen.add(key)
                        out.append(src)
                continue
            for src in catalog.sources(t, values):
                key = (src["sheet"], src["range"])
                if key not in seen:
                    seen.add(key)
                    out.append(src)
    return out
