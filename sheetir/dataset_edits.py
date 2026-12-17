"""Corrections of a dataset (sheetir.dataset): change values in its files, as a workbook's cells are corrected
(web/history_api.py: proposed, approved by a person, then stored as the file's next version).

A value is addressed like a cell: the file, the column as a letter and the row as a number,

    part01/L0005.csv!B12      file part01/L0005.csv, column 2 (B: c02, Build time), data row 12

where data row 12 is the 12th row of values (the 12th line, or the 13th when the files have a header row), the line
the data browser shows (sheetir.dataset_rows). The files are never changed in place: approving writes a copy of every
file with the edits into a new dataset, stored under the same name, so it becomes the next version and the query
agent answers from it (a project uses the newest version of each name). The column names from the documents
(dictionary.json) are applied to it again.

    parse(address) -> (file, column, row)       address(file, column, row) -> str
    check(folder, edits) -> {address: (old, new)}
    new_version(data, folder, edits) -> {"id", "name", "duplicate", "stats"}
    diff(old_folder, new_folder) -> {"cells": [...], "files": [...], "truncated"}
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path

from . import dataset

_ADDRESS = re.compile(r"^(?P<file>.+)!(?P<col>[A-Z]{1,3})(?P<row>[1-9]\d*)$")
MAX_DIFF = 500


class EditError(ValueError):
    pass


def col_letter(n: int) -> str:
    out = ""
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def col_index(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n


def address(file: str, column: int, row: int) -> str:
    return f"{file}!{col_letter(column)}{row}"


def parse(addr: str) -> tuple[str, int, int]:
    m = _ADDRESS.match((addr or "").strip())
    if not m:
        raise EditError(f"bad address {addr!r}: expected file!<column letter><row>, such as part01/L0005.csv!B12")
    return m["file"], col_index(m["col"]), int(m["row"])


def _value(text) -> str:
    """The value as it will be written: a number as typed, or no value (empty, or a word the files use for none,
    such as NaN, kept as written so that bringing back an older version gives back the very same files)."""
    t = "" if text is None else str(text).strip()
    if t in dataset.NULLS:
        return t
    try:
        float(t)
    except ValueError as e:
        raise EditError(f"{t!r} is not a number: a dataset holds numbers (or nothing)") from e
    return t


def _layout(folder: Path) -> tuple[str, int, bool]:
    files = dataset.raw_files(folder)
    if not files:
        raise EditError("the dataset's files are no longer stored")
    return dataset._shape(files[0])  # (delimiter, columns, header): every file has the same (dataset.build)


def _file(folder: Path, file: str) -> Path:
    p = folder / dataset.RAW / dataset.safe_relpath(file)
    if not p.is_file():
        raise EditError(f"no file {file!r} in this dataset")
    return p


def _text(p: Path) -> str:
    """A file's text with its line endings as they are (read_text would turn \\r\\n into \\n)."""
    return p.read_bytes().decode("utf-8", errors="replace")


def _rows(lines: list[str], header: bool) -> list[int]:
    """The index in `lines` of each data row: the lines that are not empty, after the header row when there is one."""
    idx = [i for i, line in enumerate(lines) if line.strip()]
    return idx[1:] if header else idx


def _split(line: str) -> tuple[str, str]:
    body = line.rstrip("\r\n")
    return body, line[len(body):]


def check(folder: Path, edits: dict) -> dict[str, tuple[str, str]]:
    """{address: (old text, new text)} for every edit, once each is known to exist and be a number; EditError else."""
    if not isinstance(edits, dict) or not edits:
        raise EditError("no value to change")
    delim, ncol, header = _layout(folder)
    out: dict[str, tuple[str, str]] = {}
    texts: dict[str, list[str]] = {}
    for addr, text in edits.items():
        file, col, row = parse(addr)
        if not 1 <= col <= ncol:
            raise EditError(f"{addr}: the files have {ncol} columns ({col_letter(1)}–{col_letter(ncol)})")
        if file not in texts:
            texts[file] = _text(_file(folder, file)).splitlines(keepends=True)
        lines = texts[file]
        rows = _rows(lines, header)
        if row > len(rows):
            raise EditError(f"{addr}: {file} has {len(rows)} rows")
        body, _ = _split(lines[rows[row - 1]])
        fields = body.split(delim)
        old = fields[col - 1].strip() if col <= len(fields) else ""
        out[address(file, col, row)] = (old, _value(text))
    return out


