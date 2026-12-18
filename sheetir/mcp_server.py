"""SheetTwin as a Model Context Protocol server: any MCP client (Claude Desktop, Claude Code, an IDE agent) gets
tools over workbooks SheetTwin has already parsed: the clean tables, the audit's issues, cell traces and the twin.
The chat agent's sandbox and its proposals (sheetir/agent/workbook_tools.py, whatif_tools.py) are not served.

    sheetir mcp --data data                      stdio, for a client that starts the server itself
    sheetir mcp --data data --http --port 8770   streamable HTTP at http://127.0.0.1:8770/mcp

Everything here is read-only. The workbook, its SheetIR database and its catalog are opened read-only; what-if runs on
the Python twin in memory and is not recorded in the project's history; there is no tool that changes the data (the
chat's propose_correction is left out, since a proposal is a record in the history).

    list_workbooks                                     the parsed workbooks, with ids
    workbook_overview(workbook)                        sheets, counts, parse and twin status, issues by kind
    list_issues(workbook, severity?, kind?, limit?)    what the audit found, each with its cell
    trace_cell(workbook, cell, depth?)                 a cell's formula and the cells it is calculated from
    search_tables / describe_table / run_sql           the catalog of clean tables: guarded, read-only SQL
    model_cells / what_if / sensitivity / goal_seek    the verified Python twin

Needs the `mcp` package (`pip install mcp`), which SheetTwin itself does not depend on.
"""

from __future__ import annotations

import functools
import json
import os
import re
import sqlite3
from pathlib import Path

from .agent.tools import Toolbox, jsonable
from .agent.whatif_tools import WhatIfTools
from .catalog.store import CatalogHandle
from .refs import addr, parse_ref
from .store import TRACE_SQL

_ID_RE = re.compile(r"^[0-9a-f]{12}$")
MAX_ISSUES = 200
MAX_TRACE = 200

INSTRUCTIONS = """SheetTwin has parsed these Excel workbooks into a checked model: every cell and formula, the tables,
the issues an audit found, and a Python twin of the formulas that was compared with Excel. Start with list_workbooks.
For a question about the values in tables, use search_tables, then describe_table, then run_sql; never add numbers up
yourself. For "what if" questions use what_if, sensitivity or goal_seek, which run the twin; a row whose status is
not_recomputed, failed or depends_on_failed cannot be trusted. For how a number is calculated, use trace_cell.
Nothing here changes the workbook."""


class Workbooks:
    """The parsed workbooks of one data directory."""

    def __init__(self, data: str | Path):
        self.data = Path(data)

    def all(self) -> list[dict]:
        out = []
        if not self.data.is_dir():
            return out
        for p in sorted(self.data.iterdir()):
            if p.is_dir() and _ID_RE.match(p.name) and (p / "ir.db").exists():
                out.append({"id": p.name, "name": self._name(p), "folder": p})
        return out

    @staticmethod
    def _name(folder: Path) -> str:
        try:
            return json.loads((folder / "source.json").read_text(encoding="utf-8"))["name"]
        except (OSError, ValueError, KeyError):
            files = [f.name for f in folder.iterdir() if f.suffix.lower() in (".xlsx", ".xlsm", ".xls", ".ods", ".csv")]
            return files[0] if files else folder.name

    def pick(self, which: str | None) -> dict:
        books = self.all()
        if not books:
            raise LookupError(f"no parsed workbook in {self.data}")
        if which in (None, ""):
            if len(books) == 1:
                return books[0]
            raise LookupError("say which workbook: " + ", ".join(f"{b['name']} ({b['id']})" for b in books))
        w = str(which).strip().lower()
        hit = [b for b in books if b["id"] == w or b["name"].lower() == w or b["name"].lower().rsplit(".", 1)[0] == w]
        if not hit:
            hit = [b for b in books if w in b["name"].lower()]
        if len(hit) != 1:
            raise LookupError(("no workbook" if not hit else "several workbooks match") + f" {which!r}: use one of " +
                              ", ".join(f"{b['name']} ({b['id']})" for b in (hit or books)))
        return hit[0]


def _ro(db: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)


def _meta(con: sqlite3.Connection) -> dict:
    out = {}
    for k, v in con.execute("SELECT key, value FROM meta"):
        try:
            out[k] = json.loads(v)
        except (TypeError, ValueError):
            out[k] = v
    return out


def _tool(fn):
    """A tool never raises: a problem comes back as {"error": …} for the model to act on. The method keeps its
    signature, which the MCP SDK reads the tool's parameters from."""
    @functools.wraps(fn)
    def run(*a, **kw):
        try:
            return jsonable(fn(*a, **kw))
        except LookupError as e:
            return {"error": str(e)}
        except Exception as e:  # noqa: BLE001
            return {"error": f"{type(e).__name__}: {e}"[:400]}
    return run


