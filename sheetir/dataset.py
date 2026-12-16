"""Measurement datasets: many same-shaped CSV files of numbers with no header row, such as the NIST AMMT "Overhang
Part X4" data (a folder per part, a file per layer, 40 numeric columns). They are imported straight into DuckDB as
one table, instead of being parsed cell by cell as workbooks are (a part's 250 layers would otherwise be 250
workbooks of up to 250,000 cells each, with no table found in any of them).

    data/<id>/source.json      the source record (web/provenance.py) with "kind": "dataset"
    data/<id>/raw/<path>       the uploaded files, under their paths relative to the folder the user chose
    data/<id>/data.duckdb      table `measurements`: part, layer, source_file, then one column per file column
    data/<id>/catalog.json     the layout of a workbook's catalog (sheetir.catalog.store) with one card, so the
                               project catalog and the query agent read a dataset as they read a workbook
    data/<id>/dictionary.json  names, units and definitions of the columns, confirmed by the user (sheetir.dictionary)

`part` is the number in the name of a file's folder (part01 -> 1), `layer` the number in its file name
(L0125.csv -> 125). A value written NaN, or left empty, is NULL. The dataset id is the first 12 hex digits of a
SHA-256 over every file's relative path and content, so the same files always give the same dataset.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import re
import sqlite3
from pathlib import Path

import duckdb

from .catalog.models import CatalogCard, ColumnDesc
from .catalog.store import CATALOG_FILE, DB_FILE, PIPELINE_VERSION, _replace

KIND = "dataset"
CARD_ID = "dataset"  # the card of a dataset; in a project catalog it becomes <file alias>__dataset
TABLE = "measurements"
RAW = "raw"
DICTIONARY = "dictionary.json"
SUFFIXES = (".csv", ".tsv", ".txt")
NULLS = ["NaN", "nan", "NAN", "NA", ""]
MAX_FILES = 5000
MAX_WARNINGS = 6  # describe_table shows six


class DatasetError(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


# ---- files -----------------------------------------------------------------------------------------------------------

def safe_relpath(path: str) -> Path:
    """A path relative to the folder the user chose, as the browser sends it (webkitRelativePath); refused when it
    could point outside the dataset's folder."""
    parts = [p for p in re.split(r"[\\/]+", path or "") if p not in ("", ".")]
    if not parts or any(p == ".." or ":" in p or p.startswith("~") for p in parts):
        raise DatasetError("bad_path", f"bad file path {path!r}")
    return Path(*parts)


def add_file(folder: Path, relpath: str, data: bytes) -> Path:
    rel = safe_relpath(relpath)
    if rel.suffix.lower() not in SUFFIXES:
        raise DatasetError("unsupported_type", f"{rel.name}: only .csv, .tsv and .txt files can be part of a dataset")
    dst = folder / RAW / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)
    return dst


def raw_files(folder: Path) -> list[Path]:
    root = folder / RAW
    return sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in SUFFIXES) if root.is_dir() else []


def content_hash(folder: Path) -> str:
    """SHA-256 over every file's relative path and content."""
    h = hashlib.sha256()
    root = folder / RAW
    for p in raw_files(folder):
        h.update(p.relative_to(root).as_posix().encode("utf-8") + b"\0")
        h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def _number(text: str) -> int | None:
    found = re.findall(r"\d+", text or "")
    return int(found[-1]) if found else None


def _numeric(v: str) -> bool:
    v = v.strip()
    if v in NULLS:
        return True
    try:
        float(v)
        return True
    except ValueError:
        return False


def _shape(path: Path) -> tuple[str, int, bool]:
    """(delimiter, number of columns, whether the first line is a header) of a file, from its first lines."""
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
        lines = f.read(65536).splitlines()
    if not lines:
        raise DatasetError("empty_file", f"{path.name} is empty")
    first = lines[0]
    delim = max(("\t", ",", ";"), key=first.count) if any(d in first for d in "\t,;") else ","
    fields = next(csv.reader([first], delimiter=delim))
    return delim, len(fields), not all(_numeric(v) for v in fields)


def _slug(text: str) -> str:
    s = re.sub(r"[^0-9a-zA-Z]+", "_", text.strip().lower()).strip("_")
    return s or "col"


def _header_names(path: Path, delim: str) -> list[str]:
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
        fields = next(csv.reader(f, delimiter=delim))
    out, taken = [], {"part", "layer", "source_file"}
    for v in fields:
        base = _slug(v)
        if base[0].isdigit():
            base = "c_" + base
        name, n = base, 2
        while name in taken:
            name, n = f"{base}_{n}", n + 1
        taken.add(name)
        out.append(name)
    return out


