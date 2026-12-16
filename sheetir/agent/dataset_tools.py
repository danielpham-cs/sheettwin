"""The agent's tools for correcting a dataset's values (sheetir.dataset_edits): a person asks in the chat ("line 12 of
L0005.csv: the build time should be 83000"), the agent finds the value and proposes the change, and nothing changes
until a person approves it in the history, as for a workbook's propose_correction (whatif_tools.py).

    find_values {"dataset"?, "file"?, "layer"?, "part"?, "line"?, "filters"?: ["column:op:number"], "columns": [str]}
                the rows that match, each with its file, its line in that file and the values (at most 20)
    propose_value_change {"dataset"?, "changes": [{"file", "line", "column", "value"}], "reason": str}
                a pending correction (C14) with each value's old and new contents; the model cannot approve it

The tools are offered only when the catalog holds a dataset, so the agent's tools for workbooks are unchanged.
"""

from __future__ import annotations

from pathlib import Path

from .. import dataset_edits, dataset_rows
from ..history import History, HistoryError

NAMES = ("find_values", "propose_value_change")
MAX_FIND = 20

PROMPT = """Tools to correct a dataset's values (the files are never changed in place; a person approves every change):
- find_values {{"dataset": str?, "file": str?, "layer": int?, "part": int?, "line": int?, "filters": ["column:op:number"]?,
  "columns": [column]}}: the rows that match (op one of eq ne gt ge lt le), each with its file, its line in that file
  (1 = the file's first row of values) and the values of `columns`; at most {limit}. Use it to find the value a person
  asks to change, by its file (or layer) and line, or by a condition ("the build time of 83000 in layer 5").
  Datasets: {datasets}.
- propose_value_change {{"dataset": str?, "changes": [{{"file": str, "line": int, "column": column, "value": number or
  ""}}], "reason": str}}: only when the user asks to change, correct or fix values of the data itself. Find each value
  with find_values first. It changes nothing yet: it records a pending correction (C14) with the old and new values,
  which a person approves in History & corrections; once approved the dataset's next version holds the new values and
  answers use it. Tell the user the correction's id, each value's file, line, column, old and new value, and that it
  waits for their approval. You cannot approve it; never say the data was changed. The reason is the user's, in their
  words."""


