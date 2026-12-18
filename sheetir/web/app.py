"""Local web UI over SheetIR databases (FastAPI). Nothing is fetched from the internet.

Pages:
    /         landing page and, at /app/, the chat UI: the static build of frontend/ in static/app
              (falls back to the legacy page if not built)
    /legacy   structure browser, static/index.html

Layout of the data directory (default ./data, override with SHEETIR_DATA):
    data/<id>/<original file name>.xlsx   copy of the upload (the user's file is never touched)
    data/<id>/ir.db                       SheetIR database
where <id> is the first 12 hex chars of the workbook's SHA-256. With SHEETIR_USER_HEADER set (see users.py), each
signed-in user gets the same layout under data/users/<user>/.
"""

from __future__ import annotations

import contextvars
import csv
import datetime as dt
import gc
import hashlib
import io
import json
import logging
import os
import queue
import re
import shutil
import sqlite3
import tempfile
import threading
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import FastAPI, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import __version__, explain, fixes
from .. import dataset as datasets
from .. import dataset_edits, dataset_report, dataset_rows, dictionary
from ..dataset import DatasetError
from ..agent.loop import answer as agent_answer
from ..agent.tools import jsonable
from ..agent.whatif_tools import WhatIfTools
from ..agent.workbook_tools import WorkbookTools
from ..build import build_ir
from ..catalog.store import CATALOG_FILE, CatalogHandle, build_catalog
from ..config import get_settings, is_local_url
from ..history import History
from ..issue_view import GridBuilder, twin_values
from ..convert import SUFFIXES
from ..llm import get_llm, llm_status as _llm_settings_status
from ..loader import WorkbookError
from ..report import audit_report, to_html, to_markdown
from ..sample import make_quotation
from ..store import IR_SCHEMA, TRACE_SQL
from ..twin import check as check_twin, export_module, reference_values, stored as stored_twin
from ..understand import ask
from ..verify import NOT_UNDERSTOOD
from ..whatif import Engine, WhatIfError
from ..catalog.project import ProjectCatalog
from . import graph, knowledge, memory, projects, provenance, users
from .chats import ChatError, Chats
from .basepath import BasePathMiddleware
from .charts import charts
from .history_api import record_edit, router as history_router, who as history_who
from .chat import answer, find_cells

STATIC = Path(__file__).parent / "static"
CHAT_UI = STATIC / "app"  # written by `npm run build` in frontend/
_ID_RE = re.compile(r"^[0-9a-f]{12}$")
MAX_SQL_ROWS = 500
MAX_LAYOUT_CELLS = 30_000  # per sheet, for the overview minimaps

app = FastAPI(title="SheetTwin · SheetIR")
app.add_middleware(BasePathMiddleware)  # UI behind a proxy prefix (see basepath.py)
app.add_middleware(users.UserScopeMiddleware)  # per-user data behind a sign-in gateway (see users.py)
log = logging.getLogger("sheetir.web")


def data_dir() -> Path:
    """The data directory of this request: the signed-in user's own (users.py), or the shared one."""
    d = users.scoped(Path(os.environ.get("SHEETIR_DATA", "data")))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _folder(wid: str) -> Path:
    """The stored upload, parsed or not."""
    if not _ID_RE.match(wid):
        raise HTTPException(400, "bad workbook id")
    p = data_dir() / wid
    if not p.is_dir():
        raise HTTPException(404, "workbook not found")
    return p


NOT_APPLICABLE = {"kind": "not_applicable",
                  "message": "this is a dataset: it has no workbook structure, formulas or issues; ask about it in the "
                             "chat, or look at its columns in the dataset view"}


def _db_path(wid: str) -> Path:
    if not _ID_RE.match(wid):
        raise HTTPException(400, "bad workbook id")
    p = data_dir() / wid / "ir.db"
    if not p.exists():
        if datasets.is_dataset(p.parent):
            raise HTTPException(409, NOT_APPLICABLE)
        raise HTTPException(404, "workbook not found")
    return p


def _is_dataset(wid: str | None) -> bool:
    """A measurement dataset (sheetir.dataset) rather than a parsed workbook."""
    return bool(wid) and _ID_RE.match(wid) is not None and datasets.is_dataset(data_dir() / wid)


