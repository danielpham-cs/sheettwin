"""Column dictionary of a dataset (sheetir.dataset): the name, unit and definition of each numbered column, read from
a table in the project's documents, then confirmed by the user before it names the dataset's columns.

The NIST X4 description lists its 40 columns in Tables 1-3 under a "Name Unit Definition" header, one numbered row
per column, wrapped over several lines:

    11 Melt pool length mm Major axis of fitted ellipse, threshold 80
    3 Command laser position
    in X axis
    mm Extracted from XYPT command

    from_pages(pages)          the rules: numbered rows under a header naming a unit column, joined over their lines
    from_llm(llm, pages, n)    the language model, when the rules do not find every column
    check(entries, n)          columns missing, out of range or without a unit: what the user should look at
    apply(folder, entries)     dictionary.json, and the table's columns renamed (c11 -> c11_melt_pool_length)
    clear(folder)              back to c01 ... cNN
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import duckdb

from .catalog.store import DB_FILE, _replace
from .dataset import DICTIONARY, TABLE, data_columns, now, write_catalog

UNITS = {"N/A", "NA", "-", "–", "none", "µs", "μs", "us", "ms", "s", "min", "h", "mm", "mm2", "mm²", "mm3", "mm³",
         "µm", "μm", "um", "nm", "cm", "m", "W", "kW", "mW", "mm/s", "m/s", "°C", "℃", "K", "%", "DL", "Hz", "kHz",
         "MHz", "V", "mA", "J", "J/mm", "J/mm2", "J/mm3", "kg", "g", "Pa", "kPa", "MPa", "GPa", "deg", "°", "rad",
         "px"}  # no plain words (pixel, count): a name can hold them ("LWI pixel value")
_HEADER = re.compile(r"^(?:no\.?\s+|#\s+)?(?:name|feature|variable|column|field|quantity|parameter)s?\b.*\bunits?\b",
                     re.IGNORECASE)
_ROW = re.compile(r"^(\d{1,3})\s+(\S.*)$")
_STOP = re.compile(r"^(?:fig\.?|figure|table|equation)\s*\d", re.IGNORECASE)
MAX_CONTINUATION = 40  # a wrapped cell is short; a longer line is the text after the table
HYPHENS = "-‐‑"


def _lines(page: str) -> list[str]:
    return [line.strip() for line in page.replace("\r\n", "\n").replace("\r", "\n").split("\n")]


def _join(parts: list[str]) -> str:
    out = ""
    for p in parts:
        if out and out[-1] in HYPHENS and p[:1].islower():  # "orig‐" + "inal value"
            out = out[:-1] + p
        else:
            out = f"{out} {p}" if out else p
    return re.sub(r"[‐‑]", "-", out)


def _split(text: str) -> tuple[str, str | None, str]:
    """'Melt pool length mm Major axis …' -> ('Melt pool length', 'mm', 'Major axis …'): the first unit after the
    name's first word."""
    words = text.split()
    for k in range(1, len(words)):
        if words[k] in UNITS:
            return " ".join(words[:k]), words[k], " ".join(words[k + 1:])
    return text, None, ""


def from_pages(pages: list[str]) -> list[dict]:
    """[{"index", "label", "unit", "definition", "page"}] from every numbered table under a header that names a unit
    column; a column listed twice (a table repeating rows on its next page) keeps its first entry."""
    found: dict[int, dict] = {}
    for pno, page in enumerate(pages, start=1):
        lines = _lines(page)
        i = 0
        while i < len(lines):
            if not _HEADER.match(lines[i]):
                i += 1
                continue
            i += 1
            rows: list[tuple[int, list[str]]] = []
            while i < len(lines):
                line = lines[i]
                m = _ROW.match(line)
                if m and (not rows or int(m[1]) > rows[-1][0]):
                    rows.append((int(m[1]), [m[2]]))
                elif rows and line and not _STOP.match(line) and not line.isdigit() and len(line) <= MAX_CONTINUATION:
                    rows[-1][1].append(line)
                elif line or rows:
                    break
                i += 1
            for n, parts in rows:
                label, unit, definition = _split(_join(parts))
                found.setdefault(n, {"index": n, "label": label, "unit": unit, "definition": definition, "page": pno})
    return [found[n] for n in sorted(found)]


