"""The rows of a dataset (sheetir.dataset) as the UI's data browser shows them: the files, the column groups, and a page
of rows with the line each came from, marked when it does not meet the filters (kept and struck through, so a reader
sees which rows an answer left out and why).

    files(folder)                       one entry per file: part, layer, rows, the share of 0 in the zero column
    column_groups(columns, labels)      the columns in groups for the browser to show or hide together
    Query(...)                          which rows (a file, a part, layers) and which filters
    browse(folder, query, columns, offset, limit)
    export(folder, query, columns)      the rows that meet the filters, as CSV lines

A filter is a column, a comparison and a number, never SQL: the browser and the answers' sources (agent/provenance.py)
send them in a URL, and they are checked against the table's columns before any query is built.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

import duckdb

from .catalog.store import CATALOG_FILE, DB_FILE
from .dataset import TABLE, data_columns, load_dictionary

OPS = {"eq": "=", "ne": "<>", "gt": ">", "ge": ">=", "lt": "<", "le": "<="}
SQL_OPS = {v: k for k, v in OPS.items()} | {"!=": "ne"}
MAX_LIMIT = 500
KEYS = ("part", "layer", "source_file")


class RowsError(ValueError):
    pass


@dataclass
class Filter:
    column: str
    op: str
    value: float

    @classmethod
    def parse(cls, text: str) -> "Filter":
        """"c11_melt_pool_length_t80:gt:0", as the browser's URL carries it."""
        try:
            column, op, value = text.rsplit(":", 2)
            return cls(column, op, float(value))
        except ValueError as e:
            raise RowsError(f"bad filter {text!r}: expected column:op:number") from e

    def text(self) -> str:
        return f"{self.column}:{self.op}:{self.value:g}"


@dataclass
class Query:
    file: str | None = None
    part: int | None = None
    layer_min: int | None = None
    layer_max: int | None = None
    layers: list[int] = field(default_factory=list)
    filters: list[Filter] = field(default_factory=list)


def _con(folder: Path):
    return duckdb.connect(str(folder / DB_FILE), read_only=True)


def _scope(q: Query) -> tuple[str, list]:
    """The WHERE clause that picks whole files (so a row's number in its file is its line), and its parameters."""
    where, params = [], []
    if q.file is not None:
        where.append("source_file = ?")
        params.append(q.file)
    if q.part is not None:
        where.append("part = ?")
        params.append(int(q.part))
    if q.layer_min is not None:
        where.append("layer >= ?")
        params.append(int(q.layer_min))
    if q.layer_max is not None:
        where.append("layer <= ?")
        params.append(int(q.layer_max))
    if q.layers:
        where.append("layer IN (" + ", ".join("?" for _ in q.layers) + ")")
        params += [int(x) for x in q.layers]
    return ("WHERE " + " AND ".join(where)) if where else "", params


def _kept(q: Query, known: set[str]) -> tuple[str, list]:
    """A boolean SQL expression, true for a row that meets every filter (NULL counts as not meeting it)."""
    if not q.filters:
        return "TRUE", []
    parts, params = [], []
    for f in q.filters:
        if f.column not in known:
            raise RowsError(f"no column {f.column!r}")
        if f.op not in OPS:
            raise RowsError(f"bad comparison {f.op!r}: one of {', '.join(OPS)}")
        parts.append(f'"{f.column}" {OPS[f.op]} ?')
        params.append(f.value)
    return "COALESCE(" + " AND ".join(parts) + ", FALSE)", params


def _columns(con, wanted: list[str] | None) -> list[str]:
    data = data_columns(con)
    if not wanted:
        return data
    bad = [c for c in wanted if c not in data]
    if bad:
        raise RowsError(f"no column {bad[0]!r}")
    return [c for c in data if c in set(wanted)]  # in the table's order