def _connect(wid: str) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{_db_path(wid).as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _rows(con, sql, *args) -> list[dict]:
    return [dict(r) for r in con.execute(sql, args).fetchall()]


def _loads(v):
    return None if v is None else json.loads(v)


def _db_counts(db: Path) -> dict:
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        q = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
        return {"sheets": len(json.loads(dict(con.execute("SELECT key, value FROM meta").fetchall()).get("sheets") or "[]")),
                "cells": q("SELECT COUNT(*) FROM cells"), "formula_cells": q("SELECT COUNT(*) FROM cells WHERE vtype='formula'"),
                "formula_groups": q("SELECT COUNT(*) FROM formula_groups"), "tables": q("SELECT COUNT(*) FROM tables"),
                "params": q("SELECT COUNT(*) FROM params"), "edges": q("SELECT COUNT(*) FROM edges"),
                "relations": q("SELECT COUNT(*) FROM relations"), "issues": q("SELECT COUNT(*) FROM issues")}
    finally:
        con.close()


def _ingest(data: bytes, filename: str, file_modified: str | None = None) -> dict:
    """Store and parse an uploaded workbook. The same bytes always land in the same result (data/<sha256[:12]>);
    uploading them again reuses it, re-parsing only when it was built with an older IR schema."""
    name = Path(filename or "workbook.xlsx").name
    if not name.lower().endswith(SUFFIXES):
        raise HTTPException(400, {"kind": "unsupported_type", "ext": Path(name).suffix.lower(),
                                  "message": "only .xlsx / .xlsm / .xls / .ods / .csv / .tsv files are supported"})
    sha = hashlib.sha256(data).hexdigest()
    wid = sha[:12]
    folder = data_dir() / wid
    folder.mkdir(exist_ok=True)
    rec, seen = provenance.record_upload(folder, name, sha, len(data), file_modified)
    src = folder / rec["name"]
    if not src.exists():
        src.write_bytes(data)
    db = folder / "ir.db"
    tables_from = None
    if not seen:
        provenance.inherit_ignored(folder)
        tables_from = provenance.inherit_user_tables(folder)
    reparse = not seen or provenance.db_meta(db).get("ir_schema") != str(IR_SCHEMA)
    base = {"id": wid, "name": rec["name"], "duplicate": seen, "first_uploaded": rec["first_uploaded"], "reparsed": reparse}
    if reparse:
        failed = _parse(folder, src)
        if failed and tables_from:  # the carried-over tables do not fit this file: detect its tables instead
            provenance.save_user_tables(folder, {})
            tables_from = None
            failed = _parse(folder, src)
        if failed:
            return {**base, "failed": True, "error": failed, "counts": None, "status": "failed"}
    if tables_from:
        base["learned"] = {"tables_from": tables_from}
    h = _catalog(wid)
    try:  # no table, no formula, nearly only numbers: offer to import it as a dataset instead (rules, no model)
        suggest = datasets.looks_like_dataset(db)
    except sqlite3.Error:
        suggest = False
    return {**base, "failed": False, "counts": _db_counts(db), "status": provenance.db_meta(db).get("parse_status", "unverified"),
            "catalog": h.stats if h else None, "kind": "workbook", "suggest_dataset": suggest}


def _parse(folder: Path, src: Path) -> dict | None:
    """Build (and verify) the IR for a stored workbook, then its catalog. On failure of the IR, record why in
    error.json and return it; a catalog that fails to build only costs the agent (see _build_catalog)."""
    provenance.pin(folder)  # a result from before source.json keeps its upload time, and so its place in its versions
    try:
        build_ir(src, folder / "ir.db", user_tables=provenance.user_tables(folder), ignored=provenance.ignored(folder))
    except WorkbookError as exc:
        return provenance.record_failure(folder, exc.kind, exc.detail, __version__)
    except Exception as exc:  # noqa: BLE001 - a SheetIR bug: keep the upload, say so, retry after an upgrade
        return provenance.record_failure(folder, "parse_failed", f"{type(exc).__name__}: {exc}", __version__)
    provenance.clear_failure(folder)
    _build_catalog(folder)
    return None


CATALOG_ERROR = "catalog_error.txt"


def _build_catalog(folder: Path) -> CatalogHandle | None:
    """Clean tables, families, relations, cards and index for the agent (sheetir.catalog). The language model, when
    configured, writes the cards and reads unsure tables; without it the rules do. A failure is logged and kept in
    catalog_error.txt; chat then answers with the IR-only path."""
    err = folder / CATALOG_ERROR
    try:
        h = build_catalog(folder / "ir.db", folder, llm=get_llm())
    except Exception as exc:  # noqa: BLE001
        log.exception("catalog build failed for %s", folder.name)
        err.write_text(f"{type(exc).__name__}: {exc}", encoding="utf-8")
        return None
    if err.exists():
        err.unlink()
    return h


def _catalog(wid: str, build: bool = True) -> CatalogHandle | None:
    """The workbook's catalog; built now when missing or made by an older pipeline (and `build`)."""
    folder = _folder(wid)
    h = CatalogHandle.open(folder)
    if h is None and build and (folder / "ir.db").exists() and not (folder / CATALOG_ERROR).exists():
        h = _build_catalog(folder)
    return h


def _catalog_brief(h: CatalogHandle | None, folder: Path) -> dict:
    err = folder / CATALOG_ERROR
    if h is None:
        return {"built": False, "error": err.read_text(encoding="utf-8") if err.exists() else None}
    return {"built": True, "stats": h.stats, "errors": h.data.get("errors", [])[:10], "model": h.data.get("model"),
            "cards": [{"card_id": c.card_id, "sql_name": c.sql_name, "title": c.title, "row_count": c.row_count,
                       "time_coverage": c.time_coverage, "low_confidence": c.low_confidence,
                       "sheets": list(dict.fromkeys(s["sheet"] for s in c.sources)), "warnings": len(c.warnings)}
                      for c in h.cards]}


@app.get("/legacy", response_class=HTMLResponse)
def legacy():
    return (STATIC / "index.html").read_text(encoding="utf-8")


@app.get("/api/workbooks")
def list_workbooks():
    """Every result with its source (file name, SHA-256, size, upload times) and its version among results
    of the same file name, most recently uploaded first."""
    return provenance.catalog(data_dir())


def _workbook_ids() -> set[str]:
    """Every stored upload, parsed or not."""
    return {p.name for p in data_dir().iterdir()
            if _ID_RE.match(p.name) and ((p / "ir.db").exists() or (p / provenance.MANIFEST).exists())}


def _in_project(res: dict, project: str | None) -> dict:
    """Put an ingested upload into `project` (none: it shows up in "default" unless another project holds it)."""
    if project:
        with _project_errors():
            projects.add(data_dir(), project, res["id"])
    return res


class _project_errors:
    """Turn projects.ProjectError into the HTTP error it describes."""
    def __enter__(self):
        return self

    def __exit__(self, kind, exc, tb):
        if isinstance(exc, projects.ProjectError):
            raise HTTPException(exc.status, str(exc)) from exc
        return False


@app.post("/api/workbooks")
def upload(file: UploadFile, last_modified: int | None = Form(None), project: str | None = Form(None)):
    """`last_modified`: the file's modification time on the uploader's machine, in ms since the epoch. `project`: the
    project the file is added to."""
    if project:
        with _project_errors():
            projects.workbooks_of(data_dir(), project, set())  # 404 before parsing
    modified = (dt.datetime.fromtimestamp(last_modified / 1000).isoformat(timespec="seconds")
                if last_modified else None)
    return _in_project(_ingest(file.file.read(), file.filename, modified), project)


# ---- datasets (sheetir.dataset) ---------------------------------------------------------------------------------------

class DatasetFinish(BaseModel):
    name: str
    project: str | None = None


class _dataset_errors(_project_errors):
    """Turn DatasetError into a 400 with its kind, as other upload errors."""
    def __exit__(self, kind, exc, tb):
        if isinstance(exc, DatasetError):
            raise HTTPException(400, {"kind": exc.kind, "message": str(exc)}) from exc
        return super().__exit__(kind, exc, tb)


@app.post("/api/datasets")
def start_dataset():
    """Start uploading a dataset: files go to /datasets/{upload}/files in batches, then /finish imports them."""
    stage = datasets.staging(data_dir())
    (stage / datasets.RAW).mkdir(parents=True)
    return {"upload": stage.name}


def _stage(upload: str) -> Path:
    with _dataset_errors():
        stage = datasets.staging(data_dir(), upload)
    if not stage.is_dir():
        raise HTTPException(404, "upload not found")
    return stage


@app.post("/api/datasets/{upload}/files")
def add_dataset_files(upload: str, files: list[UploadFile], paths: list[str] = Form(...)):
    """A batch of files, each with its path relative to the folder the user chose (webkitRelativePath)."""
    stage = _stage(upload)
    if len(paths) != len(files):
        raise HTTPException(400, "send one path per file")
    with _dataset_errors():
        for f, rel in zip(files, paths):
            datasets.add_file(stage, rel, f.file.read())
    return {"upload": upload, "files": len(datasets.raw_files(stage))}


@app.post("/api/datasets/{upload}/finish")
def finish_dataset(upload: str, req: DatasetFinish):
    """Import the uploaded files as one dataset (the same files again reuse it) and add it to `project`."""
    if req.project:
        with _project_errors():
            projects.workbooks_of(data_dir(), req.project, set())  # 404 before importing
    stage = _stage(upload)
    with _dataset_errors():
        res = datasets.finish(data_dir(), stage, req.name.strip() or "dataset")
    return _in_project({**res, "kind": "dataset", "failed": False, "status": "dataset", "counts": None}, req.project)


class DictionaryRequest(BaseModel):
    project: str
    doc: str | None = None  # the project document to read; by default the one that names the most columns


class DictionaryEntry(BaseModel):
    index: int
    label: str
    unit: str | None = None
    definition: str = ""
    page: int | None = None


class DictionaryApply(BaseModel):
    entries: list[DictionaryEntry]
    source: str | None = None  # the document they come from, for citations: "NIST.AMS.100-69.pdf"


def _dataset_folder(wid: str) -> Path:
    folder = _folder(wid)
    if not datasets.is_dataset(folder):
        raise HTTPException(409, {"kind": "not_a_dataset", "message": "only a dataset has a column dictionary"})
    return folder


# ---- a dataset's rows: the data browser ----------------------------------------------------------------------------------

def _dataset_folder(wid: str) -> Path:
    folder = _folder(wid)
    if not datasets.is_dataset(folder):
        raise HTTPException(409, {"kind": "not_a_dataset", "message": "only a dataset has rows to browse"})
    return folder


def _rows_query(file: str | None, part: int | None, layer_min: int | None, layer_max: int | None,
                layers: str | None, f: list[str]) -> dataset_rows.Query:
    try:
        return dataset_rows.Query(
            file=file, part=part, layer_min=layer_min, layer_max=layer_max,
            layers=[int(x) for x in layers.split(",") if x.strip()] if layers else [],
            filters=[dataset_rows.Filter.parse(x) for x in f])
    except ValueError as e:
        raise HTTPException(400, {"kind": "bad_query", "message": str(e)}) from e


@app.get("/api/workbooks/{wid}/files")
def dataset_files(wid: str):
    """A dataset's files: part, layer, rows, and the share of 0 in the column its warnings name (zero_column)."""
    return dataset_rows.files(_dataset_folder(wid))


@app.get("/api/workbooks/{wid}/rows")
def dataset_rows_page(wid: str, file: str | None = None, part: int | None = None, layer_min: int | None = None,
                      layer_max: int | None = None, layers: str | None = None, cols: str | None = None,
                      f: list[str] = Query(default=[]), offset: int = 0, limit: int = 100):
    """A page of a dataset's rows in the files picked (file, part, layer_min/layer_max, layers=7,9), each with its file,
    its line in that file and whether it meets the filters (f=column:op:number, op one of eq ne gt ge lt le). The
    rows that do not are kept, marked kept: false, so the browser can show them struck through."""
    q = _rows_query(file, part, layer_min, layer_max, layers, f)
    try:
        return dataset_rows.browse(_dataset_folder(wid), q, [c for c in (cols or "").split(",") if c], offset, limit)
    except dataset_rows.RowsError as e:
        raise HTTPException(400, {"kind": "bad_query", "message": str(e)}) from e


@app.get("/api/workbooks/{wid}/rows.csv")
def dataset_rows_csv(wid: str, file: str | None = None, part: int | None = None, layer_min: int | None = None,
                     layer_max: int | None = None, layers: str | None = None, cols: str | None = None,
                     f: list[str] = Query(default=[])):
    """The rows that meet the filters, as CSV (file, line, layer, then the columns)."""
    folder = _dataset_folder(wid)
    q = _rows_query(file, part, layer_min, layer_max, layers, f)
    columns = [c for c in (cols or "").split(",") if c]
    try:
        stream = dataset_rows.export(folder, q, columns)
        first = next(stream)  # a bad column or filter fails here, before the response starts
    except dataset_rows.RowsError as e:
        raise HTTPException(400, {"kind": "bad_query", "message": str(e)}) from e
    name = json.loads((folder / "source.json").read_text(encoding="utf-8"))["name"]
    safe = re.sub(r"[^\w.-]+", "_", name) or "dataset"

    def body():
        yield first
        yield from stream
    return StreamingResponse(body(), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{safe}_rows.csv"'})


# ---- a dataset's analysis (the Analysis view) and its report (the exports) ---------------------------------------------

@app.get("/api/workbooks/{wid}/quality")
def dataset_quality(wid: str):
    """The data quality of a dataset: completeness, each column's quality, the findings (sheetir/dataset_report.py).
    Computed once per state of the dataset (a few seconds for a part of 1.2 million rows), then read from quality.json."""
    return dataset_report.analyze(_dataset_folder(wid))


@app.get("/api/workbooks/{wid}/trend")
def dataset_trend(wid: str, column: str, exclude_zeros: bool = False):
    try:
        return dataset_report.trend(_dataset_folder(wid), column, exclude_zeros)
    except dataset_rows.RowsError as e:
        raise HTTPException(400, {"kind": "bad_query", "message": str(e)}) from e


@app.get("/api/workbooks/{wid}/compare")
def dataset_compare(wid: str, by: str, column: str, exclude_zeros: bool = False):
    try:
        return dataset_report.compare(_dataset_folder(wid), by, column, exclude_zeros)
    except dataset_rows.RowsError as e:
        raise HTTPException(400, {"kind": "bad_query", "message": str(e)}) from e


@app.get("/api/workbooks/{wid}/coverage")
def dataset_coverage(wid: str):
    return dataset_report.coverage(_dataset_folder(wid))


DATASET_REPORTS = {"data_quality_report.html": ("資料品質報告", "HTML", "text/html; charset=utf-8",
                                                dataset_report.to_html),
                   "data_quality_report.md": ("資料品質報告", "Markdown", "text/markdown; charset=utf-8",
                                              dataset_report.to_markdown)}


def _dataset_report(wid: str, lang: str) -> dict:
    """The report, with the dataset's versions and the corrections of them in the projects that hold it."""
    folder = _dataset_folder(wid)
    name = provenance.read(folder)["name"]
    entries = [e for e in provenance.catalog(data_dir()) if e["name"].lower() == name.lower()]
    versions = [{"version": e["version"], "id": e["id"], "made": e["first_uploaded"]}
                for e in sorted(entries, key=lambda e: e["version"])]
    ids = {e["id"] for e in entries}
    records = []
    for pid in sorted(projects.holders(data_dir(), wid)):
        for r in History(projects.folder(data_dir(), pid)).list():
            if r["kind"] in ("correction", "revert") and (r["workbook"] in ids or r.get("applied_as") in ids):
                records.append(r)
    records.sort(key=lambda r: r["created"] or "")
    return dataset_report.report(folder, lang, versions, records)


@app.get("/api/workbooks/{wid}/dictionary")
def get_dictionary(wid: str):
    return dictionary.current(_dataset_folder(wid))


@app.post("/api/workbooks/{wid}/dictionary/suggest")
def suggest_dictionary(wid: str, req: DictionaryRequest):
    """Read the columns' names, units and definitions from the project's documents, for the user to check before
    /dictionary applies them: the rules first; the language model when they leave columns out and one is set."""
    folder = _dataset_folder(wid)
    ncol = json.loads((folder / CATALOG_FILE).read_text(encoding="utf-8"))["stats"]["columns"]
    with _doc_errors():
        docs = [m for m in knowledge.listing(data_dir(), req.project) if not req.doc or m["id"] == req.doc]
        if not docs:
            raise HTTPException(404, "no document in this project to read the columns from")
        tried = []
        for m in docs:
            pages = knowledge.pages(data_dir(), req.project, m["id"])
            entries = [e for e in dictionary.from_pages(pages) if 1 <= e["index"] <= ncol]
            tried.append({"doc": {"id": m["id"], "name": m["name"]}, "pages": pages, "entries": entries})
    best = max(tried, key=lambda t: len(t["entries"]))
    method = "rules"
    llm = get_llm()
    if len(best["entries"]) < ncol and llm is not None:
        try:
            by_llm = dictionary.from_llm(llm, best["pages"], ncol)
        except Exception:  # noqa: BLE001 - the rules' reading still goes to the user
            log.exception("dictionary: the language model could not read the columns")
            by_llm = []
        if len(by_llm) > len(best["entries"]):
            best, method = {**best, "entries": by_llm}, "llm"
    return {"doc": best["doc"], "method": method, "columns": ncol, "entries": best["entries"],
            "problems": dictionary.check(best["entries"], ncol),
            "candidates": [{**t["doc"], "found": len(t["entries"])} for t in tried]}


@app.put("/api/workbooks/{wid}/dictionary")
def apply_dictionary(wid: str, req: DictionaryApply):
    """Name the dataset's columns as the user confirmed them; the card then gives the agent their units and
    definitions."""
    folder = _dataset_folder(wid)
    gc.collect()  # a project chat may still hold the database open
    dictionary.apply(folder, [e.model_dump() for e in req.entries], req.source)
    rec = provenance.read(folder)
    return {"id": wid, "name": rec["name"], "source": rec, **datasets.summary(folder)}


@app.delete("/api/workbooks/{wid}/dictionary")
def clear_dictionary(wid: str):
    folder = _dataset_folder(wid)
    gc.collect()
    dictionary.clear(folder)
    rec = provenance.read(folder)
    return {"id": wid, "name": rec["name"], "source": rec, **datasets.summary(folder)}


@app.delete("/api/datasets/{upload}")
def cancel_dataset(upload: str):
    shutil.rmtree(_stage(upload), ignore_errors=True)
    return {"cancelled": upload}


@app.post("/api/workbooks/sample")
def sample(project: str | None = None):
    with tempfile.TemporaryDirectory() as tmp:
        p = make_quotation(Path(tmp) / "quotation_sample.xlsx")
        return _in_project(_ingest(p.read_bytes(), p.name), project)


# ---- projects ---------------------------------------------------------------------------------------------------------

class ProjectName(BaseModel):
    name: str


class ProjectMember(BaseModel):
    workbook: str
    move_from: str | None = None  # the project the workbook leaves, for a move


@app.get("/api/projects")
def list_projects():
    """Every project with the ids of its workbooks; "default" first, holding every workbook no other project holds."""
    return projects.listing(data_dir(), _workbook_ids())


@app.post("/api/projects")
def create_project(req: ProjectName):
    with _project_errors():
        return projects.create(data_dir(), req.name)


@app.patch("/api/projects/{pid}")
def rename_project(pid: str, req: ProjectName):
    with _project_errors():
        return projects.rename(data_dir(), pid, req.name)


@app.delete("/api/projects/{pid}")
def delete_project(pid: str):
    """Remove a project; its files stay stored, in "default" when no other project holds them."""
    with _project_errors():
        projects.delete(data_dir(), pid)
    return {"deleted": pid}


@app.post("/api/projects/{pid}/workbooks")
def add_to_project(pid: str, req: ProjectMember):
    """Add a stored workbook (all its versions) to a project, or move it there from `move_from`."""
    _folder(req.workbook)
    wids = _versions_of(req.workbook)
    with _project_errors():
        for w in wids:
            projects.add(data_dir(), pid, w)
            if req.move_from and req.move_from != pid:
                projects.remove(data_dir(), req.move_from, w)
    return {"project": pid, "workbooks": wids}


@app.delete("/api/projects/{pid}/workbooks/{wid}")
def remove_from_project(pid: str, wid: str):
    """Take a workbook (all its versions) out of a project; the files stay stored."""
    _folder(wid)
    with _project_errors():
        for w in _versions_of(wid):
            projects.remove(data_dir(), pid, w)
    return {"project": pid, "removed": wid}


def _versions_of(wid: str) -> list[str]:
    """`wid` and the other stored versions of the same file (same name), which move between projects together."""
    entries = provenance.catalog(data_dir())
    name = next((e["name"].lower() for e in entries if e["id"] == wid), None)
    return [e["id"] for e in entries if e["name"].lower() == name] or [wid]


@app.get("/api/workbooks/{wid}/summary")
def summary(wid: str):
    folder = _folder(wid)
    if datasets.is_dataset(folder):  # rows, parts, layers and columns in place of sheets, formulas and issues
        rec = provenance.read(folder)
        return {"id": wid, "name": rec["name"], "source": rec, **datasets.summary(folder)}
    con = _connect(wid)
    meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
    counts = {
        name: con.execute(sql).fetchone()[0] for name, sql in {
            "cells": "SELECT COUNT(*) FROM cells",
            "formulas": "SELECT COUNT(*) FROM cells WHERE vtype='formula'",
            "groups": "SELECT COUNT(*) FROM formula_groups",
            "tables": "SELECT COUNT(*) FROM tables",
            "params": "SELECT COUNT(*) FROM params",
            "relations": "SELECT COUNT(*) FROM relations",
            "outputs": "SELECT COUNT(*) FROM cells WHERE role='output'",
            "inputs": "SELECT COUNT(*) FROM cells WHERE role='input'",
            "edges": "SELECT COUNT(*) FROM edges",
            "names": "SELECT COUNT(*) FROM names",
            "issues": "SELECT COUNT(*) FROM issues",
            "issues_high": "SELECT COUNT(*) FROM issues WHERE severity='high'",
        }.items()
    }
    sheets = _loads(meta.get("sheets")) or [r["sheet"] for r in _rows(con, "SELECT DISTINCT sheet FROM cells")]
    per_sheet = {r["sheet"]: r for r in _rows(
        con, "SELECT sheet, COUNT(*) AS cells, SUM(vtype='formula') AS formulas, MAX(row) AS max_row, "
             "MAX(col) AS max_col FROM cells GROUP BY sheet")}
    tables_per = dict(con.execute("SELECT sheet, COUNT(*) FROM tables GROUP BY sheet").fetchall())
    issues_per = {r["sheet"]: r for r in _rows(
        con, "SELECT c.sheet, COUNT(*) AS issues, SUM(i.severity='high') AS high FROM issues i "
             "JOIN cells c USING(cell_id) GROUP BY c.sheet")}
    sheet_stats = [{"sheet": n, "cells": per_sheet.get(n, {}).get("cells", 0),
                    "formulas": per_sheet.get(n, {}).get("formulas", 0) or 0,
                    "max_row": per_sheet.get(n, {}).get("max_row", 0), "max_col": per_sheet.get(n, {}).get("max_col", 0),
                    "tables": tables_per.get(n, 0), "issues": issues_per.get(n, {}).get("issues", 0),
                    "issues_high": issues_per.get(n, {}).get("high", 0) or 0} for n in sheets]
    return {
        "id": wid,
        "name": Path(meta["source"]).name,
        "sha256": meta["sha256"],
        "source": provenance.read(_db_path(wid).parent),
        "built_at": meta.get("built_at"),
        "sheetir_version": meta.get("sheetir_version"),
        "table_scorer": meta.get("table_scorer", "hand"),
        "stale": meta.get("ir_schema") != str(IR_SCHEMA),
        "status": meta.get("parse_status", "unverified"),
        "verification": _loads(meta.get("verification")),
        "load_warnings": _loads(meta.get("load_warnings")) or [],
        "user_tables": _loads(meta.get("user_tables")) or {},
        "sheets": sheets,
        "sheet_stats": sheet_stats,
        "counts": counts,
        "checks": _rows(con, "SELECT name, passed, severity, detail FROM checks"),
        "issues_by_kind": _rows(con, "SELECT kind, severity, COUNT(*) AS n FROM issues GROUP BY kind, severity "
                                     "ORDER BY CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, n DESC"),
        "catalog": _catalog_brief(_catalog(wid, build=False), _folder(wid)),
    }


@app.get("/api/workbooks/{wid}/catalog")
def catalog(wid: str):
    """The catalog the agent works from: build statistics, and each card in full (columns, units, sample rows,
    relations, source sheets, warnings). Built on first request when missing."""
    h = _catalog(wid)
    if h is None:
        return _catalog_brief(None, _folder(wid))
    return {**_catalog_brief(h, _folder(wid)), "cards": [c.model_dump(mode="json") for c in h.cards],
            "families": [f.model_dump() for f in h.families], "relations": [r.model_dump() for r in h.relations]}


@app.post("/api/workbooks/{wid}/catalog/rebuild")
def rebuild_catalog(wid: str):
    folder = _folder(wid)
    if datasets.is_dataset(folder):
        datasets.write_catalog(folder, provenance.read(folder)["name"])
        return _catalog_brief(_catalog(wid, build=False), folder)
    if (folder / CATALOG_ERROR).exists():
        (folder / CATALOG_ERROR).unlink()
    h = _build_catalog(folder)
    return _catalog_brief(h, folder)


@app.get("/api/workbooks/{wid}/sheet")
def sheet(wid: str, name: str):
    """A sheet's cells, tables and parameters. A formula Excel saved no value for (the file was written by another
    program) has `computed`: the value SheetTwin computes for it (sheetir.issue_view.twin_values)."""
    con = _connect(wid)
    try:
        cells = _rows(con, "SELECT cell_id, row, col, a1, vtype, role, value, cached, formula, group_id, semantic, "
                           "number_format, table_id FROM cells WHERE sheet = ?", name)
        for c in cells:
            c["value"], c["cached"] = _loads(c["value"]), _loads(c["cached"])
        issues = _rows(con, "SELECT i.cell_id, i.kind, i.severity FROM issues i JOIN cells c USING(cell_id) "
                            "WHERE c.sheet = ?", name)
        tables = _rows(con, "SELECT * FROM tables WHERE sheet = ? ORDER BY table_id", name)
        for t in tables:
            t["fields"] = _rows(con, "SELECT col, header, name, unit, kind FROM fields WHERE table_id = ? "
                                     "ORDER BY col", t["table_id"])
        params = _rows(con, "SELECT p.cell_id, p.name, p.label, p.unit FROM params p JOIN cells c USING(cell_id) "
                            "WHERE c.sheet = ?", name)
        fmt = _sheet_format(con, name)
    finally:
        # closed now: left to the garbage collector (a connection and its statement cache reference each other, see
        # delete), ir.db stays open through the slow values below, and on Windows the next parse cannot replace it
        con.close()
    missing = [c for c in cells if c["vtype"] == "formula" and c["cached"] is None]
    if missing:
        computed = twin_values(_db_path(wid), provenance.source_file(_folder(wid)))
        for c in missing:
            if computed.get(c["cell_id"]) is not None:
                c["computed"] = computed[c["cell_id"]]
    return {"cells": cells, "issues": issues, "tables": tables, "params": params, "format": fmt}


def _sheet_format(con: sqlite3.Connection, sheet: str) -> dict | None:
    """How Excel draws the sheet (sheetir.formatting): its layout, the styles its cells use, each styled cell as
    [row, col, style id], and its merged ranges. None for a result parsed before SheetIR kept formatting."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'cell_styles'").fetchone():
        return None
    layout = con.execute("SELECT spec FROM sheet_layout WHERE sheet = ?", (sheet,)).fetchone()
    cells = con.execute("SELECT row, col, style_id FROM cell_styles WHERE sheet = ?", (sheet,)).fetchall()
    used = {s for _, _, s in cells}
    styles = {sid: json.loads(spec) for sid, spec in con.execute("SELECT style_id, spec FROM styles") if sid in used}
    merges = [ref for (ref,) in con.execute("SELECT ref FROM merges WHERE sheet = ?", (sheet,))]
    return {"layout": json.loads(layout[0]) if layout else {}, "styles": styles, "cells": [list(c) for c in cells],
            "merges": merges}


@app.get("/api/workbooks/{wid}/layout")
def layout(wid: str):
    """Compact per-sheet maps for the overview: [row, col, role, table_id, issue severity] per cell."""
    con = _connect(wid)
    sev = {r["cell_id"]: r["sev"] for r in _rows(
        con, "SELECT cell_id, MIN(CASE severity WHEN 'high' THEN 'high' WHEN 'medium' THEN 'medium' ELSE 'low' END) "
             "AS sev FROM issues WHERE cell_id IS NOT NULL GROUP BY cell_id")}
    out = {}
    for (name,) in con.execute("SELECT DISTINCT sheet FROM cells").fetchall():
        rows = con.execute("SELECT cell_id, row, col, role, table_id FROM cells WHERE sheet = ? LIMIT ?",
                           (name, MAX_LAYOUT_CELLS + 1)).fetchall()
        out[name] = {
            "cells": [[r[1], r[2], r[3], r[4], sev.get(r[0])] for r in rows[:MAX_LAYOUT_CELLS]],
            "truncated": len(rows) > MAX_LAYOUT_CELLS,
            "tables": _rows(con, "SELECT table_id, name, row_start, row_end, col_start, col_end, header_row, total_row "
                                 "FROM tables WHERE sheet = ?", name),
        }
    return out


@app.get("/api/workbooks/{wid}/db")
def download_db(wid: str):
    con = _connect(wid)
    name = Path(dict(con.execute("SELECT key, value FROM meta").fetchall())["source"]).stem
    con.close()
    return FileResponse(_db_path(wid), media_type="application/vnd.sqlite3", filename=f"{name}.{wid}.sheetir.db")


@app.get("/api/workbooks/{wid}/diff")
def diff(wid: str, against: str):
    """Cells added, removed or changed from result `against` (e.g. the previous version) to this one; for a dataset,
    the values that differ (a cell id is file!column-letter+row, sheetir/dataset_edits.py)."""
    if _is_dataset(wid):
        if not _is_dataset(against):
            raise HTTPException(400, "compare a dataset with another version of it")
        d = dataset_edits.diff(_folder(against), _folder(wid))
        cells = [{"cell_id": c["cell"], "change": "changed", "old": c["a"], "new": c["b"]} for c in d["cells"]]
        return {"counts": {"added": 0, "removed": 0, "changed": len(cells)}, "identical": not cells and not any(
                    d["files"].values()), "sheets_added": d["files"]["added"], "sheets_removed": d["files"]["removed"],
                "cells": cells, "truncated": d["truncated"]}
    return provenance.diff(_db_path(wid), _db_path(against))


@app.post("/api/workbooks/{wid}/rebuild")
def rebuild(wid: str):
    """Parse the stored copy again with the current SheetIR (after an upgrade)."""
    folder = _folder(wid)
    src = provenance.source_file(folder)
    if src is None:
        raise HTTPException(404, "the original workbook is no longer stored")
    failed = _parse(folder, src)
    if failed:
        return {"id": wid, "failed": True, "error": failed, "counts": None, "status": "failed"}
    db = folder / "ir.db"
    return {"id": wid, "failed": False, "counts": _db_counts(db), "status": provenance.db_meta(db).get("parse_status")}


@app.get("/api/workbooks/{wid}/fixes")
def fix_suggestions(wid: str):
    """For each formula SheetIR cannot follow fully: what it does today and, where possible, a replacement."""
    folder = _folder(wid)
    return fixes.suggest(_db_path(wid), provenance.source_file(folder))


class ApplyFixes(BaseModel):
    cells: list[str]
    by: str | None = None  # who, when users are not separated (recorded in the project history)


@app.post("/api/workbooks/{wid}/fixes/apply")
def apply_fixes(wid: str, req: ApplyFixes):
    """Write the suggested formulas of `cells` into a copy of the workbook and ingest it as its next version.
    The formulas are recomputed here, never taken from the request."""
    folder = _folder(wid)
    src = provenance.source_file(folder)
    if src is None:
        raise HTTPException(404, "the original workbook is no longer stored")
    s = fixes.suggest(_db_path(wid), src)
    if not s["can_apply"]:
        raise HTTPException(400, "only .xlsx / .xlsm files can be edited")
    usable = {f["cell"]: f["fix"] for f in s["fixes"] if f["fix"] and not f.get("blocked")}
    edits = {c: usable[c] for c in req.cells if c in usable}
    if not edits:
        raise HTTPException(400, "none of these cells has a fix that can be applied")
    data = fixes.apply(src, edits, _db_path(wid))
    res = _ingest(data, provenance.read(folder)["name"])
    projects.follow(data_dir(), wid, res["id"])
    record_edit(wid, res["id"], res["duplicate"], edits, "fix", req.by)
    return {**res, "applied": sorted(edits)}


@app.get("/api/workbooks/{wid}/resolve")
def resolve_issues(wid: str, cell: str | None = None):
    """Every issue with a recommended fix (cells to change and their new contents) and a plain-language explanation
    in each UI language (sheetir.explain), and the ignored issues."""
    db = _db_path(wid)
    src = provenance.source_file(_folder(wid))
    res = fixes.recommend(db, src, cell=cell)
    con = _connect(wid)
    try:
        explain.Explainer(con).annotate(res["issues"])
        # each issue drawn in place
        GridBuilder(con, twin_values(db, src)).annotate(res["issues"])
    finally:
        con.close()
    return res


class Preview(BaseModel):
    edits: dict[str, str]  # cell id -> contents as typed in Excel ("=..." formula, "" to clear)


@app.post("/api/workbooks/{wid}/preview")
def preview_edits(wid: str, req: Preview):
    """What the edits would change, computed by the Python twin before anything is written: each edited cell and every
    formula cell whose value changes, before and after, each named the way the sheet names it. A value before that
    neither Excel saved nor the twin can compute (=INDIRECT(...) in a file Excel never calculated) is computed by
    pycel from the stored file."""
    if not req.edits or len(req.edits) > MAX_EDITS:
        raise HTTPException(400, f"give 1 to {MAX_EDITS} cells to preview")
    src = provenance.source_file(_folder(wid))
    try:
        res = Engine.cached(_db_path(wid)).preview(req.edits, reference=lambda cells: reference_values(src, cells))
    except WhatIfError as e:
        raise HTTPException(400, str(e)) from e
    con = _connect(wid)
    try:
        gb = GridBuilder(con)
        for row in res["cells"]:
            row["caption"] = gb.caption(row["cell"])
            nf = con.execute("SELECT number_format FROM cells WHERE cell_id = ?", (row["cell"],)).fetchone()
            row["nf"] = nf[0] if nf else None
    finally:
        con.close()
    return res

@app.get("/api/workbooks/{wid}/issue-page")
def issue_page(wid: str, severity: Literal["high", "medium", "low"] | None = None,
               offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
    """List issues without calculating fixes. Row counts cover the entire workbook."""
    con = _connect(wid)
    try:
        condition = "cell_id IS NOT NULL"
        counts = dict(con.execute(f"SELECT severity, COUNT(*) FROM issues WHERE {condition} GROUP BY severity"))
        params = []
        if severity is not None:
            condition += " AND severity = ?"
            params.append(severity)
        issues = _rows(con, f"SELECT cell_id AS cell, kind, severity, detail FROM issues WHERE {condition} "
                       "ORDER BY CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, issue_id "
                       "LIMIT ? OFFSET ?", *params, limit, offset)
        explain.Explainer(con).annotate(issues)
        # Use Excel's cached values in list previews. Full twin values are loaded in the resolution dialog.
        GridBuilder(con).annotate(issues)
        has_ignored = con.execute("SELECT 1 FROM sqlite_master WHERE name = 'ignored_issues'").fetchone()
        ignored = _rows(con, "SELECT cell_id AS cell, kind, severity, detail, note, ignored_at AS at "
                        "FROM ignored_issues") if has_ignored else []
        return {"issues": issues, "ignored": ignored, "counts": counts}
    finally:
        con.close()


MAX_EDITS = 2000


class Edits(BaseModel):
    edits: dict[str, str]  # cell id -> contents as typed in Excel ("=..." formula, "" to clear)
    by: str | None = None  # who, when users are not separated (recorded in the project history)


@app.post("/api/workbooks/{wid}/edits")
def edit_cells(wid: str, req: Edits):
    """Write the user's contents into a copy of the workbook and ingest it as its next version."""
    folder = _folder(wid)
    src = provenance.source_file(folder)
    if src is None:
        raise HTTPException(404, "the original workbook is no longer stored")
    if src.suffix.lower() not in fixes.EDITABLE:
        raise HTTPException(400, "only .xlsx / .xlsm files can be edited")
    if not req.edits or len(req.edits) > MAX_EDITS:
        raise HTTPException(400, f"send between 1 and {MAX_EDITS} edits")
    try:
        data = fixes.apply(src, req.edits, _db_path(wid))
    except (ValueError, KeyError) as exc:
        raise HTTPException(400, str(exc)) from exc
    res = _ingest(data, provenance.read(folder)["name"])
    projects.follow(data_dir(), wid, res["id"])
    record_edit(wid, res["id"], res["duplicate"], req.edits, "edit", req.by)
    return {**res, "edited": sorted(req.edits)}


class IssueKey(BaseModel):
    cell: str
    kind: str
    detail: str
    note: str | None = None


@app.post("/api/workbooks/{wid}/ignored")
def ignore_issue(wid: str, req: IssueKey):
    """Mark an issue as intended: it is no longer reported, in this version and the ones after it."""
    folder = _folder(wid)
    con = _connect(wid)
    try:
        found = con.execute("SELECT 1 FROM issues WHERE cell_id = ? AND kind = ? AND detail = ?",
                            (req.cell, req.kind, req.detail)).fetchone()
    finally:
        con.close()
    if not found:
        raise HTTPException(404, "no such issue")
    if req.kind in NOT_UNDERSTOOD:
        raise HTTPException(400, "formulas SheetIR cannot follow cannot be ignored: fix them, or keep the partial status")
    items = [i for i in provenance.ignored(folder) if (i["cell"], i["kind"], i["detail"]) != (req.cell, req.kind, req.detail)]
    provenance.save_ignored(folder, [*items, {"cell": req.cell, "kind": req.kind, "detail": req.detail,
                                              "note": (req.note or "").strip() or None, "at": provenance.now()}])
    return rebuild(wid)


@app.post("/api/workbooks/{wid}/ignored/remove")
def unignore_issue(wid: str, req: IssueKey):
    """Report an ignored issue again."""
    folder = _folder(wid)
    items = provenance.ignored(folder)
    kept = [i for i in items if (i["cell"], i["kind"], i["detail"]) != (req.cell, req.kind, req.detail)]
    if len(kept) == len(items):
        raise HTTPException(404, "this issue is not ignored")
    provenance.save_ignored(folder, kept)
    return rebuild(wid)


class TableSpec(BaseModel):
    range: str
    header_rows: int = 1
    total: bool = False
    name: str | None = None


class SheetTables(BaseModel):
    tables: list[TableSpec]


def _check_tables(specs: list[TableSpec]) -> list[dict]:
    """Validate the user's tables on one sheet: well-formed ranges, a body row left, no overlaps."""
    from openpyxl.utils import range_boundaries
    boxes = []
    for i, t in enumerate(specs):
        try:
            c1, r1, c2, r2 = range_boundaries(t.range.replace("$", "").upper())
        except Exception:
            raise HTTPException(400, {"kind": "bad_range", "index": i, "message": f"not a cell range: {t.range}"})
        if None in (c1, r1, c2, r2):
            raise HTTPException(400, {"kind": "bad_range", "index": i, "message": f"not a cell range: {t.range}"})
        if t.header_rows < 0 or (r2 - r1 + 1) - t.header_rows - (1 if t.total else 0) < 1:
            raise HTTPException(400, {"kind": "too_small", "index": i, "message": f"{t.range} has no body row left"})
        for j, (d1, s1, d2, s2) in enumerate(boxes):
            if c1 <= d2 and d1 <= c2 and r1 <= s2 and s1 <= r2:
                raise HTTPException(400, {"kind": "overlap", "index": i, "other": j, "message": f"{t.range} overlaps {specs[j].range}"})
        boxes.append((c1, r1, c2, r2))
    return [{"range": t.range.replace("$", "").upper(), "header_rows": t.header_rows, "total": t.total,
             **({"name": t.name} if t.name else {})} for t in specs]


@app.get("/api/workbooks/{wid}/user-tables")
def get_user_tables(wid: str):
    """The tables the user defined, per sheet (sheets not listed use automatic detection); `inherited_from` names the
    version they were carried over from, when they were."""
    folder = _folder(wid)
    origin = provenance.tables_inherited_from(folder)
    return {"sheets": provenance.user_tables(folder), **({"inherited_from": origin} if origin else {})}


def _reparse_with(wid: str, sheets: dict) -> dict:
    folder = _folder(wid)
    before = provenance.user_tables(folder)
    provenance.save_user_tables(folder, sheets)
    src = provenance.source_file(folder)
    failed = _parse(folder, src) if src else {"kind": "parse_failed", "detail": "the original workbook is no longer stored"}
    if failed:
        provenance.save_user_tables(folder, before)  # keep the last corrections that parsed
        if src:
            _parse(folder, src)
        raise HTTPException(422, {"kind": failed["kind"], "message": failed["detail"]})
    db = folder / "ir.db"
    return {"id": wid, "sheets": sheets, "status": provenance.db_meta(db).get("parse_status"), "counts": _db_counts(db)}


@app.put("/api/workbooks/{wid}/user-tables/{sheet}")
def set_user_tables(wid: str, sheet: str, body: SheetTables):
    """Replace table detection on one sheet with the given tables (an empty list: no tables there), then re-parse."""
    sheets = json.loads(provenance.db_meta(_db_path(wid)).get("sheets") or "[]")
    if sheet not in sheets:
        raise HTTPException(404, {"kind": "unknown_sheet", "message": f"no sheet named {sheet}"})
    current = provenance.user_tables(_folder(wid))
    return _reparse_with(wid, {**current, sheet: _check_tables(body.tables)})


@app.delete("/api/workbooks/{wid}/user-tables/{sheet}")
def reset_user_tables(wid: str, sheet: str):
    """Go back to automatic table detection on one sheet, then re-parse."""
    current = provenance.user_tables(_folder(wid))
    current.pop(sheet, None)
    return _reparse_with(wid, current)


@app.delete("/api/workbooks/{wid}")
def delete(wid: str):
    """Remove the stored copy and its database (the user's original file is never touched)."""
    folder = _folder(wid)
    # Endpoints that read ir.db leave their sqlite3 connection to be freed by the garbage collector: a connection and
    # its statement cache reference each other, so it is not closed when the request ends. On Windows an open
    # connection keeps the file locked and unlink fails, so collect them first.
    gc.collect()
    shutil.rmtree(folder)  # a dataset keeps its files in raw/
    projects.forget(data_dir(), wid)
    return {"deleted": wid}


@app.get("/api/workbooks/{wid}/cell")
def cell(wid: str, id: str, depth: int = 6):
    con = _connect(wid)
    rows = _rows(con, "SELECT * FROM cells WHERE cell_id = ?", id)
    c = rows[0] if rows else {"cell_id": id, "role": "empty"}
    if rows:
        c["value"], c["cached"] = _loads(c["value"]), _loads(c["cached"])
    group = _rows(con, "SELECT group_id, axis, anchor, last, n_cells, r1c1 FROM formula_groups WHERE group_id = ?",
                  c.get("group_id"))
    trace = _rows(con, TRACE_SQL, id, max(1, min(depth, 30)))
    for t in trace:
        t["value"] = _loads(t["value"])
    return {
        "cell": c,
        "group": group[0] if group else None,
        "issues": _rows(con, "SELECT kind, severity, detail FROM issues WHERE cell_id = ?", id),
        "precedents": trace[1:],
        "dependents": _rows(con, "SELECT DISTINCT d.dst_cell AS cell_id, c.semantic FROM deps d "
                                 "LEFT JOIN cells c ON c.cell_id = d.dst_cell WHERE d.src_cell = ? "
                                 "ORDER BY c.sheet, c.col, c.row", id),
    }


MAX_CELL_NAMES = 200


@app.get("/api/workbooks/{wid}/cell-names")
def cell_names(wid: str, ids: str):
    """What some cells are, in words, for showing a cell id with a name a person recognises (chat answers name cells
    by id). `ids`: comma-separated cell ids, at most 200. For each one found: its parameter label (an input that was
    recognised as one), the header of its column and the table's name (a cell in a table), a text cell that names
    its row (the row's key, or the first text cell of the row in the table, or else the text just left of the cell),
    its semantic name, role and value."""
    want = [x.strip() for x in ids.split(",") if x.strip()][:MAX_CELL_NAMES]
    if not want:
        return {}
    con = _connect(wid)
    marks = ",".join("?" * len(want))
    rows = _rows(con, f"""
        SELECT c.cell_id, c.sheet, c.row, c.col, c.role, c.value, c.semantic, c.table_id,
               p.label AS param, f.header, t.name AS table_name, t.key_col, t.col_start, t.col_end
        FROM cells c
        LEFT JOIN params p ON p.cell_id = c.cell_id
        LEFT JOIN tables t ON t.table_id = c.table_id
        LEFT JOIN fields f ON f.table_id = c.table_id AND f.col = c.col
        WHERE c.cell_id IN ({marks})""", *want)

    def text_at(sheet, row, col):
        r = _rows(con, "SELECT value FROM cells WHERE sheet = ? AND row = ? AND col = ? AND vtype = 'text'", sheet, row, col)
        return _loads(r[0]["value"]) if r else None

    out = {}
    for r in rows:
        row_label = None
        if r["table_id"] is not None:
            if r["key_col"] is not None and r["key_col"] != r["col"]:
                row_label = text_at(r["sheet"], r["row"], r["key_col"])
            if row_label is None:
                first = _rows(con, "SELECT value FROM cells WHERE sheet = ? AND row = ? AND col BETWEEN ? AND ? "
                                   "AND col != ? AND vtype = 'text' ORDER BY col LIMIT 1",
                              r["sheet"], r["row"], r["col_start"], r["col_end"], r["col"])
                row_label = _loads(first[0]["value"]) if first else None
        elif not r["param"]:
            left = _rows(con, "SELECT value FROM cells WHERE sheet = ? AND row = ? AND col < ? AND vtype = 'text' "
                              "ORDER BY col DESC LIMIT 1", r["sheet"], r["row"], r["col"])
            row_label = _loads(left[0]["value"]) if left else None
        if isinstance(row_label, str):
            row_label = row_label.strip()  # line items are often indented with spaces
        out[r["cell_id"]] = {
            "param": r["param"], "header": r["header"], "table": r["table_name"], "row_label": row_label,
            "semantic": r["semantic"], "role": r["role"], "value": _loads(r["value"]),
        }
    return out


@app.get("/api/workbooks/{wid}/issues")
def issues(wid: str):
    con = _connect(wid)
    return _rows(con, "SELECT i.cell_id, i.kind, i.severity, i.detail, c.semantic, c.sheet FROM issues i "
                      "LEFT JOIN cells c USING(cell_id) ORDER BY CASE i.severity WHEN 'high' THEN 0 "
                      "WHEN 'medium' THEN 1 ELSE 2 END, i.kind, c.sheet, c.col, c.row")


@app.get("/api/workbooks/{wid}/model")
def model(wid: str):
    """Tables with fields, parameters, outputs and relations: the semantic view of the workbook."""
    con = _connect(wid)
    tables = _rows(con, "SELECT * FROM tables ORDER BY table_id")
    for t in tables:
        t["fields"] = _rows(con, "SELECT col, header, name, unit, kind, r1c1 FROM fields WHERE table_id = ? "
                                 "ORDER BY col", t["table_id"])
        t["n_rows"] = t["row_end"] - t["row_start"] + 1
    params = _rows(con, "SELECT p.cell_id, p.label, p.name, p.unit, p.domain, c.value FROM params p "
                        "JOIN cells c USING(cell_id) ORDER BY p.param_id")
    for p in params:
        p["value"], p["domain"] = _loads(p["value"]), _loads(p["domain"])
    outputs = _rows(con, "SELECT cell_id, semantic, formula FROM cells WHERE role='output' AND table_id IS NULL "
                         "ORDER BY sheet, row, col")
    groups = _rows(con, "SELECT group_id, sheet, axis, anchor, last, n_cells, r1c1 FROM formula_groups "
                        "ORDER BY n_cells DESC, group_id")
    # One row per lookup/aggregate pattern; MIN() makes SQLite take cell_id from the first relation.
    relations = _rows(con, "SELECT MIN(r.relation_id) AS first, r.cell_id, r.function, r.kind, r.match, r.value, "
                           "ft.name AS from_table, r.from_field, tt.name AS to_table, r.key_field, r.return_field, "
                           "r.key_range, r.return_range, COUNT(*) AS n_cells FROM relations r "
                           "LEFT JOIN tables ft ON ft.table_id = r.from_table "
                           "LEFT JOIN tables tt ON tt.table_id = r.to_table "
                           "GROUP BY r.group_id, r.function, r.kind, r.match, r.key_range, r.return_range "
                           "ORDER BY n_cells DESC, first")
    return {"tables": tables, "params": params, "outputs": outputs, "groups": groups, "relations": relations}


class SqlRequest(BaseModel):
    query: str


def _select_only(query: str) -> str:
    q = query.strip().rstrip(";")
    if not re.match(r"^(select|with)\b", q, re.I):
        raise HTTPException(400, "only SELECT / WITH queries are allowed")
    return q


@app.post("/api/workbooks/{wid}/sql/check")
def check_sql(wid: str, req: SqlRequest):
    """Compile the query without running it (EXPLAIN), for the editor's as-you-type error marks."""
    try:
        q = _select_only(req.query)
    except HTTPException as exc:
        return {"error": exc.detail}
    try:
        _connect(wid).execute("EXPLAIN " + q).fetchone()
    except sqlite3.Error as exc:
        return {"error": str(exc)}
    return {"error": None}


@app.post("/api/workbooks/{wid}/sql")
def run_sql(wid: str, req: SqlRequest):
    q = _select_only(req.query)
    con = _connect(wid)  # opened read-only, so writes fail even if they slip through
    try:
        cur = con.execute(q)
        cols = [d[0] for d in cur.description or []]
        rows = cur.fetchmany(MAX_SQL_ROWS + 1)
    except sqlite3.Error as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"columns": cols, "rows": [list(r) for r in rows[:MAX_SQL_ROWS]],
            "truncated": len(rows) > MAX_SQL_ROWS}


class ChatRequest(BaseModel):
    message: str
    lang: str = "zh"  # UI language (zh | en | vi), used when the question's own language cannot be told


@app.get("/api/me")
def me():
    """Who the data belongs to: the signed-in user when users are separated (users.py), else null (shared data)."""
    return {"user": users.current_user(), "separated": bool(users.header_name())}


@app.get("/api/llm")
def llm_status():
    """Whether chat answers come from a language model or from the built-in rules, and if not, why."""
    llm = get_llm()
    if llm is None:
        reason = _llm_settings_status()["reason"] or "no language model is configured"
        return {"enabled": False, "model": None, "endpoint": None, "reason": reason, "local": True}
    return {"enabled": True, "model": llm.model, "endpoint": llm.base_url, "reason": None,
            "local": is_local_url(llm.base_url)}


def _only_cells(con: sqlite3.Connection, message: str) -> bool:
    """The message is nothing but cell ids: the rule-based cell card (formula, group, issues, links) answers it."""
    cells = find_cells(con, message)
    rest = re.sub(r"(?:'[^']+'|[A-Za-z_][\w.]*)![$A-Za-z]+\$?\d+", "", message)
    return bool(cells) and not re.sub(r"[\s,，、;；?？.。]", "", rest)


ROUTE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["route"],
                "properties": {"route": {"type": "string", "enum": ["data", "what_if", "structure", "issues"]}}}