LLM_SYSTEM = """You read a document that describes a dataset whose files have no header row. Find where it lists the
dataset's columns by number and return every one: its number (1 for the first column), its short name, its unit as
written (null when none is given, "N/A" when the document says N/A) and its definition. Copy the document's words; do
not guess columns it does not describe. Return JSON {"columns": [{"index", "label", "unit", "definition", "page"}]}."""
LLM_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["columns"], "properties": {"columns": {
    "type": "array", "items": {"type": "object", "additionalProperties": False,
                               "required": ["index", "label", "unit", "definition", "page"],
                               "properties": {"index": {"type": "integer"}, "label": {"type": "string"},
                                              "unit": {"type": ["string", "null"]}, "definition": {"type": "string"},
                                              "page": {"type": ["integer", "null"]}}}}}}


def from_llm(llm, pages: list[str], ncol: int, budget: int = 24_000) -> list[dict]:
    """The language model's reading, on the pages with the most numbered lines (within `budget` characters)."""
    scored = sorted(range(len(pages)), key=lambda k: -sum(1 for line in _lines(pages[k]) if _ROW.match(line)))
    chosen, size = [], 0
    for k in scored:
        if size + len(pages[k]) > budget:
            break
        chosen.append(k)
        size += len(pages[k])
    text = "\n\n".join(f"[page {k + 1}]\n{pages[k]}" for k in sorted(chosen))
    got = llm.json(LLM_SYSTEM, f"The dataset has {ncol} columns.\n\n{text}", LLM_SCHEMA, "dictionary")["columns"]
    out: dict[int, dict] = {}
    for e in got:
        n = int(e.get("index") or 0)
        if 1 <= n <= ncol and e.get("label") and n not in out:
            out[n] = {"index": n, "label": str(e["label"]).strip(), "unit": e.get("unit"),
                      "definition": str(e.get("definition") or "").strip(), "page": e.get("page")}
    return [out[n] for n in sorted(out)]


def check(entries: list[dict], ncol: int) -> dict:
    have = {e["index"] for e in entries}
    return {"missing": [n for n in range(1, ncol + 1) if n not in have],
            "out_of_range": sorted(n for n in have if not 1 <= n <= ncol),
            "no_unit": [e["index"] for e in entries if not e.get("unit")]}


# ---- applying it ------------------------------------------------------------------------------------------------------

def _slug(text: str, limit: int = 32) -> str:
    return re.sub(r"[^0-9a-z]+", "_", (text or "").lower())[:limit].strip("_")


# words that say how a value was taken, not which variant it is ("3x3 mean filter applied" -> 3x3)
_FILLER = {"with", "of", "the", "and", "in", "on", "at", "for", "to", "by", "after", "value", "values", "applied",
           "filter", "filtered", "mean", "view"}
_ABBREV = {"threshold": "t"}
MAX_SUFFIX = 24


def _words(text: str) -> list[str]:
    """Lower-case words of a definition, with 3 × 3 × 3 kept as one word (3x3x3)."""
    t = (text or "").lower().replace("×", "x")
    t = re.sub(r"(?<=\d)\s*x\s*(?=\d)", "x", t)
    return re.findall(r"[0-9a-z]+", t)


def _suffixes(group: list[dict]) -> dict[int, str]:
    """What tells apart columns with the same name, from their definitions: the words not every one of them has
    ("threshold 80" -> t80, "LED A" -> leda, "3×3 mean filter" -> 3x3), one word for words that always come together
    (powder view after spreading -> powder). {index: suffix}; empty when the definitions do not differ."""
    words = {e["index"]: _words(e.get("definition") or "") for e in group}
    members = {}
    for i, ws in words.items():
        for w in set(ws):
            members.setdefault(w, set()).add(i)
    everyone = set(words)
    rep: dict[frozenset, str] = {}  # one word for words that always come together, the same for every column
    for i in sorted(words):
        for w in words[i]:
            rep.setdefault(frozenset(members[w]), w)
    out = {}
    for i, ws in words.items():
        parts = []
        for k, w in enumerate(ws):
            if members[w] == everyone or w in _FILLER or rep[frozenset(members[w])] != w or w in parts:
                continue
            prev = ws[k - 1] if k else ""
            if (len(w) == 1 or w.isdigit()) and prev and members[prev] == everyone and prev not in _FILLER:
                w = _ABBREV.get(prev, prev) + w  # "threshold 80" -> t80, "led a" -> leda: the number alone says little
            if w not in parts:
                parts.append(w)
        out[i] = "_".join(parts)[:MAX_SUFFIX].strip("_")
    return out if len(set(out.values())) > 1 else {}


