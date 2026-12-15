"""Issues shown in place: a small excerpt of the sheet around each issue, as Excel would show it.

For an issue SheetIR picks the rows and columns worth seeing and marks what to look at:

    window   the issue's row and two rows either side (inside its table), so the cell that breaks its column sits
             among the cells that follow it (Quote!I13 among I11:I15)
    compare  for a formula that reads another row, the rows its column compares with, side by side (F5, F10, F15 of
             three cases), each labelled with its block (Case 1, Case 2, …), gaps between them shown as such

A formula that reads another column (col_mismatch) is shown on its row beside its neighbours, with the row it reads
above it (G61 among E61:H61, under E38:H38).

Columns: the row's label, the columns its formula reads on its own row (for a typed-over or empty cell, the ones the
column's formula would read), the issue's own column; at most five. Each cell carries its value (Excel's saved value,
else the Python twin's), its formula and number format. Marks: bad (the issue), ok (cells that follow the pattern it
breaks), ok_row (cells of its row that read their own column, which it does not), ref_bad (the cell it reads by
mistake), ref_good (the one it should read), warn (cells sharing a hard-coded constant). `highlight` lists the parts of
the issue cell's formula that differ from what its column has. Nothing here is worded, so the excerpt needs no
translation.
"""

from __future__ import annotations

import difflib
import json
import re
import sqlite3

from openpyxl.formula.tokenizer import Token, Tokenizer

from .explain import _COL_DETAIL, _SEM_ROW, OMIT_DETAIL, Explainer
from .refs import addr, num_to_col, parse_ref
from .store import table_bodies

WINDOW = 2
MAX_COLS = 5
MAX_COMPARE = 6
_ROW_DETAIL = re.compile(r"reads (?P<src>\S+) from row \d+; .*\((?P<own>\S+) here\)")
_CONST_DETAIL = re.compile(r"literal (?P<v>\S+) in ")


def _tokens(formula: str | None) -> list[Token]:
    try:
        return Tokenizer(formula or "").items
    except Exception:  # noqa: BLE001 - a formula openpyxl cannot read: no highlight
        return []


def _same_sheet_refs(formula: str | None, sheet: str) -> list[tuple[int, int, str]]:
    """(row, col, text as written) of the single cells a formula reads on its own sheet."""
    out = []
    for t in _tokens(formula):
        if t.type != Token.OPERAND or t.subtype != Token.RANGE:
            continue
        ref = parse_ref(t.value)
        if ref is None or not ref.is_cell or (ref.sheet is not None and ref.sheet.strip("'").lower() != sheet.lower()):
            continue
        out.append((ref.r1, ref.c1, t.value))
    return out


def differing_parts(formula: str | None, expected: str | None) -> list[str]:
    """The tokens of `formula` that differ from `expected` (both A1, at the same cell): what to highlight."""
    a, b = _tokens(formula), _tokens(expected)
    if not a or not b:
        return []
    if len(a) == len(b):
        return [x.value for x, y in zip(a, b) if x.value != y.value and x.value.strip()][:4]
    sm = difflib.SequenceMatcher(a=[t.value for t in a], b=[t.value for t in b], autojunk=False)
    out = []
    for tag, i1, i2, _, _ in sm.get_opcodes():
        if tag in ("replace", "delete"):
            out += [t.value for t in a[i1:i2] if t.value.strip()]
    return out[:4]