ROUTE_SYSTEM = """Classify a question about an Excel workbook.
- data: about the values in its tables: lookups, counts, totals, averages, comparisons, rankings, trends, periods,
  or a request to chart or visualize them.
- structure: what the workbook is or does, its sheets, columns, formulas, how a cell is calculated, parameters.
- what_if: what would happen to results if some values changed, how sensitive a result is to its inputs, or what
  value an input needs for a result to reach a target ("what if the rate were 3%", "what price gives a 20% margin").
  Also a request to change or correct the stored data ("change B3 to 120", "the rate should be 3%, fix it").
- issues: errors, risks, problems or warnings found in the workbook.
Return JSON {"route": ...}."""


STANDALONE_SYSTEM = """You prepare a follow-up question in a conversation about Excel workbooks for a system that reads
one question at a time. Rewrite the follow-up so it can be understood without the conversation: replace what it
refers to ("that", "it", "the second one", "the same for 2024", "cái đó", "那個") with what it means there. Keep the
user's language and wording otherwise, and keep cell addresses, names and numbers exactly as written. If the follow-up
already stands on its own, return it unchanged. Do not answer it.
Return JSON {"question": ...}."""
STANDALONE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["question"],
                     "properties": {"question": {"type": "string"}}}
FOLLOW_UP_TURNS = 3  # earlier questions and answers a follow-up is read against
_CELLS_ONLY = re.compile(r"\s*(?:(?:'[^']+'|[A-Za-z_][\w.]*)![$A-Za-z]+\$?\d+[\s,，、;；?？.。]*)+")


