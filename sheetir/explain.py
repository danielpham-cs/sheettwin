"""Plain-language explanations of SheetIR's issues, in English and Traditional Chinese.

Each issue gets its title, a sentence or two on what is wrong (with the cell's own formula in A1 notation, the formula
the rest of its column has there, the values involved), what to do about it, and what it affects (the results that
depend on the cell). Everything is read from the database by fixed rules, with no language model, so the Issues page,
the fix dialog and the chat show the same words, and the detector's technical detail (R1C1 patterns) stays out of
sight. `digest` sums the issues of a workbook up for a chat answer: the likely mistakes first, explained, then what else
is worth a look.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict

from .refs import num_to_col, parse_ref
from .report import KINDS
from .store import table_bodies

# Kinds that usually mean a wrong result, most telling first; the rest are risks or habits worth a look.
LIKELY = ("row_mismatch", "col_mismatch", "inconsistent_formula", "range_omits_adjacent", "hardcoded_in_formula_column",
          "broken_ref", "unknown_sheet", "cycle", "missing_formula", "approximate_lookup", "unresolved_name",
          "unresolved_ref", "parse_error")
SEV_ORDER = {"high": 0, "medium": 1, "low": 2}

T = {
    "en": {
        "col_named": "the “{h}” column", "col_letter": "column {L}",
        "row": " ({k})", "label": " (“{x}”)", "name": " ({x})", "val": " ({v})",
        "inconsistent": "{cell}{row} is {formula}, but the rest of {col} would have {expected} here ({n} of {total} "
                        "formulas follow it). Probably a typo or a forgotten update.",
        "inconsistent_weak": "{Col} mixes several formulas. {cell}{row} is {formula}, unlike the most common one "
                             "({expected} here, {n} of {total} formulas). Check that this cell is meant to differ.",
        "inconsistent_bare": "{cell}{row} is {formula}, unlike the rest of {col}. Check that this cell is meant to "
                             "differ.",
        "hardcoded": "{cell}{row} holds the typed-in value {value}, while the rest of {col} is calculated ({expected} "
                     "here). The formula was probably typed over.",
        "hardcoded_weak": "{cell}{row} holds the typed-in value {value}, while most of {col} is calculated. Check that "
                          "this value is meant to be typed in.",
        "missing": "{cell}{row} is empty, while the rest of {col} is calculated ({expected} here).",
        "missing_weak": "{cell}{row} is empty, while most of {col} is calculated.",
        "row_mismatch": "{cell}{row} reads {src}{src_val} from row {src_row}, while the other formulas in column {L} "
                        "read column {RL} on their own row. On row {row_n} that is {own}{own_val}, probably the "
                        "intended cell.",
        "col_mismatch": "{cell}{row} reads {src}{src_val} from column {src_col}, while the other formulas of row "
                        "{row_n} written like it read row {R} in their own column. In column {L} that is "
                        "{own}{own_val}, probably the intended cell.",
        "range_omits_adjacent": "{cell}{row} computes {fn} over {range} and leaves out {omitted}{omitted_val} right "
                                "next to it, the same kind of value as the cells it covers. Values added at the edge "
                                "of a range are easy to miss.",
        "cells_n": " ({n} cells)", "and": " and ",
        "constant_many": "The number {v} is typed into {n} formulas (for example {cell}: {formula}). If it changes, "
                         "every copy has to be edited.",
        "constant_one": "The number {v} is typed into the formula of {cell}: {formula}. If it changes, it is easy to "
                        "miss.",
        "approximate_lookup": "{cell} ({formula}) looks up text without an exact match: unless the list is sorted, it "
                              "can pick the wrong row.",
        "dynamic_ref": "{cell} ({formula}) builds the address it reads from text (INDIRECT or OFFSET), so it is not "
                       "visible which cells it depends on.",
        "volatile": "{cell} ({formula}) uses a function such as TODAY or RAND, so its result changes every time the "
                    "file is opened or recalculated.",
        "orphan": "{cell}{label} holds {value}, but no formula uses it, although the values around it are used. A "
                  "formula may have been typed over, or a reference forgotten.",
        "broken_ref": "{cell} ({formula}) contains #REF!: a cell it pointed to was deleted, so it gives an error.",
        "external_link": "{cell} ({formula}) reads another workbook, which is not available here, so its value cannot "
                         "be checked.",
        "unknown_sheet": "{cell} ({formula}) refers to a sheet that does not exist in this file.",
        "cycle": "{cell} ({formula}) is part of a circular reference: it ends up depending on its own result.",
        "parse_error": "The formula in {cell} ({formula}) could not be read.",
        "unresolved_name": "{cell} ({formula}) uses a name this workbook does not define.",
        "unresolved_ref": "{cell} ({formula}) uses a table reference that matches no table or column.",
        "array_formula": "{cell} holds an array formula ({formula}): handled, but worth a second look.",
        "data_table": "{cell} belongs to a What-If data table, whose results Excel computes itself; they cannot be "
                      "traced here.",
        "generic": "{help} ({cell})",
        "fix": {
            "follow": "Use the column's formula: {expected}.",
            "row_mismatch": "Point it at {own} instead of {src}.",
            "col_mismatch": "Point it at {own} instead of {src}.",
            "range_omits_adjacent": "Widen the range to {wider}.",
            "hardcoded_constant": "Put {v} in one input cell and point the formulas at it.",
            "approximate_lookup": "Add an exact-match argument (FALSE, or 0 for MATCH).",
            "dynamic_ref": "If the address never changes, use a direct reference instead.",
            "orphan": "If a formula should use it, point that formula at it; if it is a leftover, clear it.",
            "broken_ref": "Point the formula at the right cell again.",
            "external_link": "Copy the data into this workbook and refer to the copy.",
            "unknown_sheet": "Correct the sheet name in the formula.",
            "cycle": "Break the loop, so the cell no longer depends on itself.",
            "unresolved_name": "Define the name (Formulas → Name Manager) or use a cell reference.",
        },
        "impact": "It feeds {n} other cells, including {list}.", "impact_all": "It feeds {list}.",
        "impact_count": "It feeds {n} other cells.", "sep": ", ",
        "named": "{cell} ({name})",
        "of": "{field} of {key}", "total_of": "total {field}", "param_of": "parameter {name}",
    },
    "zh": {
        "col_named": "「{h}」欄", "col_letter": " {L} 欄",
        "row": "（{k}）", "label": "（「{x}」）", "name": "（{x}）", "val": "（{v}）",
        "inconsistent": "{cell}{row} 的公式是 {formula}，但{col}其他格在這裡會是 {expected}（{total} 個公式中有 {n} "
                        "個是這樣）。可能是打錯或忘了更新。",
        "inconsistent_weak": "{Col}混用了幾種公式。{cell}{row} 是 {formula}，和最常見的寫法不同（在這裡會是 {expected}，"
                             "{total} 個公式中有 {n} 個）。請確認這格是否本來就該不同。",
        "inconsistent_bare": "{cell}{row} 是 {formula}，和{col}其他格不同。請確認這格是否本來就該不同。",
        "hardcoded": "{cell}{row} 是手打的數值 {value}，但{col}其他格都是計算出來的（這裡會是 {expected}）。公式可能被"
                     "覆蓋了。",
        "hardcoded_weak": "{cell}{row} 是手打的數值 {value}，但{col}大部分是計算出來的。請確認這個值是否本來就該手打。",
        "missing": "{cell}{row} 是空的，但{col}其他格都是計算出來的（這裡會是 {expected}）。",
        "missing_weak": "{cell}{row} 是空的，但{col}大部分是計算出來的。",
        "row_mismatch": "{cell}{row} 讀的是第 {src_row} 列的 {src}{src_val}，但 {L} 欄其他公式讀的都是同一列的 {RL} 欄。"
                        "在第 {row_n} 列應該是 {own}{own_val}。",
        "col_mismatch": "{cell}{row} 讀的是 {src_col} 欄的 {src}{src_val}，但第 {row_n} 列寫法相同的其他公式，讀的都是自己那一欄"
                        "的第 {R} 列。在 {L} 欄應該是 {own}{own_val}。",
        "range_omits_adjacent": "{cell}{row} 對 {range} 做 {fn}，卻漏掉緊鄰的 {omitted}{omitted_val}，那是和範圍內同類的值。"
                                "在範圍邊上新增的值很容易漏算。",
        "cells_n": "（{n} 格）", "and": "和",
        "constant_many": "數字 {v} 直接寫在 {n} 個公式裡（例如 {cell}：{formula}）。數字改變時，每一處都要改。",
        "constant_one": "數字 {v} 直接寫在 {cell} 的公式 {formula} 裡。數字改變時容易漏改。",
        "approximate_lookup": "{cell}（{formula}）查找文字時沒有用精確比對：除非清單已排序，否則可能取到錯的列。",
        "dynamic_ref": "{cell}（{formula}）用文字組出要讀的位址（INDIRECT 或 OFFSET），所以看不出它依賴哪些儲存格。",
        "volatile": "{cell}（{formula}）用了 TODAY、RAND 這類函數，每次開檔或重算結果都會改變。",
        "orphan": "{cell}{label} 的值是 {value}，但沒有任何公式使用它，而周圍的值都有被使用。可能是公式被覆蓋，或漏了"
                  "引用。",
        "broken_ref": "{cell}（{formula}）含有 #REF!：原本參照的儲存格被刪除了，所以會出現錯誤。",
        "external_link": "{cell}（{formula}）讀取另一個活頁簿，這裡看不到它，所以無法核對它的值。",
        "unknown_sheet": "{cell}（{formula}）參照了這個檔案裡不存在的工作表。",
        "cycle": "{cell}（{formula}）在循環參照中：最後會依賴自己的結果。",
        "parse_error": "無法讀取 {cell} 的公式（{formula}）。",
        "unresolved_name": "{cell}（{formula}）用了這個活頁簿沒有定義的名稱。",
        "unresolved_ref": "{cell}（{formula}）的表格參照找不到對應的表格或欄位。",
        "array_formula": "{cell} 是陣列公式（{formula}）：已處理，但值得再檢查一次。",
        "data_table": "{cell} 屬於模擬分析資料表，結果由 Excel 自行計算，這裡無法追溯。",
        "generic": "{help}（{cell}）",
        "fix": {
            "follow": "改成同欄的公式：{expected}。",
            "row_mismatch": "把 {src} 改成 {own}。",
            "col_mismatch": "把 {src} 改成 {own}。",
            "range_omits_adjacent": "把範圍擴大到 {wider}。",
            "hardcoded_constant": "把 {v} 放到一個輸入儲存格，再讓公式引用它。",
            "approximate_lookup": "加上精確比對參數（FALSE，MATCH 則用 0）。",
            "dynamic_ref": "如果位址不會變，改用直接參照。",
            "orphan": "如果有公式應該用到它，就讓那個公式引用它；如果是殘留，就清除它。",
            "broken_ref": "重新讓公式指向正確的儲存格。",
            "external_link": "把資料複製到這個活頁簿，再引用複本。",
            "unknown_sheet": "修正公式中的工作表名稱。",
            "cycle": "打破循環，讓這格不再依賴自己。",
            "unresolved_name": "定義這個名稱（公式 → 名稱管理員），或改用儲存格參照。",
        },
        "impact": "會影響其他 {n} 個儲存格，包括 {list}。", "impact_all": "會影響 {list}。",
        "impact_count": "會影響其他 {n} 個儲存格。", "sep": "、",
        "named": "{cell}（{name}）",
        "of": "{key} 的 {field}", "total_of": "{field} 合計", "param_of": "參數 {name}",
    },
}

_SEM_ROW = re.compile(r'^(\w+)\["(.*)"\]\.(\w+)$')
_SEM_TOTAL = re.compile(r"^(\w+)\.total\.(\w+)$")
_ROW_DETAIL = re.compile(r"reads (?P<src>\S+) from row (?P<row>\d+); .*\((?P<own>\S+) here\)")
_COL_DETAIL = re.compile(r"reads (?P<src>\S+) from column (?P<col>[A-Z]+); .*\((?P<own>\S+) here\)")
_CONST_DETAIL = re.compile(r"literal (?P<v>\S+) in .*\(applies to (?P<n>\d+) cells?\)")
# A range that leaves out values next to it (sheetir.build.omission_detail): the function, its range, the runs of
# cells left out (" and " between runs) and the range widened over them; A1 on the formula's own sheet.
OMIT_DETAIL = re.compile(r"(?P<fn>[A-Z][A-Z0-9.]*)\((?P<range>[A-Z]+\d+:[A-Z]+\d+)\) leaves out (?P<cells>.+?), next "
                         r"to its range and like the cells it adds; (?P<wider>[A-Z]+\d+:[A-Z]+\d+) would include")


def value_text(raw) -> str:
    """A stored (JSON) value as it reads in a sentence: 1,234.5, “text”, TRUE."""
    v = json.loads(raw) if isinstance(raw, str) else raw
    if v is None:
        return "—"
    if isinstance(v, bool):
        return str(v).upper()
    if isinstance(v, float):
        v = int(v) if v.is_integer() else round(v, 6)
    if isinstance(v, (int, float)):
        return f"{v:,}"
    return f"“{v}”"


def _readable(name: str) -> str | None:
    """A field or parameter name as words, or None when it is no help to a reader (a generated or overlong one)."""
    words = name.replace("_", " ").strip()
    return None if not words or len(words) > 30 or re.fullmatch(r"col \d+", words) else words


def short_name(semantic: str | None, lang: str) -> str | None:
    """quote["Cover plate"].unit_cost -> 'unit cost of Cover plate'; outputs.lowest_margin -> 'lowest margin'.
    None when the name would say nothing (rows known only by position, generated field names)."""
    if not semantic:
        return None
    t = T[lang]
    if m := _SEM_ROW.match(semantic):
        field = _readable(m[3])
        return t["of"].format(key=m[2], field=field) if field and not re.fullmatch(r"\d+", m[2]) else None
    if m := _SEM_TOTAL.match(semantic):
        field = _readable(m[2])
        return t["total_of"].format(field=field) if field else None
    head, _, name = semantic.partition(".")
    if head == "params":
        return t["param_of"].format(name=_readable(name)) if _readable(name) else None
    return _readable(name) if head in ("outputs", "calc") and name else None


class Explainer:
    """Explanations for the issues of one database; facts it needs are read once and kept. With `markdown`, formulas
    are written as code (`=H13*1.15`), so a chat rendering Markdown does not read their `*` as emphasis."""

    def __init__(self, con: sqlite3.Connection, markdown: bool = False):
        self.con = con
        self.code = (lambda s: f"`{s}`" if s else s) if markdown else (lambda s: s)
        self._cells: dict[str, dict | None] = {}
        self._columns: dict[tuple, dict] = {}
        self._users: dict[str, list[str]] | None = None
        self._range_users: dict[str, list[str]] = {}
        self._ranges_of: dict[str, list[str]] = {}
        self._captions = None
        self._bodies: dict | None = None  # store.table_bodies, read once

    # ---- facts ---------------------------------------------------------------------------------------------------

    def cell(self, cell_id: str) -> dict | None:
        if cell_id not in self._cells:
            row = self.con.execute(
                "SELECT cell_id, sheet, row, col, a1, vtype, role, value, cached, formula, r1c1, table_id, semantic "
                "FROM cells WHERE cell_id = ?", (cell_id,)).fetchone()
            keys = ("cell_id", "sheet", "row", "col", "a1", "vtype", "role", "value", "cached", "formula", "r1c1",
                    "table_id", "semantic")
            self._cells[cell_id] = dict(zip(keys, row)) if row else None
        return self._cells[cell_id]

    def column(self, c: dict) -> dict | None:
        """The table column of `c`: its header, its pattern, and how many of its body formulas follow it."""
        if c["table_id"] is None:
            return None
        key = (c["table_id"], c["col"])
        if key not in self._columns:
            f = self.con.execute("SELECT header, r1c1 FROM fields WHERE table_id = ? AND col = ?", key).fetchone()
            if self._bodies is None:
                self._bodies = table_bodies(self.con)
            t = self._bodies.get(c["table_id"])
            out = {"header": f[0] if f else None, "key": f[1] if f else None, "n": 0, "total": 0}
            if f and f[1] and t:
                gaps = t[3]
                keys = [k for r, k in self.con.execute(
                    "SELECT row, r1c1 FROM cells WHERE table_id = ? AND col = ? AND formula IS NOT NULL "
                    "AND row BETWEEN ? AND ?", (c["table_id"], c["col"], t[0], t[1])) if r not in gaps]
                out["n"], out["total"] = keys.count(f[1]), len(keys)
            self._columns[key] = out
        return self._columns[key]

    def expected(self, c: dict, col: dict | None) -> str | None:
        """The column's formula, written for this cell, from the nearest cell that follows the pattern."""
        from openpyxl.formula.translate import Translator

        if not col or not col["key"]:
            return None
        donor = self.con.execute(
            "SELECT a1, formula FROM cells WHERE table_id = ? AND col = ? AND r1c1 = ? AND formula IS NOT NULL "
            "AND cell_id != ? ORDER BY ABS(row - ?) LIMIT 1",
            (c["table_id"], c["col"], col["key"], c["cell_id"], c["row"])).fetchone()
        if not donor:
            return None
        try:
            return Translator(donor[1], origin=donor[0]).translate_formula(c["a1"])
        except Exception:  # noqa: BLE001 - a formula openpyxl cannot move: say nothing rather than something wrong
            return None

    def label(self, c: dict) -> str | None:
        """The text that labels a value: the nearest text to its left on its row."""
        row = self.con.execute("SELECT value FROM cells WHERE sheet = ? AND row = ? AND col < ? AND vtype = 'text' "
                               "ORDER BY col DESC LIMIT 1", (c["sheet"], c["row"], c["col"])).fetchone()
        text = json.loads(row[0]) if row and row[0] else None
        return str(text).strip()[:60] if text else None

    def downstream(self, cell_id: str, cap: int = 20000) -> list[str]:
        """Every cell whose result depends on `cell_id`, directly or through other formulas."""
        if self._users is None:
            self._users = defaultdict(list)
            for kind, src, dst in self.con.execute("SELECT src_kind, src_id, dst_cell FROM edges"):
                if kind == "cell":
                    self._users[src].append(dst)
                else:
                    self._range_users.setdefault(src, []).append(dst)
            if self._range_users:
                self._ranges_of = defaultdict(list)
                for rid, cid in self.con.execute("SELECT range_id, cell_id FROM range_cells"):
                    if rid in self._range_users:
                        self._ranges_of[cid].append(rid)
        seen, todo = {cell_id}, [cell_id]
        while todo and len(seen) < cap:
            cur = todo.pop()
            nxt = list(self._users.get(cur, ()))
            for rid in self._ranges_of.get(cur, ()):
                nxt += self._range_users[rid]
            for d in nxt:
                if d not in seen:
                    seen.add(d)
                    todo.append(d)
        seen.discard(cell_id)
        return sorted(seen)

    # ---- sentences -----------------------------------------------------------------------------------------------

    def _col_name(self, c: dict, col: dict | None, lang: str) -> str:
        h = (col or {}).get("header")
        letter = num_to_col(c["col"])
        if h and not re.fullmatch(r"col_\d+", h) and len(h) <= 30:
            return T[lang]["col_named"].format(h=h)
        return T[lang]["col_letter"].format(L=letter)

    def _row_name(self, c: dict, lang: str) -> str:
        m = _SEM_ROW.match(c.get("semantic") or "")
        return T[lang]["row"].format(k=m[2]) if m and not re.fullmatch(r"\d+", m[2]) else ""

    def caption(self, cell_id: str) -> str | None:
        """The cell named the way its sheet names it (Cover plate · Price), as the Issues grid and the fix preview
        name it (sheetir.issue_view.GridBuilder.caption)."""
        if self._captions is None:
            from .issue_view import GridBuilder  # it builds on this module
            self._captions = GridBuilder(self.con)
        return self._captions.caption(cell_id)

    def _named(self, cell_id: str, lang: str) -> str:
        c = self.cell(cell_id)
        name = self.caption(cell_id) or (short_name(c["semantic"], lang) if c else None)
        return T[lang]["named"].format(cell=cell_id, name=name) if name else cell_id

    def impact(self, cell_id: str, lang: str) -> str | None:
        """What depends on the cell: every cell when there are one or two, else how many, with the final results
        (cells nothing else uses) among them."""
        users = self.downstream(cell_id)
        t = T[lang]
        if not users:
            return None
        if len(users) <= 2:
            return t["impact_all"].format(list=t["sep"].join(self._named(u, lang) for u in users))
        results = [u for u in users if (self.cell(u) or {}).get("role") == "output"][:2]
        if not results:
            return t["impact_count"].format(n=f"{len(users):,}")
        return t["impact"].format(n=f"{len(users):,}", list=t["sep"].join(self._named(u, lang) for u in results))

    def explain(self, issue: dict, lang: str, impact: bool = True) -> dict:
        """{"title", "text", "fix", "impact"} for one issue ({cell, kind, detail, ...}) in `lang` (en or zh)."""
        lang = lang if lang in T else "en"
        t, kind, cell_id = T[lang], issue["kind"], issue["cell"]
        title, help_ = KINDS.get(kind, {}).get(lang, (kind.replace("_", " "), ""))
        c = self.cell(cell_id) if cell_id else None
        if c is None:
            return {"title": title, "text": help_, "fix": None, "impact": None}
        formula = self.code(c["formula"]) if c["formula"] else value_text(c["value"])
        facts = {"cell": cell_id, "formula": formula, "row": self._row_name(c, lang), "value": value_text(c["value"])}
        text, fix = None, None
        if kind in ("inconsistent_formula", "hardcoded_in_formula_column", "missing_formula"):
            col = self.column(c)
            expected = self.code(self.expected(c, col))
            name = self._col_name(c, col, lang)
            share = col["n"] / col["total"] if col and col["total"] else 0
            strong = share >= 2 / 3
            facts.update(col=name, Col=name.strip()[:1].upper() + name.strip()[1:], expected=expected,
                         n=(col or {}).get("n", 0), total=(col or {}).get("total", 0))
            stem = {"inconsistent_formula": "inconsistent", "hardcoded_in_formula_column": "hardcoded",
                    "missing_formula": "missing"}[kind]
            if not expected:
                text = t[f"{stem}_weak" if stem != "inconsistent" else "inconsistent_bare"].format(**facts)
            elif strong:
                text = t[stem].format(**facts)
                fix = t["fix"]["follow"].format(expected=expected)
            else:
                text = t[f"{stem}_weak"].format(**facts)
        elif kind == "row_mismatch" and (m := _ROW_DETAIL.match(issue.get("detail") or "")):
            src, own = self.cell(m["src"]), self.cell(m["own"])
            facts.update(src=m["src"], src_row=m["row"], own=m["own"], row_n=c["row"], L=num_to_col(c["col"]),
                         RL=num_to_col(own["col"]) if own else "?",
                         src_val=t["val"].format(v=value_text(src["cached"] if src["formula"] else src["value"]))
                         if src else "",
                         own_val=t["val"].format(v=value_text(own["cached"] if own["formula"] else own["value"]))
                         if own else "")
            text = t["row_mismatch"].format(**facts)
            fix = t["fix"]["row_mismatch"].format(**facts)
        elif kind == "col_mismatch" and (m := _COL_DETAIL.match(issue.get("detail") or "")):
            src, own = self.cell(m["src"]), self.cell(m["own"])
            facts.update(src=m["src"], src_col=m["col"], own=m["own"], row_n=c["row"], L=num_to_col(c["col"]),
                         R=own["row"] if own else "?",
                         src_val=t["val"].format(v=value_text(src["cached"] if src["formula"] else src["value"]))
                         if src else "",
                         own_val=t["val"].format(v=value_text(own["cached"] if own["formula"] else own["value"]))
                         if own else "")
            text = t["col_mismatch"].format(**facts)
            fix = t["fix"]["col_mismatch"].format(**facts)
        elif kind == "range_omits_adjacent" and (m := OMIT_DETAIL.match(issue.get("detail") or "")):
            sheet, runs = cell_id.rsplit("!", 1)[0], m["cells"].split(" and ")
            facts.update(fn=m["fn"], range=m["range"], wider=m["wider"],
                         omitted=t["and"].join(f"{sheet}!{x}" for x in runs), omitted_val="")
            if len(runs) == 1 and ":" not in runs[0]:
                o = self.cell(f"{sheet}!{runs[0]}")
                shown = value_text(o["cached"] if o["formula"] else o["value"]) if o else "—"
                facts["omitted_val"] = t["val"].format(v=shown) if shown != "—" else ""
            else:
                n = sum((p.r2 - p.r1 + 1) * (p.c2 - p.c1 + 1) for p in map(parse_ref, runs))
                facts["omitted_val"] = t["cells_n"].format(n=n)
            text = t["range_omits_adjacent"].format(**facts)
            fix = t["fix"]["range_omits_adjacent"].format(**facts)
        elif kind == "hardcoded_constant" and (m := _CONST_DETAIL.match(issue.get("detail") or "")):
            n = int(m["n"])
            text = t["constant_many" if n > 1 else "constant_one"].format(v=m["v"], n=n, cell=cell_id, formula=formula)
            fix = t["fix"]["hardcoded_constant"].format(v=m["v"])
        elif kind == "orphan":
            # in a table, the cell's row and field name it; elsewhere, the text to its left
            if c["table_id"] is not None:
                name = short_name(c["semantic"], lang)
                label = t["name"].format(x=name) if name else ""
            else:
                text_left = self.label(c)
                label = t["label"].format(x=text_left) if text_left else ""
            text = t["orphan"].format(cell=cell_id, value=facts["value"], label=label)
            fix = t["fix"]["orphan"]
        elif kind in t:
            text = t[kind].format(**facts)
            fix = t["fix"].get(kind)
        if text is None:
            text = t["generic"].format(help=help_, cell=cell_id)
        affects = self.impact(cell_id, lang) if impact and kind not in ("orphan", "hardcoded_constant") else None
        if lang == "zh":  # full-width brackets need no space after them
            text = text.replace("） ", "）")
        return {"title": title, "text": text, "fix": fix, "impact": affects}

    def annotate(self, issues: list[dict], impact_limit: int = 100) -> list[dict]:
        """Adds "explain": {"en": {...}, "zh": {...}} to each issue; what each affects for the `impact_limit` most
        severe ones (each needs a walk of the dependency graph)."""
        order = sorted(range(len(issues)), key=lambda i: SEV_ORDER.get(issues[i].get("severity"), 3))
        with_impact = set(order[:impact_limit])
        for i, issue in enumerate(issues):
            issue["explain"] = {lang: self.explain(issue, lang, i in with_impact) for lang in ("en", "zh")}
        return issues