def default_names(n: int) -> list[str]:
    width = max(2, len(str(n)))
    return [f"c{i:0{width}d}" for i in range(1, n + 1)]


def _sql_str(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


# ---- import ----------------------------------------------------------------------------------------------------------

def build(folder: Path, name: str) -> dict:
    """Read the files in folder/raw into data.duckdb (table `measurements`) and write catalog.json. Returns the
    catalog's stats. Raises DatasetError when the files are not one numeric dataset."""
    files = raw_files(folder)
    if not files:
        raise DatasetError("no_files", "no .csv, .tsv or .txt files in this dataset")
    if len(files) > MAX_FILES:
        raise DatasetError("too_many_files", f"a dataset can hold up to {MAX_FILES} files")
    shapes: dict[tuple, list[Path]] = {}
    for p in files:
        shapes.setdefault(_shape(p), []).append(p)
    if len(shapes) > 1:
        kinds = sorted(shapes.items(), key=lambda kv: -len(kv[1]))
        odd = kinds[1][1][0].relative_to(folder / RAW).as_posix()
        raise DatasetError("mixed_shapes", f"the files do not all have the same columns: {len(kinds[0][1])} have "
                           f"{kinds[0][0][1]}, but {odd} has {kinds[1][0][1]}")
    (delim, ncol, header), = shapes
    names = _header_names(files[0], delim) if header else default_names(ncol)

    root = folder / RAW
    rows = []
    for p in files:
        rel = p.relative_to(root)
        rows.append((p.as_posix(), rel.as_posix(), _number(rel.parent.name) if rel.parent.name else None,
                     _number(p.stem)))
    tmp = folder / (DB_FILE + ".tmp")
    tmp.unlink(missing_ok=True)
    con = duckdb.connect(str(tmp))
    try:
        con.execute("CREATE TABLE _files (path VARCHAR, source_file VARCHAR, part INTEGER, layer INTEGER)")
        con.executemany("INSERT INTO _files VALUES (?, ?, ?, ?)", rows)
        columns = "{" + ", ".join(f"{_sql_str(c)}: 'DOUBLE'" for c in names) + "}"
        paths = "[" + ", ".join(_sql_str(r[0]) for r in rows) + "]"
        nulls = "[" + ", ".join(map(_sql_str, NULLS)) + "]"
        try:
            con.execute(f"CREATE TABLE _raw AS SELECT row_number() OVER () AS _rn, * FROM read_csv({paths}, "
                        f"delim={_sql_str(delim)}, header={'true' if header else 'false'}, columns={columns}, "
                        f"nullstr={nulls}, filename=true)")
        except duckdb.Error as exc:
            raise DatasetError("not_numeric", f"the files could not be read as numbers: {str(exc)[:300]}") from exc
        cols = ", ".join(f'r."{c}"' for c in names)
        con.execute(f"CREATE TABLE {TABLE} AS SELECT f.part, f.layer, f.source_file, {cols} FROM _raw r "
                    f"JOIN _files f ON r.filename = f.path ORDER BY f.part, f.layer, r._rn")
        con.execute("DROP TABLE _raw")
        con.execute("DROP TABLE _files")
    finally:
        con.close()
    _replace(tmp, folder / DB_FILE)
    return write_catalog(folder, name)


# ---- catalog ---------------------------------------------------------------------------------------------------------

def _ranges(values: list[int]) -> str:
    """[1, 2, 3, 7] -> '1–3, 7'."""
    out, start, prev = [], None, None
    for v in sorted(values):
        if start is None:
            start = prev = v
        elif v == prev + 1:
            prev = v
        else:
            out.append(f"{start}–{prev}" if prev != start else str(start))
            start = prev = v
    if start is not None:
        out.append(f"{start}–{prev}" if prev != start else str(start))
    return ", ".join(out)


def _span(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{names[0]}–{names[-1]}"


def _groups(cols: list[str], key) -> list[tuple[object, list[str]]]:
    """Runs of adjacent columns with the same key (None keys dropped)."""
    out: list[tuple[object, list[str]]] = []
    for c in cols:
        k = key(c)
        if k is None:
            continue
        if out and out[-1][0] == k and cols.index(out[-1][1][-1]) == cols.index(c) - 1:
            out[-1][1].append(c)
        else:
            out.append((k, [c]))
    return out


def load_dictionary(folder: Path) -> dict[str, dict]:
    """{column: {"label", "unit", "definition", "source"}} from dictionary.json, or {}."""
    p = folder / DICTIONARY
    if not p.exists():
        return {}
    return {e["column"]: e for e in json.loads(p.read_text(encoding="utf-8")).get("columns", [])}


def data_columns(con) -> list[str]:
    return [r[0] for r in con.execute(f"DESCRIBE {TABLE}").fetchall() if r[0] not in ("part", "layer", "source_file")]


def write_catalog(folder: Path, name: str) -> dict:
    """Profile the table and write catalog.json: one card, the dataset's column statistics, and warnings about
    columns that are empty for whole layers or often exactly 0 (what an average over them must account for)."""
    con = duckdb.connect(str(folder / DB_FILE), read_only=True)
    try:
        cols = data_columns(con)
        n, n_parts, n_layers, lo, hi, n_files = con.execute(
            f"SELECT COUNT(*), COUNT(DISTINCT part), COUNT(DISTINCT layer), MIN(layer), MAX(layer), "
            f"COUNT(DISTINCT source_file) FROM {TABLE}").fetchone()
        agg = ", ".join(f'COUNT("{c}"), MIN("{c}"), MAX("{c}"), SUM(CASE WHEN "{c}" = 0 THEN 1 ELSE 0 END), '
                        f'MIN(CASE WHEN "{c}" <> 0 THEN "{c}" END)' for c in cols)
        flat = con.execute(f"SELECT {agg} FROM {TABLE}").fetchone()
        stats = {c: {"count": flat[5 * i], "min": flat[5 * i + 1], "max": flat[5 * i + 2], "zeros": flat[5 * i + 3],
                     "_min_nonzero": flat[5 * i + 4]} for i, c in enumerate(cols)}
        per_layer = con.execute(f"SELECT layer, {', '.join(f'COUNT({chr(34)}{c}{chr(34)})' for c in cols)} "
                                f"FROM {TABLE} GROUP BY layer ORDER BY layer").fetchall()
        parts = con.execute(f"SELECT part, MIN(source_file), COUNT(DISTINCT source_file), MIN(layer), MAX(layer), "
                            f"COUNT(*) FROM {TABLE} GROUP BY part ORDER BY part").fetchall()
        cur = con.execute(f"SELECT * FROM {TABLE} WHERE layer IS NOT DISTINCT FROM (SELECT MAX(layer) FROM {TABLE}) "
                          f"LIMIT 3 OFFSET 10")
        sample = [dict(zip([d[0] for d in cur.description], r)) for r in cur.fetchall()] if n else []
    finally:
        con.close()

    dictionary = load_dictionary(folder)
    empty_layers = {c: [r[0] for r in per_layer if r[0] is not None and r[1 + i] == 0] for i, c in enumerate(cols)}
    for c in cols:
        stats[c]["empty_layers"] = _ranges(empty_layers[c]) if empty_layers[c] else ""
    def verb(group):
        return "is" if len(group) == 1 else "are"

    warnings, notes = [], []  # notes: the same, structured, for the UI to say in its language
    for layers, group in _groups(cols, lambda c: _ranges(empty_layers[c]) or None):
        if not stats[group[0]]["count"]:
            warnings.append(f"{_span(group)} {verb(group)} empty (NULL) in every row")
            notes.append({"kind": "empty_all", "columns": _span(group)})
        else:
            warnings.append(f"{_span(group)} {verb(group)} empty (NULL) in layer {layers}: averages over "
                            f"{'it' if len(group) == 1 else 'them'} cover the other layers only")
            notes.append({"kind": "empty_layers", "columns": _span(group), "layers": layers})
    # 0 as a special value: a column whose other values are all above 0 (a melt pool of size 0: none was measured)
    for share, group in _groups(cols, lambda c: round(100 * stats[c]["zeros"] / n, 1)
                                if n and 0.001 <= stats[c]["zeros"] / n <= 0.5 and (stats[c]["_min_nonzero"] or 0) > 0
                                else None):
        warnings.append(f"{_span(group)} {verb(group)} exactly 0 in {share}% of rows while the other values are above "
                        "0, so 0 means nothing was measured: leave those rows out of averages and minimums "
                        f"(WHERE ... > 0) and say so")
        notes.append({"kind": "zeros", "columns": _span(group), "share": share})
    for value, group in _groups(cols, lambda c: stats[c]["min"] if stats[c]["count"] == n and n
                                and stats[c]["min"] == stats[c]["max"] else None):
        warnings.append(f"{_span(group)} {'is' if len(group) == 1 else 'are'} always {value:g}")
        notes.append({"kind": "constant", "columns": _span(group), "value": value})
    for c in cols:
        stats[c].pop("_min_nonzero")
    extra = warnings[MAX_WARNINGS:]
    warnings = warnings[:MAX_WARNINGS]

    def described(c: str) -> ColumnDesc:
        d, s = dictionary.get(c, {}), stats[c]
        rng = f"{s['count']} values, {s['min']:g} to {s['max']:g}" if s["count"] else "no values"
        if d:
            text = f"{d.get('label') or c}: {d.get('definition') or ''}".rstrip(": ")
            if d.get("source"):
                text += f" (from {d['source']})"
            return ColumnDesc(name=c, description=f"{text}. {rng}", unit=d.get("unit"), dtype="float",
                              display_name=d.get("label"), definition=d.get("definition") or None)
        return ColumnDesc(name=c, description=f"column {cols.index(c) + 1} of the files; not named yet. {rng}",
                          dtype="float")

    folders = {p: Path(f).parent.name for p, f, *_ in parts}
    described_cols = [
        ColumnDesc(name="part", description="the number in the name of the row's folder (part01 -> 1)", dtype="int"),
        ColumnDesc(name="layer", description=f"the number in the row's file name (L0125.csv -> 125); {lo} to {hi}",
                   dtype="int"),
        ColumnDesc(name="source_file", description="the file the row comes from, relative to the uploaded folder",
                   dtype="text"),
        *map(described, cols)]
    named = sum(1 for c in cols if c in dictionary)
    description = (f"Measurement dataset: {n} rows from {n_files} CSV files, one row per measured point. "
                   f"{n_parts} part{'s' if n_parts != 1 else ''} (column part), {n_layers} layers (column layer, "
                   f"{lo} to {hi}). Columns {_span(cols)} are the files' columns in order"
                   + (f"; {named} of them are named from the project's documents." if named else
                      ", not named yet: their meaning is in the project's documents.")
                   + (" " + " ".join(f"Also: {w}." for w in extra) if extra else ""))
    card = CatalogCard(
        card_id=CARD_ID, sql_name=TABLE, title=name, description=description, columns=described_cols,
        row_count=n, sample_rows=[{k: (round(v, 6) if isinstance(v, float) else v) for k, v in r.items()}
                                  for r in sample],
        sources=[{"sheet": folders.get(p) or name, "range": f"{nf} files, layers {a}–{b}", "value": str(p),
                  "title": name} for p, _, nf, a, b, _ in parts],
        keywords=["dataset", "measurements", "part", "layer"]
                 + [str(d.get("label")) for d in dictionary.values() if d.get("label")],
        warnings=warnings, described_by="rules")
    data = {"version": PIPELINE_VERSION, "kind": KIND, "built_at": now(), "model": None, "specs": [], "tables": [],
            "families": [], "relations": [], "cards": [card.model_dump(mode="json")], "errors": [],
            "stats": {"tables": 1, "rows": n, "files": n_files, "parts": n_parts, "layers": n_layers,
                      "columns": len(cols), "named_columns": named, "cards": 1, "kind": KIND},
            "dataset": {"columns": [{"name": c, "index": i + 1, **stats[c]} for i, c in enumerate(cols)],
                        "parts": [{"part": p, "folder": folders.get(p), "files": nf, "first_layer": a, "last_layer": b,
                                   "rows": r} for p, _, nf, a, b, r in parts],
                        "layers": {"count": n_layers, "first": lo, "last": hi}, "notes": notes}}
    tmp = folder / (CATALOG_FILE + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
    _replace(tmp, folder / CATALOG_FILE)
    return data["stats"]


def summary(folder: Path) -> dict:
    """What the UI shows for a dataset in place of a workbook's structure."""
    from .dataset_rows import groups_of  # the data browser's column groups (dataset_rows imports this module)
    data = json.loads((folder / CATALOG_FILE).read_text(encoding="utf-8"))
    card = data["cards"][0]
    cols = {c["name"]: c for c in card["columns"]}
    dictionary = load_dictionary(folder)
    return {"kind": KIND, "table": TABLE, "stats": data["stats"], "built_at": data.get("built_at"),
            "parts": data["dataset"]["parts"], "layers": data["dataset"]["layers"], "warnings": card["warnings"],
            "notes": data["dataset"].get("notes", []),
            "description": card["description"], "dictionary": bool(dictionary), "groups": groups_of(folder),
            "columns": [{**c, "unit": cols.get(c["name"], {}).get("unit"),
                         "label": (dictionary.get(c["name"]) or {}).get("label"),
                         "definition": (dictionary.get(c["name"]) or {}).get("definition"),
                         "description": cols.get(c["name"], {}).get("description")}
                        for c in data["dataset"]["columns"]]}


# ---- a workbook upload that looks like a dataset ---------------------------------------------------------------------

def looks_like_dataset(ir_db: Path, min_cells: int = 200) -> bool:
    """A parsed upload with no table found, no formula, and almost only numbers (NaN counted as a number): a
    measurement file with no header row, better imported as a dataset. Rules only, no model."""
    con = sqlite3.connect(f"file:{ir_db.as_posix()}?mode=ro", uri=True)
    try:
        tables = con.execute("SELECT COUNT(*) FROM tables").fetchone()[0]
        cells, numbers, formulas = con.execute(
            "SELECT COUNT(*), SUM(vtype = 'number' OR (vtype = 'text' AND value IN ('\"NaN\"', '\"nan\"'))), "
            "SUM(vtype = 'formula') FROM cells").fetchone()
    finally:
        con.close()
    return tables == 0 and not formulas and cells >= min_cells and (numbers or 0) >= 0.95 * cells


# ---- storing an upload -----------------------------------------------------------------------------------------------

STAGING = "_staging"  # data/_staging/<upload id>/raw/...: files of a dataset still being uploaded
_UPLOAD_RE = re.compile(r"^[0-9a-f]{16}$")


def staging(data: Path, upload: str | None = None) -> Path:
    """The folder that collects a dataset's files while they are uploaded (a new one when `upload` is None)."""
    import secrets

    upload = upload or secrets.token_hex(8)
    if not _UPLOAD_RE.match(upload):
        raise DatasetError("bad_upload", "bad upload id")
    return data / STAGING / upload


def _record(folder: Path, name: str, sha: str, size: int, stats: dict) -> dict:
    """source.json, with the fields web/provenance.py keeps for workbooks plus kind, files and rows."""
    manifest = folder / "source.json"
    counter = 1 + max((json.loads((f / "source.json").read_text(encoding="utf-8")).get("last_seq", 0)
                       for f in folder.parent.iterdir() if (f / "source.json").exists()), default=0)
    rec = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else {
        "name": name, "aliases": [], "sha256": sha, "size": size, "file_modified": None, "first_uploaded": now(),
        "uploads": 0, "seq": counter, "kind": KIND}
    rec.update({"last_uploaded": now(), "uploads": rec.get("uploads", 0) + 1, "last_seq": counter,
                "files": stats.get("files"), "rows": stats.get("rows"), "columns": stats.get("columns")})
    manifest.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    return rec


def finish(data: Path, stage: Path, name: str) -> dict:
    """Turn the uploaded files in `stage` into the dataset data/<id>: the same files again reuse the stored one.
    Returns {"id", "name", "duplicate", "stats"}; raises DatasetError (and keeps nothing) when they are not a
    numeric dataset."""
    import shutil

    files = raw_files(stage)
    if not files:
        raise DatasetError("no_files", "no .csv, .tsv or .txt files were uploaded")
    sha = content_hash(stage)
    wid = sha[:12]
    target = data / wid
    size = sum(p.stat().st_size for p in files)
    if (target / CATALOG_FILE).exists() and (target / DB_FILE).exists():
        shutil.rmtree(stage)
        stats = json.loads((target / CATALOG_FILE).read_text(encoding="utf-8"))["stats"]
        rec = _record(target, name, sha, size, stats)
        return {"id": wid, "name": rec["name"], "duplicate": True, "stats": stats}
    if target.exists():  # an earlier attempt that stopped half way
        shutil.rmtree(target)
    shutil.move(str(stage), str(target))
    try:
        stats = build(target, name)
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        raise
    rec = _record(target, name, sha, size, stats)
    return {"id": wid, "name": rec["name"], "duplicate": False, "stats": stats}


def import_folder(data: Path, src: Path, name: str | None = None) -> dict:
    """A dataset from a folder on this machine (the CLI): its files keep their paths under the folder's own name,
    as a browser sends them when the user picks that folder."""
    import shutil

    stage = staging(data)
    for p in sorted(src.rglob("*")):
        if p.is_file() and p.suffix.lower() in SUFFIXES:
            dst = stage / RAW / src.name / p.relative_to(src)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, dst)
    return finish(data, stage, name or src.name)


def is_dataset_card(card) -> bool:
    """Whether a catalog card (sheetir.catalog.models.CatalogCard) is a dataset's, alone or in a project catalog."""
    return card.card_id == CARD_ID or card.card_id.endswith("__" + CARD_ID)


def is_dataset(folder: Path) -> bool:
    p = folder / "source.json"
    return p.exists() and json.loads(p.read_text(encoding="utf-8")).get("kind") == KIND