def _edited(path: Path, changes: dict[tuple[int, int], str], delim: str, header: bool) -> bytes:
    lines = _text(path).splitlines(keepends=True)
    rows = _rows(lines, header)
    for (row, col), text in changes.items():
        body, end = _split(lines[rows[row - 1]])
        fields = body.split(delim)
        fields += [""] * (col - len(fields))
        fields[col - 1] = text
        lines[rows[row - 1]] = delim.join(fields) + end
    return "".join(lines).encode("utf-8")


def new_version(data: Path, folder: Path, edits: dict) -> dict:
    """A copy of the dataset with `edits` written in, imported as the next version under the same name, with the
    column names of this one. The files of `folder` are not changed."""
    from . import dictionary

    checked = check(folder, edits)
    delim, _, header = _layout(folder)
    by_file: dict[str, dict[tuple[int, int], str]] = {}
    for addr, (_, new) in checked.items():
        file, col, row = parse(addr)
        by_file.setdefault(file, {})[(row, col)] = new
    name = json.loads((folder / "source.json").read_text(encoding="utf-8"))["name"]
    root = folder / dataset.RAW
    stage = dataset.staging(data)
    for p in dataset.raw_files(folder):
        rel = p.relative_to(root).as_posix()
        dst = stage / dataset.RAW / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if rel in by_file:
            dst.write_bytes(_edited(p, by_file[rel], delim, header))
        else:
            shutil.copyfile(p, dst)
    res = dataset.finish(data, stage, name)
    doc = dictionary.current(folder)
    target = data / res["id"]
    if doc.get("columns") and not res["duplicate"]:
        entries = [{"index": e["index"], "label": e["label"], "unit": e.get("unit"), "definition": e.get("definition"),
                    "page": int(m[1]) if (m := re.search(r"p\.(\d+)$", e.get("source") or "")) else None}
                   for e in doc["columns"]]
        dictionary.apply(target, entries, doc.get("source"))
        res["stats"] = json.loads((target / "catalog.json").read_text(encoding="utf-8"))["stats"]
    return res


def _digest(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def diff(old: Path, new: Path, limit: int = MAX_DIFF) -> dict:
    """The values that differ from dataset `old` to dataset `new` (two versions of the same files):
    {"cells": [{"cell", "file", "row", "column", "a", "b"}], "files": {"changed", "added", "removed"}, "truncated"}."""
    delim, _, header = _layout(new)
    ra, rb = old / dataset.RAW, new / dataset.RAW
    fa = {p.relative_to(ra).as_posix(): p for p in dataset.raw_files(old)}
    fb = {p.relative_to(rb).as_posix(): p for p in dataset.raw_files(new)}
    changed = sorted(f for f in set(fa) & set(fb) if _digest(fa[f]) != _digest(fb[f]))
    cells, truncated = [], False
    for f in changed:
        la = _text(fa[f]).splitlines()
        lb = _text(fb[f]).splitlines()
        rows_a, rows_b = _rows(la, header), _rows(lb, header)
        for r in range(max(len(rows_a), len(rows_b))):
            xa = la[rows_a[r]].split(delim) if r < len(rows_a) else []
            xb = lb[rows_b[r]].split(delim) if r < len(rows_b) else []
            for c in range(max(len(xa), len(xb))):
                a = xa[c].strip() if c < len(xa) else ""
                b = xb[c].strip() if c < len(xb) else ""
                if a != b:
                    if len(cells) >= limit:
                        truncated = True
                        break
                    cells.append({"cell": address(f, c + 1, r + 1), "file": f, "row": r + 1, "column": c + 1,
                                  "a": a, "b": b})
    return {"cells": cells, "truncated": truncated,
            "files": {"changed": changed, "added": sorted(set(fb) - set(fa)), "removed": sorted(set(fa) - set(fb))}}