def column_names(entries: list[dict], ncol: int) -> list[str]:
    """c11_melt_pool_length for a named column, c11 otherwise; the number keeps names unique and traceable. Columns
    with the same name get what tells them apart from their definitions: c11_melt_pool_length_t80,
    c14_melt_pool_length_t100, so a query (or a person) cannot take one for another."""
    width = max(2, len(str(ncol)))
    by = {e["index"]: e for e in entries}
    groups: dict[str, list[dict]] = {}
    for i, e in by.items():
        if _slug(e["label"]):
            groups.setdefault(_slug(e["label"]), []).append(e)
    suffix = {}
    for group in groups.values():
        if len(group) > 1:
            suffix.update(_suffixes(group))
    out = []
    for i in range(1, ncol + 1):
        slug = _slug(by[i]["label"]) if i in by else ""
        if slug and suffix.get(i):
            slug = f"{slug}_{suffix[i]}"
        out.append(f"c{i:0{width}d}_{slug}" if slug else f"c{i:0{width}d}")
    return out


def _rename(folder: Path, new: list[str]) -> None:
    """Copy the table with its data columns renamed, by position, into a new database file put in place of the old."""
    db = folder / DB_FILE
    tmp = folder / (DB_FILE + ".tmp")
    tmp.unlink(missing_ok=True)
    con = duckdb.connect(str(tmp))
    try:
        path = db.as_posix().replace("'", "''")
        con.execute(f"ATTACH '{path}' AS old (READ_ONLY)")
        old = [r[0] for r in con.execute(f"DESCRIBE old.{TABLE}").fetchall()
               if r[0] not in ("part", "layer", "source_file")]
        if len(old) != len(new):
            raise ValueError(f"the table has {len(old)} data columns, the names are for {len(new)}")
        cols = ", ".join(f'"{o}" AS "{n}"' for o, n in zip(old, new))
        con.execute(f"CREATE TABLE {TABLE} AS SELECT part, layer, source_file, {cols} FROM old.{TABLE}")
        con.execute("DETACH old")
    finally:
        con.close()
    _replace(tmp, db)


def apply(folder: Path, entries: list[dict], source: str | None = None) -> dict:
    """Name the dataset's columns from `entries` ([{"index", "label", "unit", "definition", "page"?}]) and keep them
    in dictionary.json, which the catalog card reads (units and definitions for the agent)."""
    con = duckdb.connect(str(folder / DB_FILE), read_only=True)
    try:
        ncol = len(data_columns(con))
    finally:
        con.close()
    entries = [e for e in entries if 1 <= int(e["index"]) <= ncol and str(e.get("label") or "").strip()]
    names = column_names(entries, ncol)
    _rename(folder, names)
    doc = {"source": source, "confirmed": now(), "columns": [
        {"column": names[int(e["index"]) - 1], "index": int(e["index"]), "label": str(e["label"]).strip(),
         "unit": (str(e["unit"]).strip() or None) if e.get("unit") else None,
         "definition": str(e.get("definition") or "").strip(),
         "source": f"{source} p.{e['page']}" if source and e.get("page") else source}
        for e in sorted(entries, key=lambda e: int(e["index"]))]}
    (folder / DICTIONARY).write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return write_catalog(folder, json.loads((folder / "source.json").read_text(encoding="utf-8"))["name"])


def clear(folder: Path) -> dict:
    (folder / DICTIONARY).unlink(missing_ok=True)
    con = duckdb.connect(str(folder / DB_FILE), read_only=True)
    try:
        ncol = len(data_columns(con))
    finally:
        con.close()
    _rename(folder, column_names([], ncol))
    return write_catalog(folder, json.loads((folder / "source.json").read_text(encoding="utf-8"))["name"])


def current(folder: Path) -> dict:
    p = folder / DICTIONARY
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"source": None, "columns": []}