def _standalone(message: str, history: list[tuple[str, str, list[str]]], llm) -> str:
    """The question as it reads on its own: a follow-up ("and the cheapest?", "bỏ chiết khấu đó thì tổng là bao
    nhiêu?") gets what it refers to in the last turns written in by the language model, so routing, the agent and the
    project's documents all see the whole question. Unchanged without earlier turns or a model, for a message that is
    only cell ids (the cell card answers those), and when the model fails or returns something unusable."""
    if not history or llm is None or _CELLS_ONLY.fullmatch(message):
        return message
    convo = "\n".join(f"User: {q}\nSheetTwin: {a}" + (f"\n(cells: {', '.join(c[:8])})" if c else "")
                      for q, a, c in history)
    try:
        out = llm.json(STANDALONE_SYSTEM, f"Conversation so far:\n{convo}\n\nFollow-up: {message}",
                       STANDALONE_SCHEMA, "standalone")["question"]
    except Exception:  # noqa: BLE001 - the question as asked still gets an answer
        log.exception("could not read the follow-up against the conversation")
        return message
    out = " ".join(str(out or "").split())
    return out if out and len(out) <= 4 * len(message) + 400 else message


def _route(question: str, llm, h: CatalogHandle) -> str:
    titles = "; ".join(c.title for c in h.cards[:30])
    try:
        return llm.json(ROUTE_SYSTEM, f"Tables: {titles}\n\nQuestion: {question}", ROUTE_SCHEMA, "route")["route"]
    except Exception:  # noqa: BLE001 - the agent is the safer default for a question about data
        return "data"