class Tools:
    """The tools, as plain methods (the server below only registers them)."""

    def __init__(self, data: str | Path):
        self.books = Workbooks(data)

    # ---- the workbook ------------------------------------------------------------------------------------------------

    @_tool
    def list_workbooks(self) -> dict:
        out = []
        for b in self.books.all():
            con = _ro(b["folder"] / "ir.db")
            try:
                q = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
                out.append({"id": b["id"], "name": b["name"], "formula_cells": q("SELECT COUNT(*) FROM cells WHERE vtype='formula'"),
                            "tables": q("SELECT COUNT(*) FROM tables"), "issues": q("SELECT COUNT(*) FROM issues"),
                            "has_catalog": (b["folder"] / "catalog.json").exists()})
            finally:
                con.close()
        return {"workbooks": out}

    @_tool
    def workbook_overview(self, workbook: str | None = None) -> dict:
        b = self.books.pick(workbook)
        con = _ro(b["folder"] / "ir.db")
        try:
            meta = _meta(con)
            q = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
            twin = meta.get("twin") if isinstance(meta.get("twin"), dict) else None
            return {
                "id": b["id"], "name": b["name"], "sheets": meta.get("sheets"),
                "cells": q("SELECT COUNT(*) FROM cells"), "formula_cells": q("SELECT COUNT(*) FROM cells WHERE vtype='formula'"),
                "formula_groups": q("SELECT COUNT(*) FROM formula_groups"),
                "tables": [{"name": n, "sheet": s} for n, s in con.execute("SELECT name, sheet FROM tables ORDER BY table_id LIMIT 60")],
                "parameters": q("SELECT COUNT(*) FROM params"),
                "parse_status": meta.get("parse_status"),
                "twin_status": (twin or {}).get("status", "not checked"),
                "issues_by_severity": dict(con.execute("SELECT severity, COUNT(*) FROM issues GROUP BY severity")),
                "issues_by_kind": dict(con.execute("SELECT kind, COUNT(*) FROM issues GROUP BY kind ORDER BY 2 DESC")),
            }
        finally:
            con.close()

    @_tool
    def list_issues(self, workbook: str | None = None, severity: str | None = None, kind: str | None = None,
                    limit: int = 50) -> dict:
        b = self.books.pick(workbook)
        con = _ro(b["folder"] / "ir.db")
        try:
            where, args = [], []
            if severity:
                where.append("i.severity = ?")
                args.append(str(severity).lower())
            if kind:
                where.append("i.kind = ?")
                args.append(str(kind))
            cond = ("WHERE " + " AND ".join(where)) if where else ""
            total = con.execute(f"SELECT COUNT(*) FROM issues i {cond}", args).fetchone()[0]
            n = max(1, min(MAX_ISSUES, int(limit or 50)))
            rows = con.execute(
                f"""SELECT i.cell_id, i.kind, i.severity, i.detail, c.formula, c.value, c.semantic
                    FROM issues i LEFT JOIN cells c ON c.cell_id = i.cell_id {cond}
                    ORDER BY CASE i.severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, i.issue_id
                    LIMIT ?""", [*args, n]).fetchall()
            return {"workbook": b["name"], "total": total, "shown": len(rows),
                    "issues": [{"cell": c, "kind": k, "severity": s, "detail": d, "formula": f, "value": v, "name": sem}
                               for c, k, s, d, f, v, sem in rows]}
        finally:
            con.close()

    @_tool
    def trace_cell(self, cell: str, workbook: str | None = None, depth: int = 3) -> dict:
        b = self.books.pick(workbook)
        ref = parse_ref(str(cell))
        if ref is None or not ref.is_cell or ref.sheet is None:
            raise LookupError(f"expected a sheet-qualified cell like Quote!J5 or 'Income Statement'!B9, got {cell!r}")
        con = _ro(b["folder"] / "ir.db")
        try:
            sheets = {s.lower(): s for (s,) in con.execute("SELECT DISTINCT sheet FROM cells")}
            if ref.sheet.lower() not in sheets:
                raise LookupError(f"no sheet {ref.sheet!r}: sheets are {', '.join(sorted(sheets.values()))}")
            cid = addr(sheets[ref.sheet.lower()], ref.r1, ref.c1)
            rows = con.execute(TRACE_SQL, (cid, max(0, min(10, int(depth))))).fetchall()
            return {"workbook": b["name"], "cell": cid, "cells": len(rows), "truncated": len(rows) > MAX_TRACE,
                    "trace": [{"cell": c, "depth": d, "role": role, "name": sem, "formula": f, "value": v}
                              for c, d, role, sem, f, v in rows[:MAX_TRACE]]}
        finally:
            con.close()

    # ---- the catalog of clean tables ---------------------------------------------------------------------------------

    def _catalog(self, workbook) -> tuple[dict, Toolbox]:
        b = self.books.pick(workbook)
        h = CatalogHandle.open(b["folder"])
        if h is None or not h.cards:
            raise LookupError(f"{b['name']} has no catalog of tables: build it in the app (Re-parse)")
        return b, Toolbox(h)

    @_tool
    def search_tables(self, query: str, workbook: str | None = None, k: int = 8) -> dict:
        _, tb = self._catalog(workbook)
        try:
            return tb.search_catalog(query, k)
        finally:
            tb.close()

    @_tool
    def describe_table(self, table: str, workbook: str | None = None) -> dict:
        _, tb = self._catalog(workbook)
        try:
            return tb.describe_table(table)
        finally:
            tb.close()

    @_tool
    def run_sql(self, sql: str, workbook: str | None = None) -> dict:
        _, tb = self._catalog(workbook)
        try:
            out = tb.run_sql(sql)
            out.pop("result_id", None)
            return out
        finally:
            tb.close()

    # ---- the Python twin ---------------------------------------------------------------------------------------------

    def _twin(self, workbook) -> WhatIfTools:
        b = self.books.pick(workbook)
        return WhatIfTools([(b["id"], b["name"], b["folder"] / "ir.db")], None, "mcp")  # None: nothing is recorded

    @staticmethod
    def _plain(res: dict) -> dict:
        return {k: v for k, v in res.items() if k not in ("result_id", "sql", "tables")}

    @_tool
    def model_cells(self, workbook: str | None = None, query: str | None = None) -> dict:
        return self._plain(self._twin(workbook).dispatch("model_cells", {"query": query}))

    @_tool
    def what_if(self, changes: dict, workbook: str | None = None, outputs: list[str] | None = None) -> dict:
        return self._plain(self._twin(workbook).dispatch("what_if", {"changes": changes, "outputs": outputs}))

    @_tool
    def sensitivity(self, target: str, workbook: str | None = None, inputs: list[str] | None = None,
                    step: float = 0.1) -> dict:
        return self._plain(self._twin(workbook).dispatch(
            "sensitivity", {"target": target, "inputs": inputs, "step": step}))

    @_tool
    def goal_seek(self, target: str, goal: float, changing: str, workbook: str | None = None) -> dict:
        return self._plain(self._twin(workbook).dispatch(
            "goal_seek", {"target": target, "goal": goal, "changing": changing}))