class DatasetTools:
    """`datasets`: [(id, name, folder, card)] the agent may correct, the one in view first. `history`: the project's
    history, where corrections are recorded (None: none can be proposed)."""

    def __init__(self, datasets: list[tuple[str, str, Path, object]], history: History | None, author: str,
                 question: str = ""):
        self.datasets = datasets
        self.history = history
        self.author = author
        self.question = question
        self.records: list[str] = []
        self.finds = 0

    def prompt(self) -> str:
        names = ", ".join(f"{name} (table {card.sql_name})" for _, name, _, card in self.datasets)
        return PROMPT.format(datasets=names or "none", limit=MAX_FIND)

    def _pick(self, which):
        if not self.datasets:
            raise ValueError("no dataset here")
        if which in (None, ""):
            return self.datasets[0]
        w = str(which).strip().lower()
        hit = [d for d in self.datasets if w in (d[0], d[1].lower(), d[3].sql_name.lower(), d[3].card_id.lower())]
        if not hit:
            raise ValueError(f"no dataset {which!r}: use one of " + ", ".join(d[1] for d in self.datasets))
        return hit[0]

    @staticmethod
    def _column(card, name) -> tuple[str, int]:
        """A data column by its name (or its label) and its number in the files (1 = the first column)."""
        data = [c for c in card.columns if c.name not in ("part", "layer", "source_file")]
        n = str(name or "").strip()
        for i, c in enumerate(data, start=1):
            if n == c.name or (c.display_name and n.lower() == c.display_name.lower()):
                return c.name, i
        raise ValueError(f"no column {name!r}: use one of " + ", ".join(c.name for c in data[:60]))

    @staticmethod
    def _file(folder, name, part=None) -> str | None:
        """A file of the dataset by its full name ("X4/part01/L0005.csv"), the end of it ("part01/L0005.csv",
        "L0005.csv") with or without the extension, in any case; with `part`, only that part's files. None for no name."""
        n = str(name or "").strip().replace("\\", "/").strip("/")
        if not n:
            return None
        listed = dataset_rows.files(folder)["files"]
        names = [f["file"] for f in listed]
        if n in names:
            return n
        if part not in (None, ""):
            names = [f["file"] for f in listed if f["part"] == int(part)] or names
        low = n.lower()

        def stem(f: str) -> str:
            return f.rsplit(".", 1)[0] if "." in f.rsplit("/", 1)[-1] else f

        for key in (lambda f: f.lower() == low or f.lower().endswith("/" + low),
                    lambda f: stem(f.lower()) == stem(low) or stem(f.lower()).endswith("/" + stem(low))):
            hit = [f for f in names if key(f)]
            if len(hit) == 1:
                return hit[0]
            if len(hit) > 1:
                raise ValueError(f"{name!r} is more than one file: " + ", ".join(hit[:10]) + "; give the full name")
        raise ValueError(f"no file {name!r} in this dataset, such as " + ", ".join(names[:5]))

    def dispatch(self, tool: str, args: dict) -> dict:
        try:
            if tool == "find_values":
                return self.find_values(**{k: args.get(k) for k in ("dataset", "file", "layer", "part", "line",
                                                                       "filters", "columns")})
            if tool == "propose_value_change":
                return self.propose(args.get("dataset"), args.get("changes"), args.get("reason"))
            return {"error": f"unknown tool {tool!r}"}
        except (ValueError, HistoryError, dataset_rows.RowsError) as e:
            return {"error": str(e)[:400]}

    def find_values(self, dataset=None, file=None, layer=None, part=None, line=None, filters=None, columns=None) -> dict:
        wid, name, folder, card = self._pick(dataset)
        cols = [self._column(card, c)[0] for c in (columns or [])]
        q = dataset_rows.Query(file=self._file(folder, file, part), part=int(part) if part not in (None, "") else None,
                               layers=[int(layer)] if layer not in (None, "") else [],
                               filters=[dataset_rows.Filter.parse(f) for f in (filters or [])])
        if not (q.file or q.layers or q.filters or line):
            raise ValueError("say where to look: a file or a layer, a line, or filters")
        res = dataset_rows.find(folder, q, cols, int(line) if line not in (None, "") else None, MAX_FIND)
        self.finds += 1
        rows = [[r["file"], r["line"], r["part"], r["layer"], *r["values"]] for r in res["rows"]]
        return {"result_id": f"v{self.finds}", "sql": "", "tables": [], "dataset": False,
                "columns": ["file", "line", "part", "layer", *res["columns"]], "rows": rows, "row_count": res["total"],
                "truncated": res["total"] > len(rows)}

    def propose(self, dataset, changes, reason) -> dict:
        if self.history is None:
            raise ValueError("corrections are not recorded here, so none can be proposed")
        if not isinstance(changes, list) or not changes:
            raise ValueError('changes must be a list such as [{"file": "part01/L0005.csv", "line": 12, '
                             '"column": "c02_build_time", "value": 83000}]')
        if not str(reason or "").strip():
            raise ValueError("give the reason for the change (reason), in the user's words")
        wid, name, folder, card = self._pick(dataset)
        edits, where = {}, {}
        for ch in changes:
            col, idx = self._column(card, ch.get("column"))
            file = self._file(folder, ch.get("file"))
            if file is None:
                raise ValueError("every change needs its file, as find_values gives it")
            addr = dataset_edits.address(file, idx, int(ch.get("line") or 0))
            v = ch.get("value")
            edits[addr] = "" if v is None else (f"{v:g}" if isinstance(v, float) else str(v))
            where[addr] = (file, int(ch.get("line") or 0), col)
        from ..web.history_api import make_proposal  # noqa: PLC0415 - the web layer imports this module
        from ..web.provenance import read  # noqa: PLC0415

        rec = make_proposal(self.history, "correction", {"id": wid, "name": name, "sha256": read(folder)["sha256"]},
                            edits, {"reason": str(reason).strip()[:2000], "question": self.question[:500] or None},
                            self.author, "agent", folder)
        self.records.append(rec["ref"])
        old = rec["params"]["old"]
        rows = [[where[a][0], where[a][1], where[a][2], old.get(a, ""), new] for a, new in rec["changes"].items()]
        return {"result_id": rec["ref"], "sql": "", "tables": [], "dataset": False,
                "columns": ["file", "line", "column", "before", "after"], "rows": rows, "row_count": len(rows),
                "truncated": False, "status": "pending: applied only after a person approves it in the history"}