def _whatif_tools(pid: str | None, wids: list[str], question: str) -> WhatIfTools | None:
    """The agent's what-if tools over the parsed workbooks `wids` (the one in view first), recording in the history
    of project `pid` (by default the first project that lists the first workbook, else "default")."""
    books = []
    for wid in dict.fromkeys(wids):
        db = data_dir() / wid / "ir.db"
        if _ID_RE.match(wid) and db.exists():
            books.append((wid, provenance.read(db.parent)["name"], db))
    if not books:
        return None
    if pid is None:
        pid = next(iter(projects.holders(data_dir(), books[0][0])), projects.DEFAULT)
    return WhatIfTools(books, History(projects.folder(data_dir(), pid)), history_who(None), question)


def _workbook_tools(wids: list[str]) -> WorkbookTools | None:
    """The agent's workbook environment over the parsed workbooks `wids` (the one in view first): their cells,
    formulas, traces and issues, and a sandbox. None when the setting is off or none of them is a parsed workbook."""
    if not get_settings().agent.environment:
        return None
    books = []
    for wid in dict.fromkeys(wids):
        db = data_dir() / wid / "ir.db"
        if _ID_RE.match(wid) and db.exists():
            books.append((wid, provenance.read(db.parent)["name"], db))
    return WorkbookTools(books) if books else None