DESCRIPTIONS = {
    "list_workbooks": "The Excel workbooks SheetTwin has parsed, with their ids. Call this first.",
    "workbook_overview": "One workbook at a glance: sheets, tables, number of formulas, whether the parse and the "
                         "Python twin were verified, and the audit's issues counted by severity and kind.",
    "list_issues": "The mistakes SheetTwin's audit found in a workbook (found by rules, the same every time): a formula "
                   "that differs from its column, a number typed over a formula, a total whose range stops short, "
                   "broken references and more. Each comes with its cell and formula. severity: high | medium | low.",
    "trace_cell": "How a cell is calculated: its formula and, level by level, the cells it reads (their formulas, "
                  "values and names). cell is sheet-qualified, e.g. Quote!J13 or 'Income Statement'!B9.",
    "search_tables": "Find the clean tables of a workbook that match a question (title, columns, row count).",
    "describe_table": "One table in full: columns with types and units, sample rows, relations to other tables, and "
                      "the sheet ranges it was read from.",
    "run_sql": "Run one read-only SELECT (DuckDB SQL) over the workbook's clean tables and get the rows. Use this for "
               "every number: totals, counts, rankings, comparisons.",
    "model_cells": "The workbook's labelled inputs and key outputs with their cell ids and current values: the cells "
                   "a what-if question is about. query filters by label or cell.",
    "what_if": "Recompute the workbook with some input cells changed, e.g. changes={\"Inputs!B3\": 340}. Runs the "
               "Python twin that was checked against Excel; the file is not changed. Returns each result that moved "
               "(base, value, delta) and how far it can be trusted (status).",
    "sensitivity": "Move each input the target reads by ±step (a fraction, default 0.1) and rank the inputs by how far "
                   "the target swings.",
    "goal_seek": "Find the value of the input cell `changing` that makes the result cell `target` equal `goal`.",
}


def build_server(data: str | Path, host: str = "127.0.0.1", port: int = 8770):
    try:
        from mcp.server.mcpserver import MCPServer as Server  # mcp 2.x
    except ImportError:
        try:
            from mcp.server.fastmcp import FastMCP as Server  # mcp 1.x
        except ImportError as e:
            raise SystemExit("the MCP server needs the `mcp` package: pip install mcp") from e

    tools = Tools(data)
    server = Server("sheettwin", instructions=INSTRUCTIONS)
    for name, text in DESCRIPTIONS.items():
        server.tool(name=name, description=text)(getattr(tools, name))
    return server


def serve(data: str | Path, http: bool = False, host: str = "127.0.0.1", port: int = 8770) -> None:
    server = build_server(data, host, port)
    if not http:
        server.run("stdio")
        return
    try:
        server.run("streamable-http", host=host, port=port)
    except TypeError:  # mcp 1.x takes host and port as settings
        server.settings.host, server.settings.port = host, port
        server.run("streamable-http")


def default_data() -> str:
    return os.environ.get("SHEETIR_DATA", "data")