def browse(folder: Path, q: Query, columns: list[str] | None = None, offset: int = 0, limit: int = 100) -> dict:
    """A page of rows: for each its file, line in that file (1 = the file's first line), layer, whether it meets the
    filters, and the values of `columns` (every data column by default); with the counts of rows in scope and of rows
    that meet the filters."""
    limit = max(1, min(MAX_LIMIT, int(limit)))
    offset = max(0, int(offset))
    con = _con(folder)
    try:
        cols = _columns(con, columns)
        known = set(data_columns(con)) | set(KEYS)
        where, wp = _scope(q)
        kept, kp = _kept(q, known)
        total, n_kept = con.execute(f"SELECT COUNT(*), COUNT(*) FILTER (WHERE {kept}) FROM {TABLE} {where}",
                                    kp + wp).fetchone()
        select = ", ".join(f'"{c}"' for c in cols)
        rows = con.execute(
            f"SELECT source_file, ROW_NUMBER() OVER (PARTITION BY source_file ORDER BY rowid) AS line, layer, "
            f"{kept} AS kept{', ' + select if select else ''} FROM {TABLE} {where} ORDER BY rowid LIMIT ? OFFSET ?",
            kp + wp + [limit, offset]).fetchall()
    finally:
        con.close()
    return {"columns": cols, "total": total, "kept": n_kept, "offset": offset, "limit": limit,
            "filters": [f.text() for f in q.filters],
            "rows": [{"file": r[0], "line": r[1], "layer": r[2], "kept": bool(r[3]), "values": list(r[4:])}
                     for r in rows]}


def find(folder: Path, q: Query, columns: list[str] | None = None, line: int | None = None,
         limit: int = 20) -> dict:
    """The rows in scope that meet the filters (and are on `line` of their file, when given), each with its file,
    line, layer and the values of `columns`: how the agent finds the value a person asks to change."""
    limit = max(1, min(MAX_LIMIT, int(limit)))
    con = _con(folder)
    try:
        cols = _columns(con, columns)
        known = set(data_columns(con)) | set(KEYS)
        where, wp = _scope(q)
        kept, kp = _kept(q, known)
        select = ", ".join(f'"{c}"' for c in cols)
        on_line = "AND line = ?" if line is not None else ""
        sql = (f"SELECT source_file, line, part, layer{', ' + select if select else ''} FROM ("
               f"SELECT *, ROW_NUMBER() OVER (PARTITION BY source_file ORDER BY rowid) AS line, {kept} AS _kept, "
               f"rowid AS _r FROM {TABLE} {where}) WHERE _kept {on_line} ORDER BY _r")
        params = kp + wp + ([int(line)] if line is not None else [])
        total = con.execute(f"SELECT COUNT(*) FROM ({sql})", params).fetchone()[0]
        rows = con.execute(f"{sql} LIMIT {limit}", params).fetchall()
    finally:
        con.close()
    return {"columns": cols, "total": total,
            "rows": [{"file": r[0], "line": r[1], "part": r[2], "layer": r[3], "values": list(r[4:])} for r in rows]}


def export(folder: Path, q: Query, columns: list[str] | None = None, batch: int = 10_000) -> Iterator[str]:
    """CSV lines of the rows in scope that meet the filters: file, line, layer, then `columns`."""
    con = _con(folder)
    try:
        cols = _columns(con, columns)
        known = set(data_columns(con)) | set(KEYS)
        where, wp = _scope(q)
        kept, kp = _kept(q, known)
        select = ", ".join(f'"{c}"' for c in cols)
        cur = con.execute(
            f"SELECT source_file, line, layer{', ' + select if select else ''} FROM ("
            f"SELECT *, ROW_NUMBER() OVER (PARTITION BY source_file ORDER BY rowid) AS line, {kept} AS _kept, rowid AS _r "
            f"FROM {TABLE} {where}) WHERE _kept ORDER BY _r", kp + wp)
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(["file", "line", "layer", *cols])
        yield buf.getvalue()
        while True:
            chunk = cur.fetchmany(batch)
            if not chunk:
                break
            buf.seek(0)
            buf.truncate()
            w.writerows(chunk)
            yield buf.getvalue()
    finally:
        con.close()


