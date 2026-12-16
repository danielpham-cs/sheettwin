"""How an answer's figures were computed, read from the SQL behind them, so a reader can check the query without
reading SQL: which columns (with their name in words, unit and definition from the catalog), which rows were left
out, and what the rows were grouped by.

    method(catalog, sql, tables) -> {"columns": [...], "filters": [...], "group_by": [...], "measures": [...]}

It is read from the query itself (sqlglot), not written by the model, so it always says what the query did.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp

MAX_TEXT = 160


def _ands(node) -> list:
    if isinstance(node, exp.And):
        return _ands(node.left) + _ands(node.right)
    if isinstance(node, exp.Paren):
        return _ands(node.this)
    return [node]


def _text(node) -> str:
    s = node.sql(dialect="duckdb")
    return s if len(s) <= MAX_TEXT else s[: MAX_TEXT - 1] + "…"


def method(catalog, sql: str, tables: list[str]) -> dict | None:
    """None when the query cannot be read."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.ParseError:
        return None
    known = {}
    for t in tables:
        card = catalog.card(t)
        for c in (card.columns if card else []):
            known.setdefault(c.name, c)
    columns, seen = [], set()
    for col in tree.find_all(exp.Column):
        c = known.get(col.name)
        if c is None or c.name in seen:
            continue
        seen.add(c.name)
        columns.append({"name": c.name, "label": c.display_name, "unit": c.unit, "definition": c.definition})
    columns.sort(key=lambda c: sql.find(c["name"]))  # in the order the query names them
    filters = []
    for where in tree.find_all(exp.Where, exp.Having):  # WHERE, HAVING and AVG(x) FILTER (WHERE …), at any depth
        for cond in _ands(where.this):
            t = _text(cond)
            if t not in filters:
                filters.append(t)
    group_by = []
    for g in tree.find_all(exp.Group):
        for e in g.expressions:
            t = _text(e)
            if t not in group_by:
                group_by.append(t)
    measures = []
    select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    for e in (select.expressions if select is not None else []):
        if e.find(exp.AggFunc) is not None:
            measures.append(_text(e))
    return {"columns": columns, "filters": filters, "group_by": group_by, "measures": measures}