def _dataset_tools(pid: str | None, catalog, question: str):
    """The tools to correct the values of the datasets in `catalog` (agent/dataset_tools.py), recording in the history
    of project `pid` (by default the first project that holds the first dataset); None when it holds no dataset."""
    from ..agent.dataset_tools import DatasetTools
    found = []
    for c in catalog.cards:
        if not datasets.is_dataset_card(c):
            continue
        wid = next((s.get("workbook_id") for s in c.sources if s.get("workbook_id")), None) \
            or getattr(getattr(catalog, "folder", None), "name", None)
        if not wid or not _ID_RE.match(wid) or not datasets.is_dataset(data_dir() / wid):
            continue
        found.append((wid, provenance.read(data_dir() / wid)["name"], data_dir() / wid, c))
    if not found:
        return None
    if pid is None:
        pid = next(iter(projects.holders(data_dir(), found[0][0])), projects.DEFAULT)
    return DatasetTools(found, History(projects.folder(data_dir(), pid)), history_who(None), question)


def _agent_reply(question: str, catalog, llm, lang: str, on_step, context: str = "", whatif=None,
                 edits=None, workbook=None) -> dict:
    r = agent_answer(question, catalog, llm, lang=lang, on_step=on_step, context=context, whatif=whatif, edits=edits,
                     workbook=workbook)
    last_sql = next((x["sql"] for x in reversed(r.results) if x.get("sql")), None)
    records = (whatif.records if whatif is not None else []) + (edits.records if edits is not None else [])
    return jsonable({"records": records,
        "reply": r.answer, "cells": [], "source": "agent", "model": r.model, "route": "data", "sql": last_sql,
        "grounded": r.grounded, "ungrounded": r.ungrounded, "steps": [s.model_dump() for s in r.steps],
        "results": [{**x, "rows": x["rows"][:50]} for x in r.results], "chart": r.chart,
        "provenance": r.provenance, "method": r.method, "stopped": r.stopped, "seconds": r.seconds})


def _chat(wid: str, req: ChatRequest, on_step=None, route: str | None = None, context: str = "",
          pid: str | None = None) -> dict:
    """Bare cell ids get the rule-based cell card; with no model, the rules answer. With a model, the agent answers
    (sheetir.agent): over the catalog's tables and, with agent.environment on, over the workbook itself (cells,
    formulas, traces, issues, a sandbox), so questions about structure and issues go to it too. Those fall back to
    the IR-grounded Q&A (sheetir.understand.ask) when the agent cannot finish, or the setting is off. If the model
    path fails, the rules answer and `fallback` says why. `route`: the question's route when the caller already
    knows it."""
    if _is_dataset(wid):
        return _dataset_chat(wid, req, on_step, context, pid)
    con = _connect(wid)
    llm = get_llm()
    if llm is None or _only_cells(con, req.message):
        return {**answer(con, req.message, req.lang), "source": "rules"}
    try:
        h = _catalog(wid)
        if route is None:
            route = _route(req.message, llm, h) if h is not None and h.cards else "ir"
        env = _workbook_tools([wid])
        if h is not None and h.cards and (route in ("data", "what_if") or (
                env is not None and route in ("structure", "issues"))):
            reply = _agent_reply(req.message, h, llm, req.lang, on_step, context,
                                 _whatif_tools(pid, [wid], req.message), workbook=env)
            if route in ("data", "what_if") or not reply.get("stopped"):
                return reply
            # the agent could not finish a question about structure or issues: the one-shot answer from the IR
        r = ask(con, req.message, llm, req.lang, project_context=context)
    except Exception as e:  # any failure of the model path: the user still gets an answer, and the reason
        log.exception("LLM chat failed; answering with the rules")
        return {**answer(_connect(wid), req.message, req.lang), "source": "rules",
                "fallback": f"{type(e).__name__}: {e}"[:300]}
    # cell ids as code, which the chat UI makes clickable (the rule-based replies write them that way too)
    known = set(r["cells"])
    reply = re.sub(r"`[^`]*`|((?:'[^']+'|[A-Za-z_][\w.]*)![A-Z]{1,3}\d+)",
                   lambda m: f"`{m[1]}`" if m[1] in known else m[0], r["reply"])
    return {"reply": reply, "cells": r["cells"], "source": "llm", "model": r["model"], "route": r["route"],
            "sql": r["sql"], "grounded": r["grounded"], "ungrounded": r["ungrounded"]}


DATASET_NEEDS_MODEL = {
    "zh": "資料集的問題要由語言模型查詢資料來回答，目前沒有設定模型。請在 .env 或 config/settings.yaml 設定模型後再問。",
    "en": "Questions about a dataset are answered by the language model querying its data, and no model is "
          "configured. Set one in .env or config/settings.yaml and ask again.",
    "vi": "Câu hỏi về bộ dữ liệu được trả lời bằng mô hình ngôn ngữ truy vấn dữ liệu, nhưng chưa cấu hình mô hình.",
}


def _dataset_chat(wid: str, req: ChatRequest, on_step=None, context: str = "", pid: str | None = None) -> dict:
    """A dataset has no IR for the rules or the structure Q&A: every question goes to the query agent."""
    llm = get_llm()
    if llm is None:
        return {"reply": DATASET_NEEDS_MODEL.get(req.lang, DATASET_NEEDS_MODEL["en"]), "cells": [], "source": "rules"}
    h = _catalog(wid, build=False)
    if h is None or not h.cards:
        raise HTTPException(409, {"kind": "no_catalog", "message": "the dataset has no catalog: rebuild it"})
    return _agent_reply(req.message, h, llm, req.lang, on_step, context, edits=_dataset_tools(pid, h, req.message))


@app.post("/api/workbooks/{wid}/chat")
def chat(wid: str, req: ChatRequest):
    """One answer (see _chat). /chat/stream gives the same answer with the agent's steps as they happen."""
    return _chat(wid, req)


@app.post("/api/workbooks/{wid}/chat/stream")
def chat_stream(wid: str, req: ChatRequest):
    """Server-sent events: `step` for each agent step ({n, thought, tool, args, result, seconds}) as it finishes,
    then `final` with the body /chat returns (or `error`)."""
    _connect(wid).close()  # 404 before the stream starts
    return _sse(lambda on_step: _chat(wid, req, on_step=on_step))


