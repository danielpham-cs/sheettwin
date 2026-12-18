"""The agent's workbook environment: tools that show the workbook as Excel has it, and a sandbox to try a change in.

The catalog tools (tools.py) give the agent the workbook's tables, cleaned, to query in SQL. A workbook is more than
its tables: a total row, a rate typed above a table, a formula that differs from its column, a number twenty others
are calculated from. These tools are how the agent sees and handles that:

    workbook_map {"workbook"?}                               the sheets with their used range, tables and issues
    find_cells   {"query", "sheet"?, "workbook"?}            cells whose text, name or formula holds the words
    read_range   {"range": "Sheet!A1:H20", "workbook"?}      the cells of a range: values, and formulas where there are
    trace_cell   {"cell", "direction"?, "depth"?, "workbook"?}   what a cell is calculated from, or what reads it
    list_issues  {"severity"?, "kind"?, "sheet"?, "cell"?, "workbook"?}   what the audit found, the likeliest explained
    sandbox_edit {"edits": {cell: contents}, "reset"?, "workbook"?}   type values or formulas into a scratch copy

The sandbox is the workbook's Python twin with the edits on top (sheetir.whatif.Engine.preview), recomputed in memory.
Nothing here changes the file, its database or the project's history: a change worth keeping goes through
propose_correction (whatif_tools.py), which a person approves.

Each result is kept by the loop under a result_id (v1, v2, …; x1 for the sandbox) like a query result, so a number an
answer reads from a cell is checked the same way as one a query returned. `view` is what the model is shown of it,
`sources` the cells it read (the answer's provenance).
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from pathlib import Path

from unidecode import unidecode

from ..refs import addr, num_to_col, parse_ref, quote_sheet
from ..whatif import Engine, WhatIfError

NAMES = ("workbook_map", "find_cells", "read_range", "trace_cell", "list_issues", "sandbox_edit")

MAX_CELLS = 260       # cells of one read_range
MAX_GRID_CHARS = 5200 # … and of its text, which the loop cuts at 7,000 characters with everything else
MAX_FOUND = 12
MAX_SCAN = 200_000    # cells find_cells reads at most
MAX_TRACE = 40
MAX_ISSUES = 30
EXPLAINED = 8         # issues explained in full (what is wrong, the fix, what it affects)
GROUP_CELLS = 10      # cells named for each kind of the issues that are only counted
MAX_FIX_CELLS = 6     # an issue's fix is given as edits when it changes this many cells at most
MAX_FIX_CHARS = 900   # … and is no longer than this
MAX_EFFECTS = 30
MAX_TEXT = 90
MAX_NEAR_TEXT = 40    # a label next to a found cell
NEIGHBOURS = 5
MAX_DEPTH = 6
UNTRUSTED = ("not_recomputed", "failed", "depends_on_failed")
# what workbook_map shows of each sheet's contents, so the model describes a sheet from what it says, not its name
MAP_LABELS = 12          # a sheet's labels: titles, notes and labelled figures outside its tables
MAP_LABEL_CHARS = 48     # … each cut to this
MAP_SHEET_CHARS = 420    # … all of a sheet's together
MAP_TEXT_BUDGET = 3600   # … all the sheets' together, shared out evenly
MAP_SCAN_LABELS = 3000   # text cells read on a sheet to find them
MAP_RUN = 4              # this many labels in a line (down a column, along a row) are shown as one item
MAP_COLUMNS = 10         # a table's column headings
MAP_SAMPLE_ROWS = 3      # a table's first rows, for the first tables of a sheet
MAP_SAMPLE_TABLES = 4
MAP_SAMPLE_CHARS = 90    # … each row cut to this
MAP_HEADING_CHARS = 28
MAP_LINKS = 12           # lookups, and pairs of sheets one reads the other
MAP_MAX_CHARS = 6400     # the whole map, as JSON: the loop cuts a tool's result at 7,000 (loop.MAX_RESULT_CHARS)
AUTO_HEADING = re.compile(r"col_\d+")  # the name SheetIR gives a column with no heading
TIME_ZERO = re.compile(r"(?<=\d)[T ]00:00:00\b")  # a date's midnight, which says nothing

PROMPT = """Workbook tools (the workbook as Excel has it: cells, formulas, how cells feed each other, what the audit
found, and a sandbox to try a change in). Workbooks: {workbooks}.
- workbook_map {{"workbook": str?}}: the sheets with their used range; what each sheet says outside its tables
  (`labels`: titles, notes, labelled figures); its tables with their column headings and first rows; how the sheets
  use each other (`links`: lookups such as VLOOKUP and the range they look in, formulas that read another sheet); and
  the issues counted. Use it first for what a workbook or a sheet is about, and when you do not know where something
  is.
- find_cells {{"query": str, "sheet": str?, "workbook": str?}}: cells whose text or name contains the words. A label
  ("tax rate") comes with the cells to its right and below, where its value usually is. A cell inside a table is
  named by its row's label and its column's heading: "income tax expense 2023" finds that row's cells of 2023, each
  with its value and its formula.
- read_range {{"range": "Sheet!A1:H20", "workbook": str?}}: every cell of a range row by row, as A1=value, with
  {{=formula}} after the value of a formula cell.
- trace_cell {{"cell": "Sheet!B9", "direction": "precedents|dependents", "depth": int?, "workbook": str?}}: the cells
  a cell is calculated from (precedents, the default) or the cells calculated from it (dependents), level by level.
- list_issues {{"severity": "high|medium|low"?, "kind": str?, "sheet": str?, "cell": str?, "workbook": str?}}: what
  SheetTwin's audit found (by rules, the same every time), each with its cell; the likeliest mistakes are explained
  with the cell's contents and their fix, and `fix_edits` gives that fix as cells and their new contents.
- sandbox_edit {{"edits": {{"Sheet!B9": "contents as typed in Excel"}}, "reset": bool?, "workbook": str?}}: type
  values or formulas ("=SUM(B2:B8)") into a scratch copy of the workbook and recompute it. Returns every cell whose
  value changes, before and after. Edits add up over calls until reset. The real workbook never changes.