def _ranked(con: sqlite3.Connection) -> list[dict]:
    rows = [dict(zip(("cell", "kind", "severity", "detail"), r)) for r in con.execute(
        "SELECT cell_id, kind, severity, detail FROM issues WHERE cell_id IS NOT NULL")]
    pos = {k: i for i, k in enumerate(LIKELY)}
    return sorted(rows, key=lambda i: (SEV_ORDER.get(i["severity"], 3), pos.get(i["kind"], len(LIKELY)), i["cell"]))


def digest(con: sqlite3.Connection, lang: str = "en", top: int = 3) -> dict:
    """The issues summed up for a chat answer: how many, the `top` likely mistakes explained (most telling first),
    the next few named, and what else is worth a look, by kind. Texts in `lang` (en or zh)."""
    lang = lang if lang in T else "en"
    rows = _ranked(con)
    ex = Explainer(con, markdown=True)  # a chat answer is Markdown

    def is_likely(i: dict) -> bool:
        """A high-severity kind that usually means a wrong result, or an empty cell where its column clearly
        calculates. The same kinds in a column that mixes formulas are only worth a look."""
        if i["kind"] not in LIKELY:
            return False
        if i["severity"] == "high":
            return True
        c = ex.cell(i["cell"]) if i["kind"] == "missing_formula" else None
        col = ex.column(c) if c else None
        return bool(col and col["total"] and col["n"] / col["total"] >= 2 / 3)

    likely = [i for i in rows if is_likely(i)]
    explained = []
    for i in likely[:top]:
        e = ex.explain(i, lang)
        explained.append({"cell": i["cell"], "problem": e["title"], "explanation": e["text"],
                          "fix": e["fix"] or "", "affects": e["impact"] or ""})
    rest = [i for i in rows if i not in likely]
    kinds = Counter(i["kind"] for i in rest)
    worth = [{"problem": KINDS.get(k, {}).get(lang, (k.replace("_", " "),))[0], "count": n,
              "what_it_means": KINDS.get(k, {}).get(lang, ("", ""))[1],
              "cells": [i["cell"] for i in rest if i["kind"] == k][:5]} for k, n in kinds.most_common()]
    return {"issues_total": len(rows), "likely_mistakes_total": len(likely), "likely_mistakes": explained,
            "more_likely_mistakes": [{"cell": i["cell"], "problem": KINDS.get(i["kind"], {}).get(lang, (i["kind"],))[0]}
                                     for i in likely[top:top + 10]],
            "worth_a_look": worth}