class GridBuilder:
    """Excerpts for the issues of one database. `values`: cell id -> value the twin computed, for formula cells Excel
    never calculated (a file not saved by Excel), so the excerpt still shows numbers."""

    def __init__(self, con: sqlite3.Connection, values: dict | None = None):
        self.con, self.values = con, values or {}
        self.ex = Explainer(con)
        self._tables = {t: {"row_start": r1, "row_end": r2, "key_col": key, "gaps": gaps}
                        for t, (r1, r2, key, gaps) in table_bodies(con).items()}
        self._first_text_col: dict[str, int | None] = {}

    # ---- cells ------------------------------------------------------------------------------------------------

    def at(self, sheet: str, row: int, col: int) -> dict | None:
        return self.ex.cell(addr(sheet, row, col))

    def shown(self, c: dict | None) -> dict | None:
        if c is None:
            return None
        if c["formula"] is not None:
            v = json.loads(c["cached"]) if c["cached"] is not None else self.values.get(c["cell_id"])
        else:
            v = json.loads(c["value"]) if c["value"] is not None else None
        fmt = self.con.execute("SELECT number_format FROM cells WHERE cell_id = ?", (c["cell_id"],)).fetchone()
        return {"v": v, "f": c["formula"], "nf": fmt[0] if fmt else None}

    def _text(self, sheet: str, row: int, col: int) -> str | None:
        c = self.at(sheet, row, col)
        if c and c["vtype"] == "text" and c["value"]:
            return _label(json.loads(c["value"]))
        return None

    def label_col(self, sheet: str, row: int, col: int) -> int | None:
        """The column of the nearest text to the left on the row: the row's label."""
        r = self.con.execute("SELECT col FROM cells WHERE sheet = ? AND row = ? AND col < ? AND vtype = 'text' "
                             "ORDER BY col DESC LIMIT 1", (sheet, row, col)).fetchone()
        return r[0] if r else None

    def col_label(self, sheet: str, col: int, table_id: int | None, top: int, rows: list[int] = ()) -> str | None:
        """A column's name: its table field's header, else the nearest text above the excerpt in that column. Outside a
        table, a column holding text in the excerpt is a column of labels: the text above it is another label."""
        if table_id is not None:
            f = self.con.execute("SELECT header FROM fields WHERE table_id = ? AND col = ?", (table_id, col)).fetchone()
            if f and f[0] and not re.fullmatch(r"col_\d+", f[0]) and len(f[0]) <= 30:
                return f[0]
        if any((c := self.at(sheet, r, col)) and c["vtype"] == "text" for r in rows):
            return None
        r = self.con.execute("SELECT value FROM cells WHERE sheet = ? AND col = ? AND row < ? AND vtype = 'text' "
                             "ORDER BY row DESC LIMIT 1", (sheet, col, top)).fetchone()
        text = _label(json.loads(r[0])) if r and r[0] else None
        return text if text and len(text) <= 30 else None

    def block_label(self, sheet: str, row: int) -> str | None:
        """The nearest text at or above `row` in the sheet's first text column: the block a row belongs to (Case 2)."""
        if sheet not in self._first_text_col:
            r = self.con.execute("SELECT MIN(col) FROM cells WHERE sheet = ? AND vtype = 'text'", (sheet,)).fetchone()
            self._first_text_col[sheet] = r[0] if r else None
        col = self._first_text_col[sheet]
        if col is None:
            return None
        r = self.con.execute("SELECT value FROM cells WHERE sheet = ? AND col = ? AND row <= ? AND vtype = 'text' "
                             "ORDER BY row DESC LIMIT 1", (sheet, col, row)).fetchone()
        text = _label(json.loads(r[0])) if r and r[0] else None
        return text[:40] if text else None

    # ---- the excerpt ------------------------------------------------------------------------------------------

    def grid(self, issue: dict) -> dict | None:
        """The excerpt for one issue ({cell, kind, detail}), or None when it has no cell to show."""
        c = self.ex.cell(issue.get("cell") or "")
        if c is None:
            return None
        sheet, row, col, kind = c["sheet"], c["row"], c["col"], issue["kind"]
        table = self._tables.get(c["table_id"])
        column = self.ex.column(c) if c["table_id"] is not None else None
        expected = self.ex.expected(c, column) if kind in (
            "inconsistent_formula", "hardcoded_in_formula_column", "missing_formula") else None
        marks: dict[str, str] = {c["a1"]: "warn" if kind == "hardcoded_constant" else "bad"}
        highlight: list[str] = []
        cols = {col}
        lab = table["key_col"] if table and table["key_col"] else self.label_col(sheet, row, col)
        if lab:
            cols.add(lab)
        reads = [(r, cc) for r, cc, _ in _same_sheet_refs(c["formula"] or expected, sheet) if r == row and cc != col]
        mode, rows, row_labels = "window", [], {}

        if kind == "row_mismatch" and (m := _ROW_DETAIL.match(issue.get("detail") or "")):
            src, own = parse_ref(m["src"]), parse_ref(m["own"])
            mode = "compare"
            cols.add(src.c1)
            marks[f"{num_to_col(src.c1)}{src.r1}"] = "ref_bad"
            marks[f"{num_to_col(own.c1)}{own.r1}"] = "ref_good"
            highlight = [t for _, _, t in [x for x in _same_sheet_refs(c["formula"], sheet)
                                            if (x[0], x[1]) == (src.r1, src.c1)]][:1]
            # the rows of this column that read that column on their own row, nearest first, and this one
            peers = []
            for (r, f) in self.con.execute("SELECT row, formula FROM cells WHERE sheet = ? AND col = ? AND formula IS "
                                           "NOT NULL AND row != ?", (sheet, col, row)):
                if any(rr == r and cc == src.c1 for rr, cc, _ in _same_sheet_refs(f, sheet)):
                    peers.append(r)
            # rows of the same kind first (Added Compression beside Added Compression, not Miles Pipe)
            mine = self._text(sheet, row, lab) if lab else None
            alike = [r for r in peers if mine and self._text(sheet, r, lab) == mine]
            peers = sorted(alike or peers, key=lambda r: abs(r - row))
            rows = sorted(peers[:MAX_COMPARE - 1] + [row])
            cols.discard(lab)  # the row labels below name each row
            for r in rows:
                if r != row:
                    marks[f"{num_to_col(col)}{r}"] = "ok"
            # another formula on this row that reads that column on its own row (E10 = D10*1200 beside F10)
            for (cc, f) in self.con.execute("SELECT col, formula FROM cells WHERE sheet = ? AND row = ? AND formula IS "
                                            "NOT NULL AND col != ?", (sheet, row, col)):
                if any(rr == row and c2 == src.c1 for rr, c2, _ in _same_sheet_refs(f, sheet)) and len(cols) < MAX_COLS:
                    cols.add(cc)
            for r in rows:
                parts = [p for p in (self.block_label(sheet, r), self._text(sheet, r, lab) if lab else None) if p]
                row_labels[r] = " · ".join(dict.fromkeys(parts)) or None
        elif kind == "col_mismatch" and (m := _COL_DETAIL.match(issue.get("detail") or "")):
            src, own = parse_ref(m["src"]), parse_ref(m["own"])
            marks[f"{num_to_col(src.c1)}{src.r1}"] = "ref_bad"
            marks[f"{num_to_col(own.c1)}{own.r1}"] = "ref_good"
            highlight = [t for r, cc, t in _same_sheet_refs(c["formula"], sheet) if (r, cc) == (src.r1, src.c1)][:1]
            rows = sorted({src.r1, row})
            # its column, the one it reads by mistake and the nearest others of its row, under the row it reads
            cols = {col, src.c1} | ({lab} if lab else set())
            for d in sorted(range(-MAX_COLS, MAX_COLS + 1), key=lambda d: (abs(d), d)):
                if len(cols) >= MAX_COLS:
                    break
                if col + d >= 1 and self.at(sheet, row, col + d):
                    cols.add(col + d)
            for cc in cols - {col, lab}:
                other = self.at(sheet, row, cc)
                if other and other["formula"] and {c2 for r, c2, _ in _same_sheet_refs(other["formula"], sheet)
                                                   if r == src.r1} == {cc}:
                    marks[f"{num_to_col(cc)}{row}"] = "ok_row"
        elif kind == "range_omits_adjacent" and (m := OMIT_DETAIL.match(issue.get("detail") or "")):
            # the values left out nearest the range, the range's own cells at that edge, and the total
            rng = parse_ref(m["range"])
            left = [(r, cc) for x in map(parse_ref, m["cells"].split(" and "))
                    for r in range(x.r1, x.r2 + 1) for cc in range(x.c1, x.c2 + 1)]
            highlight = [t.value for t in _tokens(c["formula"]) if t.type == Token.OPERAND and t.subtype == Token.RANGE
                         and (p := parse_ref(t.value)) is not None
                         and (p.r1, p.c1, p.r2, p.c2) == (rng.r1, rng.c1, rng.r2, rng.c2)][:1]
            if rng.c1 == rng.c2 == col:
                above = sorted(r for r, _ in left if r < rng.r1)[-2:]
                below = sorted(r for r, _ in left if r > rng.r2)[:2]
                keep = {row, *above, *below}
                if above:
                    keep |= {rng.r1, min(rng.r1 + 1, rng.r2)}
                if below:
                    keep |= {max(rng.r2 - 1, rng.r1), rng.r2}
                rows = sorted(keep)
                lab = lab or self.label_col(sheet, rows[0], col)
                cols = {col} | ({lab} if lab else set())
            else:
                before = sorted(cc for _, cc in left if cc < rng.c1)
                after = sorted(cc for _, cc in left if cc > rng.c2)
                both = before and after  # at most five columns: one left out on each side then
                before, after = before[-1 if both else -2:], after[:1 if both else 2]
                cols = {col, *before, *after} | ({rng.c1} if before else set()) | ({rng.c2} if after else set())
                cols |= {lab} if lab else set()
                rows = [row]
            for r, cc in left:
                if r in rows and cc in cols:
                    marks[f"{num_to_col(cc)}{r}"] = "ref_good"
        else:
            for _, cc in reads:
                if len(cols) < MAX_COLS:
                    cols.add(cc)
            lo, hi = row - WINDOW, row + WINDOW
            if table:
                gaps = table["gaps"]
                lo, hi = max(lo, table["row_start"]), min(hi, table["row_end"])
            else:
                gaps = set()
            lo = max(lo, 1)
            rows = [r for r in range(lo, hi + 1) if r not in gaps]
            if kind in ("inconsistent_formula", "hardcoded_in_formula_column", "missing_formula") and column:
                for r in rows:
                    other = self.at(sheet, r, col)
                    if r != row and other and other["r1c1"] == column["key"] and other["formula"]:
                        marks[f"{num_to_col(col)}{r}"] = "ok"
                if kind == "inconsistent_formula":
                    highlight = differing_parts(c["formula"], expected)
            elif kind == "hardcoded_constant" and (m := _CONST_DETAIL.match(issue.get("detail") or "")):
                highlight = [m["v"]]
                for r in rows:
                    other = self.at(sheet, r, col)
                    if other and other["formula"] and any(
                            t.subtype == Token.NUMBER and _num(t.value) == _num(m["v"]) for t in _tokens(other["formula"])):
                        marks[f"{num_to_col(col)}{r}"] = "warn"
            elif kind == "orphan":
                for r in rows:
                    other = self.at(sheet, r, col)
                    used = other and self.con.execute("SELECT 1 FROM deps WHERE src_cell = ? LIMIT 1",
                                                      (other["cell_id"],)).fetchone()
                    if r != row and used:
                        marks[f"{num_to_col(col)}{r}"] = "ok"
                # the formulas on these rows that read this column show why the others count as used
                for (cc,) in self.con.execute(
                        "SELECT DISTINCT c.col FROM deps d JOIN cells c ON c.cell_id = d.dst_cell "
                        "JOIN cells s ON s.cell_id = d.src_cell WHERE s.sheet = ? AND s.col = ? AND c.sheet = ? "
                        "AND c.row = s.row AND s.row BETWEEN ? AND ?", (sheet, col, sheet, rows[0], rows[-1])):
                    if len(cols) < MAX_COLS:
                        cols.add(cc)
            # keep rows that show something in these columns (the issue's row always)
            rows = [r for r in rows if r == row or any(self.at(sheet, r, cc) for cc in cols)]

        cols_sorted = sorted(cols)
        cells = {}
        for r in rows:
            for cc in cols_sorted:
                shown = self.shown(self.at(sheet, r, cc))
                if shown is not None:
                    cells[f"{num_to_col(cc)}{r}"] = shown
        top = min(rows)
        return {
            "sheet": sheet, "focus": c["a1"], "mode": mode, "rows": rows,
            "cols": [{"col": cc, "letter": num_to_col(cc), "label": self.col_label(sheet, cc, c["table_id"], top, rows)}
                     for cc in cols_sorted],
            "row_labels": {str(r): v for r, v in row_labels.items() if v},
            "cells": cells, "marks": marks, "highlight": highlight,
        }

    def caption(self, cell_id: str) -> str | None:
        """A cell named the way its sheet names it: its row (the row of a table by its key, else its block and the
        label on its left) and its column (Cover plate · Price; Case 2 · Total Cost: · High End Cost)."""
        c = self.ex.cell(cell_id)
        if c is None:
            return None
        parts = []
        m = _SEM_ROW.match(c["semantic"] or "")
        if m and not re.fullmatch(r"\d+", m[2]):
            parts.append(m[2])
        else:
            lab = self.label_col(c["sheet"], c["row"], c["col"])
            parts += [p for p in (self.block_label(c["sheet"], c["row"]),
                                  self._text(c["sheet"], c["row"], lab) if lab else None) if p]
        if c["vtype"] != "text":
            head = self.col_label(c["sheet"], c["col"], c["table_id"], c["row"])
            if head:
                parts.append(head)
        return " · ".join(dict.fromkeys(parts)) or None

    def annotate(self, issues: list[dict], limit: int = 60) -> list[dict]:
        """Adds "grid" to the `limit` most severe issues (each costs a few queries)."""
        order = sorted(range(len(issues)), key=lambda i: {"high": 0, "medium": 1, "low": 2}.get(issues[i].get("severity"), 3))
        for i in order[:limit]:
            try:
                issues[i]["grid"] = self.grid(issues[i])
            except Exception:  # noqa: BLE001 - an excerpt that cannot be drawn must not hide the issue
                issues[i]["grid"] = None
        return issues


def _label(text) -> str | None:
    """Text as a label: trimmed, without a trailing colon ("Total Cost:" names the row "Total Cost")."""
    return str(text).strip().rstrip(":：").strip() or None


def _num(text: str) -> float | None:
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def twin_values(db, src=None) -> dict:
    """Values the twin computes for formula cells Excel never calculated (cell id -> value), {} if all have one or
    the twin cannot be built. A cell the twin cannot recompute (=INDIRECT(...), or a cell reading one) has the value
    pycel computes from the workbook file `src`, or none."""
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        missing = con.execute("SELECT COUNT(*) FROM cells WHERE formula IS NOT NULL AND cached IS NULL").fetchone()[0]
    finally:
        con.close()
    if not missing:
        return {}
    try:
        from .twin import reference_values
        from .whatif import Engine, show
        reference = (lambda cells: reference_values(src, cells)) if src else None
        return {addr(*ck): show(v) for ck, v in Engine.cached(db).shown_values(reference).items()}
    except Exception:  # noqa: BLE001 - numbers are a convenience here, never a reason to fail
        return {}