class ProjectChatRequest(ChatRequest):
    workbook: str | None = None  # the workbook the user is looking at: cell ids and structure questions are about it
    thread: str | None = None  # the conversation (chats.py): the question is read against it and kept in it


def _project_members(pid: str) -> list[tuple[str, str, CatalogHandle]]:
    """The parsed workbooks of a project that have a catalog, the latest version of each file only, as
    (id, file name, catalog)."""
    with _project_errors():
        wids = set(projects.workbooks_of(data_dir(), pid, _workbook_ids()))
    out, names = [], set()
    for e in provenance.catalog(data_dir()):  # most recently uploaded first
        if e["id"] not in wids or e["status"] == "failed" or e["name"].lower() in names:
            continue
        h = _catalog(e["id"])
        if h is not None and h.cards:
            names.add(e["name"].lower())
            out.append((e["id"], e["name"], h))
    return out


def _project_chat(pid: str, req: ProjectChatRequest, on_step=None,
                  history: list[tuple[str, str, list[str]]] | None = None) -> dict:
    """Questions about the data go to one agent over the tables of every workbook in the project, so it can compare
    and join them; everything else (bare cell ids, structure, issues, or no model) is answered about the workbook the
    user is looking at, as /workbooks/{id}/chat does. The language model gets the project's instructions and documents
    with the question; `knowledge` in the reply lists the documents it was given. With `history` (the conversation's
    last turns) a follow-up is first written out as a whole question (_standalone); `asked_as` in the reply says how
    it was read."""
    question = req.message
    asked = _standalone(question, history or [], get_llm())
    if asked != question:
        req = req.model_copy(update={"message": asked})
    context, used = knowledge.context_for(data_dir(), pid, req.message, get_llm())
    res = _project_answer(pid, req, on_step, context)
    if used and res.get("source") in ("llm", "agent"):  # the rules read none of it
        res["knowledge"] = used
    if asked != question:
        res["asked_as"] = asked
    with _project_errors():
        noted = projects.instructions(data_dir(), pid)
    terms = [t for t in memory.find_terms(question) if not memory.known(noted, t["term"])]
    if terms:  # offered to the user, who decides (POST /memory); nothing is stored yet
        res["memory"] = terms
    return res


def _project_answer(pid: str, req: ProjectChatRequest, on_step, context: str) -> dict:
    members = _project_members(pid)
    focus = req.workbook if req.workbook and _ID_RE.match(req.workbook) and (
        (data_dir() / req.workbook / "ir.db").exists() or _is_dataset(req.workbook)) \
        else (members[0][0] if members else None)
    llm = get_llm()
    if (focus is not None and _is_dataset(focus)) or (members and all(_is_dataset(m[0]) for m in members)):
        # looking at a dataset, or only datasets here: no IR to route to, the agent answers (over every file)
        if llm is None or len(members) <= 1:
            target = focus or members[0][0]
            return {**_chat(target, req, on_step, context=context, pid=pid), "workbook": target}
        cat = ProjectCatalog(members)
        return _agent_reply(req.message, cat, llm, req.lang, on_step, context,
                            _whatif_tools(pid, [m[0] for m in members], req.message),
                            _dataset_tools(pid, cat, req.message))
    if len(members) <= 1 or llm is None:
        if focus is None:
            raise HTTPException(400, "this project has no parsed workbook to answer from")
        return {**_chat(focus, req, on_step, context=context, pid=pid), "workbook": focus}
    if focus is not None:
        con = _connect(focus)
        try:
            if _only_cells(con, req.message):
                return {**_chat(focus, req, on_step), "workbook": focus}
        finally:
            con.close()
    cat = ProjectCatalog(members)
    try:
        route = _route(req.message, llm, cat)
        if route in ("data", "what_if") or focus is None:
            wids = ([focus] if focus else []) + [m[0] for m in members]
            return _agent_reply(req.message, cat, llm, req.lang, on_step, context, _whatif_tools(pid, wids, req.message),
                                _dataset_tools(pid, cat, req.message), workbook=_workbook_tools(wids))
    except Exception as e:  # noqa: BLE001 - as in _chat: the file in view still gets an answer, and the reason
        log.exception("project agent failed; answering about the workbook in view")
        if focus is None:
            raise
        return {**_chat(focus, req, on_step, route="ir", context=context), "workbook": focus,
                "fallback": f"{type(e).__name__}: {e}"[:300]}
    return {**_chat(focus, req, on_step, route=route, context=context, pid=pid), "workbook": focus}


# ---- project knowledge: instructions and documents --------------------------------------------------------------------

class _doc_errors(_project_errors):
    def __exit__(self, kind, exc, tb):
        if isinstance(exc, knowledge.DocError):
            raise HTTPException(exc.status, {"kind": exc.kind, "message": str(exc)}) from exc
        return super().__exit__(kind, exc, tb)


class Instructions(BaseModel):
    instructions: str


@app.get("/api/projects/{pid}/knowledge")
def project_knowledge(pid: str):
    """The project's instructions and documents (without their text)."""
    with _doc_errors():
        return {"instructions": projects.instructions(data_dir(), pid), "docs": knowledge.listing(data_dir(), pid),
                "limits": {"instructions": knowledge.MAX_INSTRUCTIONS, "doc_bytes": knowledge.MAX_DOC_BYTES,
                           "suffixes": list(knowledge.DOC_SUFFIXES)}}


@app.put("/api/projects/{pid}/instructions")
def set_project_instructions(pid: str, req: Instructions):
    with _doc_errors():
        return {"instructions": projects.set_instructions(data_dir(), pid, req.instructions, knowledge.MAX_INSTRUCTIONS)}


class MemoryItem(BaseModel):
    term: str
    meaning: str


@app.post("/api/projects/{pid}/memory")
def remember_term(pid: str, req: MemoryItem):
    """Keep a term the user defined in chat (as offered in a reply's `memory`): added to the project's instructions,
    under "Terms learned from chat", so every later question in the project is read with it."""
    term, meaning = req.term.strip(), req.meaning.strip()
    if not term or not meaning or len(term) > 40 or len(meaning) > 200:
        raise HTTPException(400, "give a term (up to 40 characters) and its meaning (up to 200)")
    with _doc_errors():
        current = projects.instructions(data_dir(), pid)
        text = memory.remember(current, term, meaning)
        if text != current.strip():
            text = projects.set_instructions(data_dir(), pid, text, knowledge.MAX_INSTRUCTIONS)
    return {"instructions": text, "term": term, "meaning": meaning}


@app.post("/api/projects/{pid}/docs")
def add_project_doc(pid: str, file: UploadFile):
    """Add a .md, .txt, .docx or .pdf document; its text is extracted now. The same document added again is kept once."""
    with _doc_errors():
        return knowledge.add(data_dir(), pid, file.filename, file.file.read())


@app.get("/api/projects/{pid}/docs/{doc_id}/text")
def project_doc_text(pid: str, doc_id: str):
    """The text extracted from a document, as the language model reads it."""
    with _doc_errors():
        return {"text": knowledge.text(data_dir(), pid, doc_id)}


DOC_TYPES = {".pdf": "application/pdf", ".md": "text/markdown; charset=utf-8", ".markdown": "text/markdown; charset=utf-8",
             ".txt": "text/plain; charset=utf-8",
             ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


@app.get("/api/projects/{pid}/docs/{doc_id}/file")
def project_doc_file(pid: str, doc_id: str):
    """The document as it was added, shown inline: the chat opens a PDF at a cited page with #page=N."""
    with _doc_errors():
        p, meta = knowledge.file(data_dir(), pid, doc_id)
    return FileResponse(p, media_type=DOC_TYPES.get(p.suffix.lower(), "application/octet-stream"),
                        headers={"Content-Disposition": f"inline; filename*=UTF-8''{quote(meta['name'])}"})


@app.delete("/api/projects/{pid}/docs/{doc_id}")
def remove_project_doc(pid: str, doc_id: str):
    with _doc_errors():
        knowledge.remove(data_dir(), pid, doc_id)
    return {"deleted": doc_id}


@app.post("/api/projects/{pid}/chat/stream")
def project_chat_stream(pid: str, req: ProjectChatRequest):
    """As /workbooks/{id}/chat/stream, over a whole project (see _project_chat). With `thread`, the question is read
    against that conversation's last turns, and the question and its answer are kept in it: the final event then has
    `thread` and `turn` ({"user", "assistant"}: the two messages as stored). A question whose answer failed is not
    kept (it can be asked again)."""
    store = _chats(pid)  # 404 for an unknown project, before the stream starts
    history = None
    if req.thread:
        with _chat_errors():
            history = store.turns(req.thread, FOLLOW_UP_TURNS)  # 404 for an unknown conversation

    def run(on_step):
        res = _project_chat(pid, req, on_step=on_step, history=history)
        if req.thread:
            turn = store.add_turn(req.thread, req.message, jsonable(res), req.workbook, _answer_files(res, req.workbook))
            res = {**res, "thread": req.thread, "turn": turn}
        return res

    def then(res):  # once the answer is out: the conversation's name, when the model can give a better one
        title = _name_thread(store, req.thread, req.message, res) if req.thread else None
        return [("title", {"thread": req.thread, "title": title})] if title else []
    return _sse(run, then)


TITLE_SYSTEM = """Name a conversation about Excel workbooks for a list of conversations. Write 2 to 6 words saying
what it is about: the figure, table, check or file it concerns, using the names and terms it uses. Write it in the
language of the user's question, as a short phrase rather than a question, with no quotes and no full stop.
Return JSON {"title": ...}."""
TITLE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["title"],
                "properties": {"title": {"type": "string"}}}


def _name_thread(store: Chats, tid: str, question: str, res: dict) -> str | None:
    """The name the language model gives a conversation after an answer, while it still has the name made from its
    first question (never once the user renamed it, nor again once the model named it); None without a model."""
    llm = get_llm()
    if llm is None or not store.needs_name(tid):
        return None
    files = ", ".join(f["name"] for f in (res.get("turn") or {}).get("assistant", {}).get("files", []))
    question = res.get("asked_as") or question  # a follow-up, as it reads on its own
    prompt = f"Question: {question}\nAnswer: {str(res.get('reply') or '')[:600]}" + (f"\nFiles: {files}" if files else "")
    try:
        title = llm.json(TITLE_SYSTEM, prompt, TITLE_SCHEMA, "title")["title"]
    except Exception:  # noqa: BLE001 - the conversation keeps the name its first question gave it
        log.exception("could not name the conversation")
        return None
    return store.name(tid, title)


def _answer_files(res: dict, in_view: str | None) -> list[dict]:
    """The file versions an answer rests on, as {"id", "name", "version"}: those its sources come from (an answer of
    the project's agent can draw on several files), else the workbook it is about, else the one in view."""
    ids = list(dict.fromkeys(p["workbook_id"] for p in res.get("provenance") or [] if p.get("workbook_id")))
    if not ids:
        ids = [w for w in [res.get("workbook") or in_view] if w]
    if not ids:
        return []
    known = {e["id"]: e for e in provenance.catalog(data_dir())}
    return [{"id": i, "name": known[i]["name"], "version": known[i]["version"]} for i in ids if i in known]