def files(folder: Path) -> dict:
    """Every file with its part, layer and rows; with `zero_column` (the first column the dataset's warnings say is
    0 when nothing was measured), the share of its rows that are 0."""
    import json
    data = json.loads((folder / CATALOG_FILE).read_text(encoding="utf-8"))
    zeros = next((n for n in data.get("dataset", {}).get("notes", []) if n.get("kind") == "zeros"), None)
    zcol = re.split(r"\s*[–-]\s*", zeros["columns"])[0] if zeros else None
    con = _con(folder)
    try:
        if zcol is not None and zcol not in data_columns(con):
            zcol = None
        share = f', ROUND(100.0 * COUNT(*) FILTER (WHERE "{zcol}" = 0) / COUNT(*), 1)' if zcol else ", NULL"
        rows = con.execute(f"SELECT source_file, MIN(part), MIN(layer), COUNT(*){share} FROM {TABLE} "
                           f"GROUP BY source_file ORDER BY MIN(part), MIN(layer), source_file").fetchall()
    finally:
        con.close()
    return {"zero_column": zcol, "files": [{"file": f, "part": p, "layer": layer, "rows": n, "zeros": z}
                                           for f, p, layer, n, z in rows]}


# ---- column groups ------------------------------------------------------------------------------------------------------

def _slug(text: str) -> str:
    return re.sub(r"[^0-9a-z]+", "_", (text or "").lower()).strip("_")


def _common_words(labels: list[str]) -> str:
    words = [label.split() for label in labels]
    out = []
    for parts in zip(*words):
        if len({p.lower() for p in parts}) != 1:
            break
        out.append(parts[0])
    return " ".join(out) or labels[0]


def column_groups(columns: list[str], labels: dict[str, str]) -> list[dict]:
    """[{"key", "label", "columns"}]: columns named from a document and told apart by a suffix (sheetir.dictionary:
    c11_melt_pool_length_t80) are grouped by what tells them apart, across the names that vary the same way
    (length, width and area at threshold 80 together), unless that would leave groups of one (the three XCT values
    stay one group). Columns with no suffix form the first group, label None."""
    info = []
    for c in columns:
        label = labels.get(c)
        m = re.match(r"c\d+_(.+)$", c)
        base = _slug(label) if label else ""
        suffix = m[1][len(base) + 1:] if m and base and m[1].startswith(base + "_") else ""
        info.append((c, label, suffix.split("_")[0] if suffix else ""))
    tokens_of: dict[str, set] = {}
    for c, label, token in info:
        if token:
            tokens_of.setdefault(label, set()).add(token)
    families: dict[frozenset, list] = {}
    plain = []
    for c, label, token in info:
        if token:
            families.setdefault(frozenset(tokens_of[label]), []).append((c, label, token))
        else:
            plain.append(c)
    groups = []
    if plain:
        groups.append({"key": "plain", "label": None, "columns": plain})
    for members in families.values():
        by_token: dict[str, list] = {}
        for c, label, token in members:
            by_token.setdefault(token, []).append((c, label))
        if len(by_token) > 1 and all(len(v) > 1 for v in by_token.values()):
            for token, cols in by_token.items():
                name = _common_words(list(dict.fromkeys(label for _, label in cols)))
                groups.append({"key": f"{_slug(name)}_{token}", "label": f"{name} · {token}",
                               "columns": [c for c, _ in cols]})
        else:
            name = _common_words(list(dict.fromkeys(label for _, label, _ in members)))
            groups.append({"key": _slug(name), "label": name, "columns": [c for c, _, _ in members]})
    order = {c: i for i, c in enumerate(columns)}
    return sorted(groups, key=lambda g: order[g["columns"][0]])


def groups_of(folder: Path) -> list[dict]:
    con = _con(folder)
    try:
        cols = data_columns(con)
    finally:
        con.close()
    return column_groups(cols, {c: d.get("label") for c, d in load_dictionary(folder).items() if d.get("label")})