Rules for these tools:
- What a workbook or a sheet is about: say it from what workbook_map shows of it (labels, column headings, first
  rows, links), never from its name alone. A name can mean several things: a sheet called "Postings" may hold posted
  prices rather than bookkeeping entries, "CL" may be a crude oil contract rather than chlorine. Decide from the
  contents; when the map shows too little of a sheet, read_range its top rows. If all you know of a sheet is its
  name, say so instead of guessing. Say how the sheets feed each other when the links show it (one sheet's prices
  looked up from another).
- The SQL tables hold only the body rows of the tables SheetTwin found. Everything else is read from the cells: how a
  number is calculated, a formula, a total or subtotal row, a rate or assumption typed outside a table, a small side
  table, a note. When the tables do not have what the question asks about, look in the cells (find_cells, then
  read_range) before saying it is not there.
- A query result does not say which cells its figures are in. To get from a figure to its cell, use find_cells with
  the row's label and the column's heading (not SQL names: "net total sales 2009", not c_2009_fy).
- "How is X calculated?": find the cell (find_cells), then trace_cell. Explain from that cell's own formula as
  returned, never from what its neighbours do: one cell can differ from its column (a number typed over a formula, a
  1 added by hand). Say so when it does. A cell with no formula is a typed-in figure: say that, and look at the
  total or result next to it, which usually has the formula.
- Do not repeat a call that returned what you need, and stop looking once you can answer.
- Problems, errors and risks: list_issues. Report what it returns and never invent an issue.
- A fix changes what the cell holds, it does not start again: before you edit a formula, have its text in front of
  you (list_issues `contents`, trace_cell or read_range) and keep everything the fix does not touch ("=D5*1500"
  pointed at row 10 is "=D10*1500", not "=D10"). When the issue has `fix_edits`, pass exactly those edits.
- "Try the fix", "test it", "what would change if this were fixed", "show me the effect": stop at sandbox_edit.
  Report the cells that change, before and after, and offer to propose the change for the user's approval. Do not
  call propose_correction: trying is not asking for the change.
- "Fix it", "correct it", "change it": try the fix with sandbox_edit, check that the values it changes make sense,
  then record it with propose_correction, which waits for the user's approval. sandbox_edit alone changes nothing
  the user keeps.
- Arithmetic on figures read from cells (a sum without the 1 added by hand, a difference): sandbox_edit when it is
  what a cell would show, else run_sql without a table (SELECT 1777 + 1914). Never add up in your head.
- A value these tools return is a result like a query's: quote it as given and cite its result_id (v1, x1) in
  final_answer's result_ids, never in the answer's text (the reader does not see ids). Write a cell as `Sheet!B9` in
  backticks, with its sheet."""


def _ro(db: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)


def _value(value, cached, formula):
    """A cell's value as Excel shows it: what was typed, or what Excel last calculated for a formula."""
    raw = cached if formula is not None else value
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return raw