# ---- conversations (chats.py) -------------------------------------------------------------------------------------

class _chat_errors(_project_errors):
    def __exit__(self, kind, exc, tb):
        if isinstance(exc, ChatError):
            raise HTTPException(exc.status, str(exc)) from exc
        return super().__exit__(kind, exc, tb)


def _chats(pid: str) -> Chats:
    data = data_dir()
    with _project_errors():
        projects.workbooks_of(data, pid, set())  # 404 for an unknown project
        return Chats(projects.folder(data, pid))


class NewChat(BaseModel):
    title: str | None = None
    messages: list[dict] | None = None  # a conversation kept in the browser before conversations moved here


class ChatTitle(BaseModel):
    title: str


@app.get("/api/projects/{pid}/chats")
def list_chats(pid: str):
    """The project's conversations, the one written to last first: id, title, created, updated, count (messages)."""
    return {"threads": _chats(pid).threads()}


@app.post("/api/projects/{pid}/chats")
def create_chat(pid: str, req: NewChat | None = None):
    """Start a conversation, or bring one over from the browser (`messages`, as the chat kept them)."""
    req = req or NewChat()
    return _chats(pid).create(req.title, req.messages)


@app.get("/api/projects/{pid}/chats/{tid}")
def get_chat(pid: str, tid: str):
    with _chat_errors():
        return _chats(pid).get(tid)


@app.patch("/api/projects/{pid}/chats/{tid}")
def rename_chat(pid: str, tid: str, req: ChatTitle):
    with _chat_errors():
        return _chats(pid).rename(tid, req.title)


@app.delete("/api/projects/{pid}/chats/{tid}")
def delete_chat(pid: str, tid: str):
    with _chat_errors():
        _chats(pid).delete(tid)
    return {"deleted": tid}


def _sse(run, then=None) -> StreamingResponse:
    """Run `run(on_step)` in a thread and stream its steps, then its result, as server-sent events. `then(result)`,
    run once the result is out, returns more events [(kind, data)]: work the answer need not wait for."""
    events: queue.Queue = queue.Queue()

    def work():
        try:
            res = run(lambda s: events.put(("step", s.model_dump())))
            events.put(("final", res))
        except Exception as e:  # noqa: BLE001
            events.put(("error", {"error": f"{type(e).__name__}: {e}"[:300]}))
            res = None
        try:
            for event in (then(res) if then is not None and res is not None else []):
                events.put(event)
        except Exception:  # noqa: BLE001 - the answer is out already
            log.exception("work after the answer failed")
        finally:
            events.put(None)

    # A plain thread starts with an empty context: carry this request's (its user, users.py) into it.
    threading.Thread(target=contextvars.copy_context().run, args=(work,), daemon=True).start()

    def stream():
        while True:
            item = events.get()
            if item is None:
                return
            kind, data = item
            yield f"event: {kind}\ndata: {json.dumps(jsonable(data), ensure_ascii=False, default=str)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/workbooks/{wid}/graph/outputs")
def graph_outputs(wid: str, sheet: str | None = None,
                  offset: int = Query(0, ge=0), limit: int = Query(24, ge=1, le=100)):
    con = _connect(wid)
    try:
        return graph.outputs(con, sheet, offset, limit)
    finally:
        con.close()


@app.get("/api/workbooks/{wid}/graph/upstream")
def graph_upstream(wid: str, cell: str, source_sheet: str | None = None, field_id: int | None = None,
                   offset: int = Query(0, ge=0), limit: int = Query(24, ge=1, le=100)):
    con = _connect(wid)
    try:
        result = graph.upstream(con, cell, offset, limit, source_sheet, field_id)
        if result is None:
            found = find_cells(con, cell)
            if found and found[0] != cell:
                result = graph.upstream(con, found[0], offset, limit, source_sheet, field_id)
        if result is None:
            raise HTTPException(404, f"Cell not found: {cell}")
        return result
    finally:
        con.close()


@app.get("/api/workbooks/{wid}/graph")
def dependency_graph(wid: str, cell: str | None = None, up: int = 3, down: int = 2, sheet: str | None = None):
    """Block-level overview, or the neighbourhood of one cell when `cell` is given."""
    con = _connect(wid)
    try:
        if not cell:
            return graph.overview(con, sheet)
        found = find_cells(con, cell)
        if not found:
            raise HTTPException(400, f"expected a sheet-qualified cell like Quote!J13, got {cell!r}")
        return graph.focus(con, found[0], max(0, min(up, 10)), max(0, min(down, 10)))
    finally:
        con.close()


@app.get("/api/workbooks/{wid}/charts")
def chart_data(wid: str):
    """Structure/audit statistics and table rows for the charts view."""
    con = _connect(wid)
    try:
        return charts(con)
    finally:
        con.close()


class TwinRequest(BaseModel):
    scenarios: int = 10
    seed: int = 0
    v2: bool = True


@app.get("/api/workbooks/{wid}/twin")
def get_twin(wid: str):
    """The Python twin's last check (translation coverage, V1 vs Excel, V2 vs pycel, per-group results), or
    {"status": "not_run"} if it was never checked."""
    return stored_twin(_db_path(wid)) or {"status": "not_run"}


@app.post("/api/workbooks/{wid}/twin")
def run_twin(wid: str, req: TwinRequest | None = None):
    """Translate the workbook's formulas to Python and verify them; the result is kept in ir.db, and the twin as
    twin.py next to it (downloadable from the exports)."""
    req = req or TwinRequest()
    db = _db_path(wid)
    src = provenance.source_file(db.parent)
    check_twin(db, src, v2=req.v2, scenarios=max(0, min(req.scenarios, 100)), seed=req.seed)
    (db.parent / "twin.py").write_text(export_module(db), encoding="utf-8")
    return stored_twin(db)


# Files derived from the workbook. CSV/JSON exports are generated on request from ir.db.
EXPORTS = {
    "ir.db": ("SheetIR 資料庫", "SQLite", "application/vnd.sqlite3"),
    "model.json": ("語意模型", "JSON", "application/json"),
    "cells.csv": ("儲存格清單", "CSV", "text/csv"),
    "issues.csv": ("問題清單", "CSV", "text/csv"),
    "formula_groups.csv": ("公式群組", "CSV", "text/csv"),
    "audit_report.html": ("稽核報告", "HTML", "text/html; charset=utf-8"),
    "audit_report.md": ("稽核報告", "Markdown", "text/markdown; charset=utf-8"),
}
REPORTS = {"audit_report.html": to_html, "audit_report.md": to_markdown}
CSV_SQL = {
    "cells.csv": "SELECT cell_id, sheet, a1, vtype, role, semantic, value, cached, formula, r1c1, group_id "
                 "FROM cells ORDER BY sheet, row, col",
    "issues.csv": "SELECT cell_id, group_id, kind, severity, detail FROM issues ORDER BY issue_id",
    "formula_groups.csv": "SELECT group_id, sheet, axis, anchor, last, n_cells, r1c1 FROM formula_groups "
                          "ORDER BY group_id",
}


def _export_bytes(wid: str, name: str, lang: str = "zh") -> bytes:
    if name in REPORTS:
        return REPORTS[name](audit_report(_connect(wid), lang)).encode("utf-8")
    if name == "model.json":
        return json.dumps(model(wid), ensure_ascii=False, indent=2, default=str).encode("utf-8")
    con = _connect(wid)
    cur = con.execute(CSV_SQL[name])
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([d[0] for d in cur.description])
    w.writerows(cur.fetchall())
    return ("﻿" + buf.getvalue()).encode("utf-8")  # BOM so Excel opens UTF-8 correctly


@app.get("/api/workbooks/{wid}/exports")
def list_exports(wid: str, lang: str = "zh"):
    if _is_dataset(wid):  # a dataset's report: the analysis view's findings, to download
        r = _dataset_report(wid, lang)
        return [{"name": n, "label": label, "format": fmt, "size": len(render(r).encode("utf-8")), "source": False}
                for n, (label, fmt, _, render) in DATASET_REPORTS.items()]
    db = _db_path(wid)
    out = [{"name": src.name, "label": "原始活頁簿", "format": src.suffix[1:].upper(), "size": src.stat().st_size,
            "source": True} for src in db.parent.iterdir() if src.suffix.lower() in SUFFIXES]
    for name, (label, fmt, _) in EXPORTS.items():
        size = db.stat().st_size if name == "ir.db" else len(_export_bytes(wid, name, lang))
        out.append({"name": name, "label": label, "format": fmt, "size": size, "source": False})
    twin = db.parent / "twin.py"
    if twin.exists() and twin.stat().st_mtime >= db.stat().st_mtime - 1:  # written by the last twin check
        out.append({"name": "twin.py", "label": "Python 分身", "format": "Python", "size": twin.stat().st_size,
                    "source": False})
    return out


@app.get("/api/workbooks/{wid}/exports/{name}")
def download_export(wid: str, name: str, lang: str = "zh", inline: bool = False):
    """One converted file. Reports are written in `lang` (zh | en); with `inline`, a report opens in the browser
    instead of downloading (the HTML report can then be printed or saved as PDF)."""
    if _is_dataset(wid):
        if name not in DATASET_REPORTS:
            raise HTTPException(404, "no such export")
        label, fmt, media, render = DATASET_REPORTS[name]
        stem = re.sub(r"[^\w.-]+", "_", provenance.read(_folder(wid))["name"]) or "dataset"
        filename = f"{stem}.{wid}.{name.replace('.html', '.en.html').replace('.md', '.en.md') if lang == 'en' else name}"
        disposition = "inline" if inline else "attachment"
        return Response(render(_dataset_report(wid, lang)).encode("utf-8"), media_type=media,
                        headers={"Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(filename)}"})
    db = _db_path(wid)
    stem = Path(dict(_connect(wid).execute("SELECT key, value FROM meta").fetchall())["source"]).stem
    if name == "ir.db":
        return FileResponse(db, media_type=EXPORTS[name][2], filename=f"{stem}.{wid}.sheetir.db")
    if name == "twin.py":
        if not (db.parent / "twin.py").exists():
            raise HTTPException(404, "the twin has not been built yet: POST /api/workbooks/{id}/twin")
        return FileResponse(db.parent / "twin.py", media_type="text/x-python; charset=utf-8",
                            filename=f"{stem}.{wid}.twin.py")
    if name in EXPORTS:
        filename = f"{stem}.{wid}.{name}"
        if name in REPORTS and lang == "en":
            filename = filename.replace("audit_report", "audit_report.en")
        disposition = "inline" if inline and name in REPORTS else "attachment"
        return Response(_export_bytes(wid, name, lang), media_type=EXPORTS[name][2],
                        headers={"Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(filename)}"})
    src = db.parent / Path(name).name
    if src.suffix.lower() in SUFFIXES and src.is_file():
        return FileResponse(src, filename=src.name)
    raise HTTPException(404, "no such export")


# The twin compute engine and the project history (what-if, sensitivity, goal seek, corrections): history_api.py.
app.include_router(history_router)

# Registered last so the API routes above take precedence over the static mount.
if (CHAT_UI / "index.html").exists():
    app.mount("/", StaticFiles(directory=CHAT_UI, html=True), name="chat-ui")
else:
    app.add_api_route("/", legacy, response_class=HTMLResponse, include_in_schema=False)