def shown(v, limit: int = MAX_TEXT) -> str:
    """A value in a few characters, for the model: numbers plain (ten significant digits), text in quotes."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() and abs(v) < 1e15 else f"{v:.10g}"
    text = " ".join(str(v).split())
    return json.dumps(text if len(text) <= limit else text[:limit] + "…", ensure_ascii=False)


def _label(v, limit: int) -> str:
    """A text as one line of at most `limit` characters."""
    text = TIME_ZERO.sub("", " ".join(str(v).split())) if v is not None else ""
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _fit(view: dict) -> None:
    """Make a workbook map fit MAP_MAX_CHARS, so the loop never cuts it mid-way. What goes first, sheet by sheet from
    the last one up: the tables' first rows, the sheets' labels, tables past the fourth, column headings past the
    fourth, tables past the first, the remaining headings. A sheet says how many tables it no longer shows."""
    def size():
        return len(json.dumps(view, ensure_ascii=False, default=str))

    def cut_tables(s, keep):
        tables = s.get("tables", [])
        if len(tables) > keep:
            s["more_tables"] = s.get("more_tables", 0) + len(tables) - keep
            s["tables"] = tables[:keep]

    def cut_columns(s, keep):
        for t in s.get("tables", []):
            if "columns" in t and len(t["columns"]) > keep:
                t["columns"] = t["columns"][:keep] + (["…"] if keep else [])
            if not keep:
                t.pop("columns", None)

    steps = (lambda s: [t.pop("first_rows", None) for t in s.get("tables", [])],
             lambda s: s.pop("labels", None),
             lambda s: cut_tables(s, 4),
             lambda s: cut_columns(s, 4),
             lambda s: cut_tables(s, 1),
             lambda s: cut_columns(s, 0))
    sheets = [s for s in view["sheets"] if not s.get("empty")]
    for step in steps:
        for s in reversed(sheets):
            if size() <= MAP_MAX_CHARS:
                return
            step(s)


STOP = frozenset("""a an and are as at by calculate calculated calculation cell cells do does for formula formulas from how
in is it of on or the to value values what which with""".split())


def _plain(text) -> str:
    """Text as its words: unaccented, lowercase, everything that is not a letter or digit a space."""
    return " ".join(re.findall(r"[^\W_]+", unidecode(str(text)).lower()))


def _words(query) -> list[str]:
    """The words of a search: `c_2023_ytd` and "2023 YTD" are the same two words; filler words are left out."""
    words = [w for w in _plain(query or "").split() if (len(w) > 1 or w.isdigit()) and w not in STOP]
    return list(dict.fromkeys(words))


def pick_workbook(workbooks: list[tuple], which) -> list[tuple]:
    """The workbooks `which` names: by id, by file name (with or without its extension), or the way the tools show
    one, "file.xlsx (id 0123456789ab)"; else those whose name contains it."""
    w = str(which).strip().lower()
    m = re.search(r"\(\s*(?:id\s*)?([0-9a-f]{12})\s*\)\s*$", w)
    if m and any(x[0] == m[1] for x in workbooks):
        return [x for x in workbooks if x[0] == m[1]]
    w = re.sub(r"\s*\([^)]*\)\s*$", "", w) or w
    hit = [x for x in workbooks if x[0] == w or x[1].lower() == w or x[1].lower().rsplit(".", 1)[0] == w]
    return hit or [x for x in workbooks if w in x[1].lower()]


def _position(cell_id: str) -> tuple:
    ref = parse_ref(cell_id)
    return ("", 0, 0) if ref is None else (ref.sheet or "", ref.r1 or 0, ref.c1 or 0)


def _cell_text(a1: str, v, formula, limit: int = MAX_TEXT) -> str:
    return f"{a1}={shown(v, limit)}" + (f" {{{formula}}}" if formula else "")


class WorkbookTools:
    """`workbooks`: [(id, file name, db path)] the agent may look at, the one in view first."""

    def __init__(self, workbooks: list[tuple[str, str, object]], lang: str = "en"):
        self.workbooks = workbooks
        self.lang = lang                      # the language issues are explained in (the loop sets the question's)
        self.sandbox: dict[str, dict] = {}    # workbook id -> {cell id: contents}, the edits tried so far
        self._twin_values: dict[str, dict] = {}
        self.views = 0
        self.runs = 0

    def prompt(self) -> str:
        names = ", ".join(f"{name} (id {wid})" for wid, name, _ in self.workbooks)
        return PROMPT.format(workbooks=names or "none")

    # ---- values ---------------------------------------------------------------------------------------------------

    def _computed(self, db: Path) -> dict:
        """(sheet, row, col) -> the twin's value of each formula cell, for a file Excel never calculated (written by a
        program: its formulas have no saved result). {} when the twin cannot be built."""
        key = str(db)
        if key not in self._twin_values:
            try:
                self._twin_values[key] = Engine.cached(db).shown_values()
            except Exception:  # noqa: BLE001 - values to show are a convenience, never a reason to fail
                self._twin_values[key] = {}
        return self._twin_values[key]

    def _val(self, db: Path, sheet: str, row: int, col: int, value, cached, formula):
        v = _value(value, cached, formula)
        if v is None and formula is not None:
            v = self._computed(db).get((sheet, row, col))
        return v

    # ---- picking the workbook, sheet and cells -------------------------------------------------------------------

    def _book(self, which) -> tuple[str, str, Path]:
        if not self.workbooks:
            raise LookupError("no parsed workbook here")
        if which in (None, ""):
            wid, name, db = self.workbooks[0]
        else:
            hit = pick_workbook(self.workbooks, which)
            if len(hit) != 1:
                raise LookupError(f"no workbook {which!r}: use one of " +
                                  ", ".join(f"{n} ({i})" for i, n, _ in self.workbooks))
            wid, name, db = hit[0]
        return wid, name, Path(db)

    @staticmethod
    def _sheets(con) -> list[str]:
        row = con.execute("SELECT value FROM meta WHERE key = 'sheets'").fetchone()
        return json.loads(row[0]) if row else []

    def _sheet(self, con, name) -> str:
        sheets = self._sheets(con)
        want = str(name).strip().strip("'").lower()
        hit = [s for s in sheets if s.lower() == want] or [s for s in sheets if s.lower().strip() == want.strip()]
        if not hit:
            raise LookupError(f"no sheet {name!r}: the sheets are " + ", ".join(quote_sheet(s) for s in sheets))
        return hit[0]

    def _ref(self, con, text, sheet=None):
        """(sheet, r1, c1, r2, c2) of a cell or range, whole rows and columns cut to the sheet's used range."""
        text = str(text or "").strip()
        ref = parse_ref(text)
        if ref is None and "!" in text:  # a sheet name with spaces, written without its quotes
            name, _, rest = text.rpartition("!")
            ref = parse_ref(rest)
            sheet = name.strip().strip("'").replace("''", "'") if ref is not None else sheet
        if ref is None:
            raise LookupError(f"{text!r} is not a cell or range such as Sheet1!B9 or 'My Sheet'!A1:H20")
        name = ref.sheet or sheet
        if name in (None, ""):
            sheets = self._sheets(con)
            if len(sheets) != 1:
                raise LookupError(f"{text}: say which sheet, as in {quote_sheet(sheets[0]) if sheets else 'Sheet1'}!"
                                  f"{text} (sheets: " + ", ".join(quote_sheet(s) for s in sheets) + ")")
            name = sheets[0]
        s = self._sheet(con, name)
        r_max, c_max = con.execute("SELECT MAX(row), MAX(col) FROM cells WHERE sheet = ?", (s,)).fetchone()
        r1, c1 = ref.r1 or 1, ref.c1 or 1
        r2 = ref.r2 if ref.r2 is not None else (r_max or 1)
        c2 = ref.c2 if ref.c2 is not None else (c_max or 1)
        return s, r1, c1, r2, c2

    def _cell(self, con, text, sheet=None) -> str:
        s, r1, c1, r2, c2 = self._ref(con, text, sheet)
        if (r1, c1) != (r2, c2):
            raise LookupError(f"{text!r} is a range: give one cell, such as {addr(s, r1, c1)}")
        return addr(s, r1, c1)

    def _kept(self, rid: str, columns: list[str], rows: list[list], view: dict, sources: list[dict],
              book: tuple[str, str], truncated: bool = False) -> dict:
        wid, name = book
        return {"result_id": rid, "sql": "", "tables": [], "columns": columns, "rows": rows, "row_count": len(rows),
                "truncated": truncated, "view": view,
                "sources": [{**s, "workbook": name, "workbook_id": wid} for s in sources]}

    def _view_id(self) -> str:
        self.views += 1
        return f"v{self.views}"

    def dispatch(self, tool: str, args: dict) -> dict:
        a = args or {}
        try:
            if tool == "workbook_map":
                return self.workbook_map(a.get("workbook"))
            if tool == "find_cells":
                return self.find_cells(a.get("workbook"), a.get("query") or a.get("text"), a.get("sheet"))
            if tool == "read_range":
                return self.read_range(a.get("workbook"), a.get("range") or a.get("cells") or a.get("cell"),
                                       a.get("sheet"))
            if tool == "trace_cell":
                return self.trace_cell(a.get("workbook"), a.get("cell"), a.get("direction"), a.get("depth"),
                                       a.get("sheet"))
            if tool == "list_issues":
                return self.list_issues(a.get("workbook"), a.get("severity"), a.get("kind"), a.get("sheet"),
                                        a.get("cell"))
            if tool == "sandbox_edit":
                return self.sandbox_edit(a.get("workbook"), a.get("edits"), bool(a.get("reset")))
        except (LookupError, WhatIfError) as e:
            return {"error": str(e)}
        except sqlite3.Error as e:
            return {"error": f"the workbook's database could not be read: {e}"[:300]}
        return {"error": f"unknown tool {tool!r}"}

    # ---- looking --------------------------------------------------------------------------------------------------

    def workbook_map(self, which=None) -> dict:
        wid, name, db = self._book(which)
        con = _ro(db)
        try:
            issues = dict(con.execute(
                "SELECT c.sheet, COUNT(*) FROM issues i JOIN cells c ON c.cell_id = i.cell_id GROUP BY c.sheet"))
            headings: dict[int, list[str]] = {}
            for tid, header in con.execute("SELECT table_id, header FROM fields ORDER BY table_id, col"):
                text = _label(header, MAP_HEADING_CHARS)
                if text and not AUTO_HEADING.fullmatch(text):
                    headings.setdefault(tid, []).append(text)
            tables: dict[str, list[dict]] = {}
            boxes: dict[str, list[tuple]] = {}   # where each sheet's tables are, to leave their cells out of its labels
            for tid, tname, sheet, hdr, r1, r2, c1, c2, total in con.execute(
                    "SELECT table_id, name, sheet, header_row, row_start, row_end, col_start, col_end, total_row "
                    "FROM tables ORDER BY sheet, row_start"):
                top = hdr if hdr else r1
                boxes.setdefault(sheet, []).append((top, r2, c1, c2))
                cols = headings.get(tid, [])
                first = (self._first_rows(con, db, sheet, r1, min(r2, r1 + MAP_SAMPLE_ROWS - 1), c1, c2)
                         if len(tables.get(sheet, [])) < MAP_SAMPLE_TABLES else [])
                tables.setdefault(sheet, []).append(
                    {"name": tname, "range": f"{num_to_col(c1)}{top}:{num_to_col(c2)}{r2}",
                     **({"header_row": hdr} if hdr else {}), **({"total_row": total} if total else {}),
                     **({"columns": cols[:MAP_COLUMNS] + (["…"] if len(cols) > MAP_COLUMNS else [])} if cols else {}),
                     **({"first_rows": first} if first else {})})
            stats = {s: (r1, c1, r2, c2, n, nf) for s, r1, c1, r2, c2, n, nf in con.execute(
                "SELECT sheet, MIN(row), MIN(col), MAX(row), MAX(col), COUNT(*), COUNT(formula) FROM cells "
                "GROUP BY sheet")}
            order = self._sheets(con)
            budget = max(MAP_LABEL_CHARS, min(MAP_SHEET_CHARS, MAP_TEXT_BUDGET // max(1, len(stats))))
            rows, sheets = [], []
            for s in order:
                if s not in stats:
                    rows.append([s, "", 0, 0, 0, 0])
                    sheets.append({"sheet": s, "empty": True})
                    continue
                r1, c1, r2, c2, n, nf = stats[s]
                used = f"{num_to_col(c1)}{r1}:{num_to_col(c2)}{r2}"
                rows.append([s, used, n, nf, len(tables.get(s, [])), issues.get(s, 0)])
                labels = self._labels(con, db, s, boxes.get(s, []), budget)
                sheets.append({"sheet": s, "used_range": used, "cells": n, "formulas": nf,
                               **({"labels": labels} if labels else {}),
                               "tables": tables.get(s, [])[:12], "issues": issues.get(s, 0)})
            links = self._links(con)
            view = {"workbook": f"{name} ({wid})", "sheets": sheets,
                    **({"links": links} if links else {}),
                    "labelled_inputs": con.execute("SELECT COUNT(*) FROM params").fetchone()[0],
                    "issues_by_severity": dict(con.execute("SELECT severity, COUNT(*) FROM issues GROUP BY severity"))}
            _fit(view)
            return self._kept(self._view_id(), ["sheet", "used_range", "cells", "formulas", "tables", "issues"], rows,
                              view, [], (wid, name))
        finally:
            con.close()

    def _labels(self, con, db: Path, sheet: str, boxes: list[tuple], budget: int) -> list[str]:
        """What a sheet says outside its tables, in reading order: titles, notes and labelled figures ("WTI 16.5",
        "Date: 2001-11-14"), each text once (one repeated down a column is counted: "NOT COVERED (x120)"), at most
        `budget` characters in all."""
        def boxed(r, c):
            return any(top <= r <= bottom and left <= c <= right for top, bottom, left, right in boxes)

        count: dict[str, int] = {}
        found: list[tuple] = []
        for row, col, value in con.execute(
                "SELECT row, col, value FROM cells WHERE sheet = ? AND vtype = 'text' AND formula IS NULL "
                "ORDER BY row, col LIMIT ?", (sheet, MAP_SCAN_LABELS)):
            if boxed(row, col):
                continue
            text = _label(_value(value, None, None), MAP_LABEL_CHARS)
            if not text:
                continue
            if text not in count:
                found.append((row, col, text))
            count[text] = count.get(text, 0) + 1
        # the figure to the right of each label: "WTI" 16.5, "Date:" 2001-11-14
        beside: dict[tuple, tuple] = {}
        keys = sorted({r * 100_000 + c + 1 for r, c, _ in found})
        for i in range(0, len(keys), 900):
            chunk = keys[i:i + 900]
            for row, col, value, cached, formula in con.execute(
                    "SELECT row, col, value, cached, formula FROM cells WHERE sheet = ? AND vtype != 'text' AND "
                    f"row * 100000 + col IN ({','.join('?' * len(chunk))})", (sheet, *chunk)):
                v = self._val(db, sheet, row, col, value, cached, formula)
                if v is not None and v != "":
                    beside[(row, col - 1)] = v
        # a list of names down a column or along a row (the row and column headings of a pivot table, codes) is one
        # item, so the titles and notes after it still fit; a label with a figure beside it is never folded in
        runs, taken = [], {i for i, (r, c, _) in enumerate(found) if (r, c) in beside}
        labelled = set(taken)
        for axis in (1, 0):  # down a column, then along a row
            lines: dict[int, list[int]] = {}
            for i, cell in enumerate(found):
                if i not in taken:
                    lines.setdefault(cell[axis], []).append(i)
            for idx in lines.values():
                run = idx[:1]
                for i in idx[1:] + [None]:
                    if i is not None and found[i][1 - axis] - found[run[-1]][1 - axis] <= 2:
                        run.append(i)
                        continue
                    if len(run) >= MAP_RUN:
                        (r1, c1, _), (r2, c2, _) = found[run[0]], found[run[-1]]
                        names = ", ".join(found[j][2] for j in run[:3])
                        runs.append((r1, c1, f"{num_to_col(c1)}{r1}:{num_to_col(c2)}{r2}: {names}, … "
                                             f"({len(run)} labels)"))
                        taken.update(run)
                    run = [i] if i is not None else []
        items = sorted([(r, c, t, False) for r, c, t in runs] +
                       [(r, c, t, True) for i, (r, c, t) in enumerate(found) if i not in taken or i in labelled])
        out, size = [], 0
        for row, col, text, single in items:
            if len(out) == MAP_LABELS:
                out.append("…")
                break
            if not single:
                item = text
                if out and size + len(item) > budget:
                    out.append("…")
                    break
                out.append(item)
                size += len(item) + 3
                continue
            if count[text] > 1:  # a label used again and again: the figure beside one of them would mislead
                item = f"{text} (x{count[text]})"
                if out and size + len(item) > budget:
                    out.append("…")
                    break
                out.append(item)
                size += len(item) + 3
                continue
            item = text
            v = beside.get((row, col))
            if isinstance(v, str):  # a date
                item += " " + _label(v, 24)
            elif v is not None:
                item += " " + shown(v)
            if out and size + len(item) > budget:
                out.append("…")
                break
            out.append(item)
            size += len(item) + 3
        return out

    def _first_rows(self, con, db: Path, sheet: str, r1: int, r2: int, c1: int, c2: int) -> list[str]:
        """A table's first rows as their values, "WTI | 16.5", each cut to MAP_SAMPLE_CHARS: what the table holds."""
        rows: dict[int, list[str]] = {}
        for row, col, value, cached, formula in con.execute(
                "SELECT row, col, value, cached, formula FROM cells WHERE sheet = ? AND row BETWEEN ? AND ? "
                "AND col BETWEEN ? AND ? ORDER BY row, col", (sheet, r1, r2, c1, c2)):
            v = self._val(db, sheet, row, col, value, cached, formula)
            if v is None or v == "":
                continue
            text = _label(v, MAP_HEADING_CHARS) if isinstance(v, str) else shown(v)
            rows.setdefault(row, []).append(text)
        return [_label(" | ".join(cells), MAP_SAMPLE_CHARS) for _, cells in sorted(rows.items())]

    @staticmethod
    def _links(con) -> dict:
        """How the sheets use each other: the lookups (VLOOKUP, INDEX/MATCH, …) counted by the sheet they are on and
        the range they look in, and the formulas that read another sheet, counted by pair of sheets."""
        groups: dict[tuple, list] = {}
        for cell_id, function, key_range, return_range in con.execute(
                "SELECT cell_id, function, key_range, return_range FROM relations ORDER BY relation_id"):
            g = groups.setdefault((_position(cell_id)[0], function or "", key_range or "", return_range or ""),
                                  [0, cell_id])
            g[0] += 1
        lookups = [{"on": sheet, "function": fn, **({"looks_up": key} if key else {}),
                    **({"returns": ret} if ret else {}), "cells": n, "first": first}
                   for (sheet, fn, key, ret), (n, first) in sorted(groups.items(), key=lambda g: -g[1][0])]
        reads = [{"sheet": dst, "reads_from": src, "cells": n} for dst, src, n in con.execute(
            "SELECT d.sheet, COALESCE(c.sheet, r.sheet) AS src, COUNT(DISTINCT e.dst_cell) AS n FROM edges e "
            "JOIN cells d ON d.cell_id = e.dst_cell "
            "LEFT JOIN cells c ON e.src_kind = 'cell' AND c.cell_id = e.src_id "
            "LEFT JOIN ranges r ON e.src_kind = 'range' AND r.range_id = e.src_id "
            "GROUP BY d.sheet, src HAVING src IS NOT NULL AND src != d.sheet ORDER BY n DESC LIMIT ?",
            (MAP_LINKS,))]
        return {**({"lookups": lookups[:MAP_LINKS]} if lookups else {}),
                **({"reads_other_sheets": reads} if reads else {})}

    def read_range(self, which, rng, sheet=None) -> dict:
        wid, name, db = self._book(which)
        con = _ro(db)
        try:
            s, r1, c1, r2, c2 = self._ref(con, rng, sheet)
            found = con.execute(
                "SELECT cell_id, a1, row, col, value, cached, formula, semantic FROM cells WHERE sheet = ? AND row "
                "BETWEEN ? AND ? AND col BETWEEN ? AND ? ORDER BY row, col", (s, r1, r2, c1, c2)).fetchall()
            rng_a1 = f"{num_to_col(c1)}{r1}" + ("" if (r1, c1) == (r2, c2) else f":{num_to_col(c2)}{r2}")
            rows, lines, line, at, size, cut = [], [], [], None, 0, False
            for cid, a1, row, col, value, cached, formula, sem in found:
                v = self._val(db, s, row, col, value, cached, formula)
                text = _cell_text(a1, v, formula)
                if len(rows) >= MAX_CELLS or size + len(text) > MAX_GRID_CHARS:
                    cut = True
                    break
                if row != at:
                    if line:
                        lines.append(f"row {at}: " + " | ".join(line))
                    line, at = [], row
                line.append(text)
                size += len(text) + 3
                rows.append([cid, v, formula, sem])
            if line:
                lines.append(f"row {at}: " + " | ".join(line))
            view = {"sheet": s, "range": rng_a1, "cells": len(found), "formulas": sum(1 for x in found if x[6]),
                    "write_cells_as": rows[0][0] if rows else None,
                    "grid": "\n".join(lines) if lines else "(no cell in this range holds anything)"}
            if cut:
                view["truncated"] = (f"only the first {len(rows)} of {len(found)} cells are shown (up to "
                                     f"{rows[-1][0].rsplit('!', 1)[1]}): read the rest as a second, smaller range")
            return self._kept(self._view_id(), ["cell", "value", "formula", "name"], rows, view,
                              [{"sheet": s, "range": rng_a1, "table_title": "cells read"}], (wid, name), cut)
        finally:
            con.close()

    def _neighbours(self, con, db: Path, sheet: str, row: int, col: int) -> tuple[str, str]:
        """The next few filled cells to the right of a cell and below it, as text."""
        cols = "a1, row, col, value, cached, formula"
        right = con.execute(f"SELECT {cols} FROM cells WHERE sheet = ? AND row = ? AND col > ? ORDER BY col LIMIT ?",
                            (sheet, row, col, NEIGHBOURS)).fetchall()
        below = con.execute(f"SELECT {cols} FROM cells WHERE sheet = ? AND col = ? AND row > ? ORDER BY row LIMIT ?",
                            (sheet, col, row, 3)).fetchall()
        text = lambda xs: " | ".join(_cell_text(a1, self._val(db, sheet, r, c, v, ca, f), f, MAX_NEAR_TEXT)  # noqa: E731
                                     for a1, r, c, v, ca, f in xs)
        return text(right), text(below)

    def find_cells(self, which, query, sheet=None) -> dict:
        wid, name, db = self._book(which)
        words = _words(query)
        if not words:
            raise LookupError('give the words to look for, as in {"query": "tax rate"}')
        con = _ro(db)
        try:
            where, args = [], []
            if sheet not in (None, ""):
                where.append("sheet = ?")
                args.append(self._sheet(con, sheet))
            if str(query).isascii():  # SQLite lowers ASCII only: other text is matched below, in Python
                hay = "lower(coalesce(value, '') || ' ' || coalesce(semantic, '') || ' ' || coalesce(formula, ''))"
                where.append("(" + " OR ".join(f"{hay} LIKE ?" for _ in words) + ")")
                args += [f"%{w}%" for w in words]
            else:
                where.append("(vtype = 'text' OR semantic IS NOT NULL)")
            found = []
            for x in con.execute("SELECT cell_id, sheet, row, col, value, cached, formula, semantic FROM cells"
                                 + (" WHERE " + " AND ".join(where) if where else "") + f" LIMIT {MAX_SCAN}", args):
                v = _value(x[4], x[5], x[6])
                text = _plain(v) if isinstance(v, str) and x[6] is None else ""
                rest = _plain(f"{x[7] or ''} {x[6] or ''}")
                in_text = sum(w in text for w in words)
                hit = sum(w in text or w in rest for w in words)
                if hit:
                    found.append((hit, in_text, len(text), x))
            best = max((f[0] for f in found), default=0)
            if best < (len(words) + 1) // 2:
                best, found = 0, []
            # the cells that hold the most of the words: a label that says them first (the shortest first), then the
            # cells named by them, in the sheet's order
            found = sorted((f for f in found if f[0] == best),
                           key=lambda f: (0 if f[1] == best else 1, f[2] if f[1] == best else 0, f[3][1], f[3][2],
                                          f[3][3]))
            rows, hits = [], []
            for _, _, _, (cid, s, row, col, value, cached, formula, sem) in found[:MAX_FOUND]:
                v = self._val(db, s, row, col, value, cached, formula)
                # a label's value is beside or under it; a number or formula found by its name is the value itself
                right, below = (self._neighbours(con, db, s, row, col) if isinstance(v, str) and not formula
                                else ("", ""))
                rows.append([cid, v, formula, sem, right, below])
                hits.append({"cell": cid, "value": shown(v), **({"formula": formula} if formula else {}),
                             **({"name": sem} if sem else {}), **({"right": right} if right else {}),
                             **({"below": below} if below else {})})
            view = {"found": len(found), "cells": hits}
            if not found:
                view["hint"] = ("no cell holds these words: try fewer or other words (a label is often shortened or "
                                "abbreviated), or workbook_map and read_range")
            else:
                if best < len(words):
                    hay = _plain(" ".join(f"{r[1] if isinstance(r[1], str) else ''} {r[3] or ''} {r[2] or ''}"
                                          for r in rows))
                    view["note"] = ("no cell holds all the words; these hold the most of them (not found: "
                                    + ", ".join(w for w in words if w not in hay) + ")")
                if len(found) > len(hits):
                    view["more"] = (f"the first {len(hits)} of {len(found)} are shown: add the column's heading (a year, "
                                    "a quarter, a column name) or the row's label to the words to narrow them down")
            return self._kept(self._view_id(), ["cell", "value", "formula", "name", "right", "below"], rows, view,
                              [{"sheet": parse_ref(r[0]).sheet, "range": r[0].rsplit("!", 1)[1],
                                "table_title": "cell found"} for r in rows[:6]], (wid, name), len(found) > len(hits))
        finally:
            con.close()

    def rows_by_label(self, which, sheet: str, column: str, text) -> list[tuple[str, str]]:
        """The label cells of a table's rows on `sheet` that hold every word of `text`: [(cell id, label)], in the
        sheet's order. A row's label cell is named Table["label"].column, or Table.total.column in the table's total
        row, whether or not the row is in the SQL table (a total or subtotal row is not): this is how run_sql can
        say that a row it did not find is on the sheet."""
        words = _words(text)
        if not words:
            return []
        try:
            _, _, db = self._book(which)
            con = _ro(db)
        except (LookupError, sqlite3.Error):
            return []
        try:
            out = []
            for cid, value, cached, formula in con.execute(
                    "SELECT cell_id, value, cached, formula FROM cells WHERE sheet = ? AND (semantic LIKE ? OR "
                    "semantic LIKE ?) ORDER BY row, col", (sheet, f"%].{column}", f"%.total.{column}")):
                v = _value(value, cached, formula)
                if isinstance(v, str) and all(w in _plain(v) for w in words):
                    out.append((cid, " ".join(v.split())))
            return out
        except sqlite3.Error:
            return []
        finally:
            con.close()

    def _reads_it(self, con, cid: str) -> list[str]:
        """The cells whose formula reads `cid`, directly or inside a range."""
        ref = parse_ref(cid)
        out = [r[0] for r in con.execute("SELECT dst_cell FROM edges WHERE src_kind = 'cell' AND src_id = ?", (cid,))]
        ranges = [r[0] for r in con.execute(
            "SELECT range_id FROM ranges WHERE sheet = ? AND (r1 IS NULL OR r1 <= ?) AND (r2 IS NULL OR r2 >= ?) "
            "AND (c1 IS NULL OR c1 <= ?) AND (c2 IS NULL OR c2 >= ?)", (ref.sheet, ref.r1, ref.r1, ref.c1, ref.c1))]
        for i in range(0, len(ranges), 400):
            part = ranges[i:i + 400]
            out += [r[0] for r in con.execute(
                f"SELECT dst_cell FROM edges WHERE src_kind = 'range' AND src_id IN ({','.join('?' * len(part))})",
                part)]
        return list(dict.fromkeys(out))

    def _read_from(self, con, cid: str) -> list[str]:
        return [r[0] for r in con.execute("SELECT DISTINCT src_cell FROM deps WHERE dst_cell = ?", (cid,))]

    def trace_cell(self, which, cell, direction=None, depth=None, sheet=None) -> dict:
        wid, name, db = self._book(which)
        back = str(direction or "precedents").lower().startswith("dep")
        try:
            depth = max(1, min(MAX_DEPTH, int(depth)))
        except (TypeError, ValueError):
            depth = 2
        con = _ro(db)
        try:
            start = self._cell(con, cell, sheet)
            step = self._reads_it if back else self._read_from
            level, seen, order = [start], {start: 0}, []
            for d in range(1, depth + 1):
                nxt = []
                for c in level:
                    for x in step(con, c):
                        if x not in seen:
                            seen[x] = d
                            nxt.append(x)
                nxt.sort(key=_position)
                order += nxt
                level = nxt
                if not level or len(order) > 2000:
                    break

            def facts(cid):
                row = con.execute("SELECT sheet, row, col, value, cached, formula, semantic FROM cells WHERE "
                                  "cell_id = ?", (cid,)).fetchone()
                return (None, None, None) if row is None else (self._val(db, *row[:6]), row[5], row[6])

            v0, f0, n0 = facts(start)
            if v0 is None and f0 is None and not order:
                raise LookupError(f"{start} is empty and nothing reads it: check the address (find_cells helps)")
            rows = [[start, 0, v0, f0, n0]]
            for cid in order[:MAX_TRACE]:
                v, f, n = facts(cid)
                rows.append([cid, seen[cid], v, f, n])
            per_level = Counter(seen[c] for c in order)
            view = {"cell": start, "value": shown(v0), **({"formula": f0} if f0 else {"typed": True}),
                    **({"name": n0} if n0 else {}),
                    "direction": "dependents: cells calculated from it" if back else
                                 "precedents: cells it is calculated from",
                    "cells_per_level": {str(k): n for k, n in sorted(per_level.items())},
                    "cells": [{"cell": r[0], "level": r[1], "value": shown(r[2]), **({"formula": r[3]} if r[3] else {}),
                               **({"name": r[4]} if r[4] else {})} for r in rows[1:]]}
            if not f0 and not back:
                view["note"] = "this cell holds a typed value, not a formula: it is calculated from nothing"
            if len(order) > MAX_TRACE:
                view["truncated"] = f"the first {MAX_TRACE} of {len(order)} cells are shown"
            return self._kept(self._view_id(), ["cell", "level", "value", "formula", "name"], rows, view,
                              [{"sheet": parse_ref(start).sheet, "range": start.rsplit("!", 1)[1],
                                "table_title": "cell traced"}], (wid, name), len(order) > MAX_TRACE)
        finally:
            con.close()

    def list_issues(self, which=None, severity=None, kind=None, sheet=None, cell=None) -> dict:
        from ..explain import KINDS, Explainer, _ranked  # noqa: PLC0415 - explain reads the whole database: only here
        from ..fixes import recommend  # noqa: PLC0415

        wid, name, db = self._book(which)
        lang = self.lang if self.lang in ("en", "zh") else "en"
        con = _ro(db)
        try:
            issues = _ranked(con)
            total = len(issues)
            if severity not in (None, ""):
                issues = [i for i in issues if i["severity"] == str(severity).lower()]
            if kind not in (None, ""):
                k = str(kind).lower().replace(" ", "_")
                issues = [i for i in issues if i["kind"] == k or k in i["kind"]]
            if sheet not in (None, ""):
                s = self._sheet(con, sheet)
                issues = [i for i in issues if parse_ref(i["cell"]) and parse_ref(i["cell"]).sheet == s]
            if cell not in (None, ""):
                cid = self._cell(con, cell, sheet)
                issues = [i for i in issues if i["cell"] == cid]
            ex = Explainer(con, markdown=True)
            title = lambda k: KINDS.get(k, {}).get(lang, (k.replace("_", " "),))[0]  # noqa: E731
            try:  # the fix of each issue as cells and their new contents (fixes.recommend), where it has one
                fixes = {(f["cell"], f["kind"], f["detail"]): f for f in recommend(db)["issues"]}
            except Exception:  # noqa: BLE001 - an issue is still listed and explained without it
                fixes = {}
            rows, listed, others = [], [], {}
            for n, i in enumerate(issues):
                text = fix = None
                if n < EXPLAINED:
                    item = {"cell": i["cell"], "problem": title(i["kind"]), "severity": i["severity"]}
                    known = fixes.get((i["cell"], i["kind"], i["detail"])) or {}
                    if (known.get("current") or {}).get(i["cell"]) not in (None, ""):
                        item["contents"] = known["current"][i["cell"]]
                    try:
                        e = ex.explain(i, lang)
                        text, fix = e["text"], e["fix"]
                        item.update({k: v for k, v in (("explanation", e["text"]), ("fix", e["fix"]),
                                                       ("affects", e["impact"])) if v})
                    except Exception:  # noqa: BLE001 - an issue this cannot put in words is still listed
                        pass
                    edits = (known.get("recommendation") or {}).get("edits") or {}
                    if edits and len(edits) <= MAX_FIX_CELLS and len(json.dumps(edits)) <= MAX_FIX_CHARS:
                        item["fix_edits"] = edits
                    elif edits:
                        item["fix_changes_cells"] = len(edits)
                    listed.append(item)
                else:
                    g = others.setdefault((i["kind"], i["severity"]), {"problem": title(i["kind"]),
                                                                        "severity": i["severity"], "count": 0, "cells": []})
                    g["count"] += 1
                    if len(g["cells"]) < GROUP_CELLS:
                        g["cells"].append(i["cell"])
                if len(rows) < MAX_ISSUES:
                    rows.append([i["cell"], i["kind"], i["severity"], text or i["detail"], fix])
            view = {"workbook": f"{name} ({wid})", "issues_in_workbook": total, "matching": len(issues),
                    "by_severity": dict(Counter(i["severity"] for i in issues)),
                    "by_kind": {title(k): n for k, n in Counter(i["kind"] for i in issues).most_common(10)},
                    "issues": listed}
            if others:
                view["other_issues"] = list(others.values())[:12]
                view["note"] = (f"the {len(listed)} most serious are explained; the others are counted by kind with "
                                "their first cells. Filter by kind, severity, sheet or cell to have others explained.")
            if not issues:
                view["note"] = ("the audit found nothing here" if not total else
                                "no issue matches these filters: call list_issues without them")
            return self._kept(self._view_id(), ["cell", "kind", "severity", "detail", "fix"], rows, view,
                              [{"sheet": parse_ref(r[0]).sheet, "range": r[0].rsplit("!", 1)[1],
                                "table_title": "issue"} for r in rows[:6] if parse_ref(r[0])], (wid, name),
                              len(issues) > len(rows))
        finally:
            con.close()

    # ---- trying ---------------------------------------------------------------------------------------------------

    def sandbox_edit(self, which, edits, reset: bool = False) -> dict:
        wid, name, db = self._book(which)
        if reset:
            self.sandbox.pop(wid, None)
        if not isinstance(edits, dict) or not edits:
            if reset:
                self.runs += 1
                return self._kept(f"x{self.runs}", ["kind", "cell", "label", "before", "after", "delta", "status"], [],
                                  {"sandbox": {}, "note": "the sandbox is empty again: the workbook as stored"}, [],
                                  (wid, name))
            raise WhatIfError('edits must be an object such as {"Quote!G17": "=E17*F17"}')
        eng = Engine.cached(db)
        tried = dict(self.sandbox.get(wid, {}))
        con = _ro(db)
        try:
            for cell, content in edits.items():
                text = "" if content is None else str(content) if isinstance(content, str) else json.dumps(content)
                tried[eng.cell_id(eng.key(self._cell(con, cell)))] = text.strip()
            was = {}  # what each edited cell holds in the workbook: a fix edits that, it does not start from nothing
            for cell in tried:
                held = con.execute("SELECT value, formula FROM cells WHERE cell_id = ?",
                                   (self._cell(con, cell),)).fetchone()
                was[cell] = "" if held is None else held[1] or shown(_value(held[0], None, None)).strip('"')
        finally:
            con.close()
        r = eng.preview(tried)             # raises on a formula the twin cannot compute: the sandbox keeps what it had
        self.sandbox[wid] = tried
        rows = [["edit" if x["edited"] else "effect", x["cell"], x["label"], x["base"], x["value"], x["delta"],
                 x["status"]] for x in r["cells"]]
        shown_rows = rows[:len(tried) + MAX_EFFECTS]
        item = lambda x: {"cell": x[1], **({"label": x[2]} if x[2] else {}), "before": x[3], "after": x[4],  # noqa: E731
                          **({"delta": x[5]} if x[5] is not None else {}),
                          **({"status": x[6]} if x[6] in UNTRUSTED else {})}
        view = {"sandbox": tried,
                "edited": [{**item(x), "contents_before": was.get(x[1], ""), "contents_after": tried.get(x[1], "")}
                           for x in shown_rows if x[0] == "edit"],
                "cells_that_change": r["n_changed"],
                "effects": [item(x) for x in shown_rows if x[0] == "effect"],
                "note": "tried in the sandbox only: the workbook is unchanged. Use propose_correction to record the "
                        "change for the user's approval."}
        if not r["n_changed"]:
            view["note"] = "no other cell's value changes with these edits. " + view["note"]
        if r["truncated"] or len(rows) > len(shown_rows):
            view["truncated"] = f"{len(view['effects'])} of {r['n_changed']} changed cells are listed, key results first"
        warn = {"untranslated_reads": "some cells that read the edited cells cannot be recomputed by the twin and keep "
                                      "Excel's saved values: the effect shown is not complete",
                "not_checked": "the twin was not checked against Excel yet: treat these values as unverified"}
        if r["notices"]:
            view["warnings"] = [warn.get(n["code"], n["code"]) for n in r["notices"]]
        self.runs += 1
        return self._kept(f"x{self.runs}", ["kind", "cell", "label", "before", "after", "delta", "status"], shown_rows,
                          view, [{"sheet": parse_ref(c).sheet, "range": c.rsplit("!", 1)[1],
                                  "table_title": "tried in the sandbox"} for c in list(tried)[:6]], (wid, name),
                          len(rows) > len(shown_rows))
