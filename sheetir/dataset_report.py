"""Data quality of a dataset (sheetir.dataset): what the UI's analysis view shows and what its report says.

Everything is read from the dataset's table by fixed queries and rules; no language model is involved, so the same
files always give the same analysis and the same report.

    analyze(folder) -> dict           completeness, each column's quality, findings, the columns to compare by
    trend(folder, column)             per (part, layer): rows, average, lowest, highest
    compare(folder, by, column)       per value of a column with few values (a laser power of 100 or 195 W)
    coverage(folder)                  per layer and column group: the share of rows with a value
    report(folder, lang, versions, records) -> dict;  to_markdown(r);  to_html(r)

A finding is a rule's result, with the rows it is about when a reader should look at them (file and line, as the data
browser shows them, sheetir.dataset_rows):
    empty_layers   a column has no value in whole layers          zeros      0 stands for "nothing measured"
    negative       values below 0 in a column otherwise never below 0 (a laser power of -14.6 W)
    outliers       a few values far outside the column's usual range (beyond 3 interquartile ranges from the quartiles,
                   under 1 % of its values; zeros that mean "nothing measured" left out)
    constant       a column holds one value only                 short_layers / missing_layers   completeness
"""

from __future__ import annotations

import datetime as dt
import html
import json
import re
from pathlib import Path

import duckdb

from . import dataset_rows
from .catalog.store import CATALOG_FILE, DB_FILE
from .dataset import TABLE, data_columns, load_dictionary

CACHE = "quality.json"
ANALYSIS_VERSION = 2
FENCE = 3.0            # outliers: beyond FENCE interquartile ranges from the quartiles
RARE = 1.0             # ... reported when they are rare (under RARE % of the values): more is a wide or many-peaked
                       # spread (a laser power commanded at 100 or 195 W), not values to look at one by one
SHORT = 0.5            # a layer with fewer rows than SHORT x the median layer is short
MAX_GROUP_VALUES = 8   # a column to compare by holds 2..MAX_GROUP_VALUES values
EXAMPLES = 3


def _con(folder: Path):
    return duckdb.connect(str(folder / DB_FILE), read_only=True)


def _q(c: str) -> str:
    return '"' + c.replace('"', '""') + '"'


def _catalog(folder: Path) -> dict:
    return json.loads((folder / CATALOG_FILE).read_text(encoding="utf-8"))


def analyze(folder: Path) -> dict:
    """The analysis, cached in quality.json until the dataset's catalog changes (a dictionary applied, a rebuild)."""
    cache = folder / CACHE
    cat_mtime = (folder / CATALOG_FILE).stat().st_mtime
    if cache.exists() and cache.stat().st_mtime >= cat_mtime:
        data = json.loads(cache.read_text(encoding="utf-8"))
        if data.get("version") == ANALYSIS_VERSION:
            return data
    data = _analyze(folder)
    tmp = folder / (CACHE + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
    tmp.replace(cache)
    return data


def _analyze(folder: Path) -> dict:
    cat = _catalog(folder)
    ds = cat.get("dataset", {})
    card = cat["cards"][0]
    dictionary = load_dictionary(folder)
    stats = {c["name"]: c for c in ds.get("columns", [])}
    zero_note = next((x for x in ds.get("notes", []) if x["kind"] == "zeros"), None)
    con = _con(folder)
    try:
        cols = data_columns(con)
        zero_cols = set(_span_columns(zero_note["columns"], cols)) if zero_note else set()
        n = con.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0]
        per_layer = con.execute(f"SELECT part, layer, COUNT(*) FROM {TABLE} GROUP BY 1, 2 ORDER BY 1, 2").fetchall()
        nz = lambda c: f" FILTER (WHERE {_q(c)} <> 0)" if c in zero_cols else ""  # noqa: E731 - zeros mean "none"
        aggs = ", ".join(f"AVG({_q(c)}){nz(c)}, QUANTILE_CONT({_q(c)}, 0.25){nz(c)}, QUANTILE_CONT({_q(c)}, 0.75){nz(c)}, "
                         f"QUANTILE_CONT({_q(c)}, 0.01), COUNT(DISTINCT {_q(c)})" for c in cols)
        flat = con.execute(f"SELECT {aggs} FROM {TABLE}").fetchone()
        columns, findings, groups = [], [], []
        for i, c in enumerate(cols):
            mean, q1, q3, p01, distinct = flat[5 * i: 5 * i + 5]
            s = stats.get(c, {})
            d = dictionary.get(c, {})
            info = {"name": c, "index": i + 1, "label": d.get("label"), "unit": d.get("unit"),
                    "definition": d.get("definition"), "count": s.get("count"), "min": s.get("min"),
                    "max": s.get("max"), "mean": mean, "q1": q1, "q3": q3, "distinct": distinct,
                    "zeros": s.get("zeros", 0), "zero_share": round(100 * s.get("zeros", 0) / n, 2) if n else 0,
                    "empty_layers": s.get("empty_layers") or "", "outliers": 0, "negative": 0}
            if q1 is not None and q3 is not None and q3 > q1:
                lo, hi = q1 - FENCE * (q3 - q1), q3 + FENCE * (q3 - q1)
                info["fence"] = [lo, hi]
                skip = f" AND {_q(c)} <> 0" if c in zero_cols else ""
                info["outliers"] = con.execute(f"SELECT COUNT(*) FROM {TABLE} WHERE ({_q(c)} < ? OR {_q(c)} > ?){skip}",
                                               [lo, hi]).fetchone()[0]
            if p01 is not None and p01 >= 0 and (s.get("min") or 0) < 0:
                info["negative"] = con.execute(f"SELECT COUNT(*) FROM {TABLE} WHERE {_q(c)} < 0").fetchone()[0]
            if distinct is not None and 2 <= distinct <= MAX_GROUP_VALUES and s.get("count") == n:
                vals = con.execute(f"SELECT {_q(c)}, COUNT(*) FROM {TABLE} GROUP BY 1 ORDER BY 1").fetchall()
                groups.append({"column": c, "label": d.get("label"), "unit": d.get("unit"),
                               "values": [{"value": v, "rows": k} for v, k in vals]})
            columns.append(info)
    finally:
        con.close()

    def examples(filters: list[str]) -> list[dict]:
        found = dataset_rows.find(folder, dataset_rows.Query(filters=[dataset_rows.Filter.parse(f) for f in filters]),
                                  [], None, EXAMPLES)
        return [{"file": r["file"], "line": r["line"], "layer": r["layer"]} for r in found["rows"]]

    for note in ds.get("notes", []):
        if note["kind"] in ("empty_layers", "empty_all", "zeros", "constant"):
            findings.append({"kind": note["kind"], "severity": "info" if note["kind"] == "constant" else "warning",
                             **{k: v for k, v in note.items() if k != "kind"}})
    for info in columns:
        if info["negative"]:
            findings.append({"kind": "negative", "severity": "warning", "columns": info["name"],
                             "rows": info["negative"], "min": info["min"],
                             "examples": examples([f"{info['name']}:lt:0"])})
        if info["outliers"] and "fence" in info and 100 * info["outliers"] / max(1, info["count"] or 1) < RARE:
            lo, hi = info["fence"]
            ex = examples([f"{info['name']}:gt:{hi:.12g}"]) or examples(
                [f"{info['name']}:lt:{lo:.12g}"] + ([f"{info['name']}:ne:0"] if info["name"] in zero_cols else []))
            findings.append({"kind": "outliers", "severity": "info", "columns": info["name"], "rows": info["outliers"],
                             "share": round(100 * info["outliers"] / n, 3) if n else 0, "low": lo, "high": hi,
                             "examples": ex})
    # completeness: layers missing in a part's range, layers much shorter than the usual one
    layers = [{"part": p, "layer": layer, "rows": k} for p, layer, k in per_layer]
    by_part: dict = {}
    for x in layers:
        by_part.setdefault(x["part"], []).append(x)
    for part, xs in by_part.items():
        nums = sorted(x["layer"] for x in xs if x["layer"] is not None)
        if nums:
            missing = sorted(set(range(nums[0], nums[-1] + 1)) - set(nums))
            if missing:
                findings.append({"kind": "missing_layers", "severity": "warning", "part": part,
                                 "layers": _ranges(missing)})
        counts = sorted(x["rows"] for x in xs)
        median = counts[len(counts) // 2] if counts else 0
        short = [x["layer"] for x in xs if median and x["rows"] < SHORT * median and x["layer"] is not None]
        if short:
            findings.append({"kind": "short_layers", "severity": "info", "part": part, "layers": _ranges(short),
                             "median": median})
    key = re.split(r"\s*[–-]\s*", zero_note["columns"])[0] if zero_note else next(
        (c["name"] for c in columns if c["label"] and c["unit"] not in (None, "N/A")), cols[0] if cols else None)
    order = {"warning": 0, "info": 1}
    findings.sort(key=lambda f: order[f["severity"]])
    return {"version": ANALYSIS_VERSION, "name": card["title"], "built_at": cat.get("built_at"), "rows": n,
            "stats": cat.get("stats", {}), "dictionary_source": _dict_source(folder), "columns": columns,
            "findings": findings, "layers": layers, "groups": groups, "key_column": key,
            "zero_columns": _span_columns(zero_note["columns"], cols) if zero_note else []}


def _dict_source(folder: Path) -> str | None:
    p = folder / "dictionary.json"
    return json.loads(p.read_text(encoding="utf-8")).get("source") if p.exists() else None


def _span_columns(span: str, cols: list[str]) -> list[str]:
    """"c11_x–c19_y" -> the columns from c11_x to c19_y; "c11_x" -> [c11_x]."""
    ends = [x for x in re.split(r"\s*–\s*", span) if x]
    if len(ends) == 2 and all(e in cols for e in ends):
        return cols[cols.index(ends[0]): cols.index(ends[1]) + 1]
    return [ends[0]] if ends and ends[0] in cols else []


def _ranges(values: list[int]) -> str:
    out, i = [], 0
    while i < len(values):
        j = i
        while j + 1 < len(values) and values[j + 1] == values[j] + 1:
            j += 1
        out.append(str(values[i]) if i == j else f"{values[i]}–{values[j]}")
        i = j + 1
    return ", ".join(out)


def _check_column(con, column: str) -> str:
    if column not in data_columns(con):
        raise dataset_rows.RowsError(f"no column {column!r}")
    return _q(column)


def trend(folder: Path, column: str, exclude_zeros: bool = False) -> dict:
    con = _con(folder)
    try:
        c = _check_column(con, column)
        cond = f"WHERE {c} <> 0" if exclude_zeros else ""
        rows = con.execute(f"SELECT part, layer, COUNT({c}), AVG({c}), MIN({c}), MAX({c}) FROM {TABLE} {cond} "
                           f"GROUP BY 1, 2 ORDER BY 1, 2").fetchall()
    finally:
        con.close()
    return {"column": column, "exclude_zeros": exclude_zeros,
            "points": [{"part": p, "layer": layer, "rows": k, "avg": a, "min": lo, "max": hi}
                       for p, layer, k, a, lo, hi in rows]}


def compare(folder: Path, by: str, column: str, exclude_zeros: bool = False) -> dict:
    con = _con(folder)
    try:
        b, c = _check_column(con, by), _check_column(con, column)
        n = con.execute(f"SELECT COUNT(DISTINCT {b}) FROM {TABLE}").fetchone()[0]
        if n > MAX_GROUP_VALUES:
            raise dataset_rows.RowsError(f"{by} holds {n} values: compare by a column with at most "
                                         f"{MAX_GROUP_VALUES}")
        cond = f"WHERE {c} <> 0" if exclude_zeros else ""
        rows = con.execute(f"SELECT {b}, COUNT({c}), AVG({c}), MIN({c}), MAX({c}) FROM {TABLE} {cond} "
                           f"GROUP BY 1 ORDER BY 1").fetchall()
    finally:
        con.close()
    return {"by": by, "column": column, "exclude_zeros": exclude_zeros,
            "groups": [{"value": v, "rows": k, "avg": a, "min": lo, "max": hi} for v, k, a, lo, hi in rows]}


def coverage(folder: Path) -> dict:
    """Per (part, layer), the share of rows with a value in each column group (its first column stands for it)."""
    groups = dataset_rows.groups_of(folder)
    con = _con(folder)
    try:
        sel = ", ".join(f"COUNT({_q(g['columns'][0])}) * 1.0 / COUNT(*)" for g in groups)
        rows = con.execute(f"SELECT part, layer, {sel} FROM {TABLE} GROUP BY 1, 2 ORDER BY 1, 2").fetchall()
    finally:
        con.close()
    return {"groups": [{"key": g["key"], "label": g["label"], "column": g["columns"][0]} for g in groups],
            "layers": [{"part": r[0], "layer": r[1], "share": [round(x, 4) for x in r[2:]]} for r in rows]}


# ---- the report ---------------------------------------------------------------------------------------------------------

TEXT = {
    "zh": {
        "title": "資料品質報告", "colon": "：", "summary": "概要", "findings": "需要注意的地方", "columns": "欄位品質",
        "complete": "完整性", "trend": "趨勢摘要", "groups": "分組比較", "history": "修正與版本紀錄",
        "about": "關於這份報告", "none": "沒有發現。", "rows": "列", "files": "個檔案", "parts": "個零件",
        "layers": "層", "cols": "欄", "named": "欄位名稱出處", "unnamed": "（欄位尚未命名）", "generated": "產生時間",
        "sev": {"warning": "注意", "info": "參考"},
        "col_head": ["欄位", "名稱", "單位", "有值", "沒有值的層", "0 值", "範圍", "平均", "遠離常見範圍", "負值"],
        "layer_head": ["零件", "層數", "每層列數（最少／中位數／最多）"],
        "trend_head": ["", "層", "平均"], "group_head": ["值", "列數", "平均", "範圍"],
        "ver_head": ["版本", "資料集 id", "建立時間"], "rec_head": ["紀錄", "類型", "狀態", "提出者", "時間", "改了幾個值", "原因"],
        "example": "例如", "line": "第 {n} 行",
        "far_note": "少數遠離常見範圍的值（參考，不一定是錯誤）：",
        "far_head": ["欄位", "列數", "比例", "常見範圍", "例如"],
        "kinds": {
            "empty_layers": "{columns} 在第 {layers} 層沒有值：對這些欄位取平均時，只涵蓋其他層。",
            "empty_all": "{columns} 全部沒有值。",
            "zeros": "{columns} 有 {share}% 的列剛好是 0，而其他值都大於 0：0 可能代表沒有量到（依資料推斷，文件未說明），計算時應排除。",
            "constant": "{columns} 的值都是 {value}。",
            "negative": "{columns} 有 {rows} 列是負值（最低 {min}），但這欄 99% 以上的值都不小於 0：可能是感測器雜訊或記錄錯誤。",
            "outliers": "{columns} 有 {rows} 列（{share}%）遠離常見範圍（{low} 到 {high} 之外）。",
            "missing_layers": "零件 {part} 缺少第 {layers} 層。",
            "short_layers": "零件 {part} 第 {layers} 層的列數不到其他層的一半（中位數 {median} 列）。"},
        "trend_note": "以「{label}」逐層平均{zeros}：", "trend_zero": "（排除 0 值）",
        "first_last": "前 {k} 層平均 {a}，最後 {k} 層平均 {b}。", "lowest": "最低", "highest": "最高",
        "group_note": "依「{by}」分組，比較「{label}」{zeros}：",
        "no_history": "這個資料集沒有修正紀錄。",
        "about_text": ["這份報告由 SheetTwin 依固定規則從資料表計算，沒有經過語言模型：同一份資料每次產生的報告都相同。",
                       "「遠離常見範圍」指超出第 1 四分位數與第 3 四分位數之外 3 倍四分位距的值；它只是提醒，不代表一定是錯誤。",
                       "行號是資料在原始檔案中的第幾列數值（有標題列時不算標題列），和資料瀏覽顯示的一致。"],
        "print": "列印 / 存成 PDF"},
    "en": {
        "title": "Data quality report", "colon": ": ", "summary": "Summary", "findings": "What to look at",
        "columns": "Column quality", "complete": "Completeness", "trend": "Trend", "groups": "Comparison by group",
        "history": "Corrections and versions", "about": "About this report", "none": "Nothing found.",
        "rows": "rows", "files": "files", "parts": "parts", "layers": "layers", "cols": "columns",
        "named": "Column names from", "unnamed": "(columns not named yet)", "generated": "Generated",
        "sev": {"warning": "Look at", "info": "Note"},
        "col_head": ["Column", "Name", "Unit", "Values", "Empty in layers", "Zeros", "Range", "Average",
                     "Far from usual", "Negative"],
        "layer_head": ["Part", "Layers", "Rows per layer (least / median / most)"],
        "trend_head": ["", "Layer", "Average"], "group_head": ["Value", "Rows", "Average", "Range"],
        "ver_head": ["Version", "Dataset id", "Made"], "rec_head": ["Record", "Kind", "Status", "By", "When",
                                                                   "Values changed", "Reason"],
        "example": "e.g.", "line": "line {n}",
        "far_note": "A few values far from the usual range (a pointer, not proof of an error):",
        "far_head": ["Column", "Rows", "Share", "Usual range", "e.g."],
        "kinds": {
            "empty_layers": "{columns} have no value in layer {layers}: averages over them cover the other layers only.",
            "empty_all": "{columns} have no value at all.",
            "zeros": "{columns} are exactly 0 in {share}% of rows while the other values are above 0: 0 probably means "
                     "nothing was measured (inferred from the data, not stated in the documents) and should be left out.",
            "constant": "{columns} always hold {value}.",
            "negative": "{columns} is below 0 in {rows} rows (lowest {min}), while at least 99% of its values are not: "
                        "sensor noise or a recording error.",
            "outliers": "{columns} is far from its usual range (outside {low} to {high}) in {rows} rows ({share}%).",
            "missing_layers": "Part {part} has no layer {layers}.",
            "short_layers": "Part {part}, layer {layers}: fewer than half the rows of the other layers (median "
                            "{median})."},
        "trend_note": "{label} averaged per layer{zeros}:", "trend_zero": " (zeros left out)",
        "first_last": "The first {k} layers average {a}, the last {k} average {b}.", "lowest": "Lowest",
        "highest": "Highest", "group_note": "{label}{zeros} by {by}:", "no_history": "No corrections of this dataset.",
        "about_text": ["SheetTwin computed this report from the data by fixed rules, with no language model: the same "
                       "data always gives the same report.",
                       "Far from the usual range means beyond 3 interquartile ranges from the first or third quartile; "
                       "it is a pointer, not proof of an error.",
                       "A line is a row of values in its file (a header row is not counted), as the data browser shows it."],
        "print": "Print / Save as PDF"},
}


def _fmt(v) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.6g}" if abs(v) < 1e6 else f"{v:,.0f}"
    return f"{v:,}" if isinstance(v, int) else str(v)


def report(folder: Path, lang: str = "zh", versions: list[dict] | None = None,
           records: list[dict] | None = None) -> dict:
    """The report's content: `versions` [{version, id, made}] and `records` (corrections from the project history)
    are passed in by the web layer, which knows the projects."""
    lang = lang if lang in TEXT else "zh"
    a = analyze(folder)
    r = {"lang": lang, "name": a["name"], "analysis": a, "versions": versions or [], "records": records or [],
         "generated": dt.datetime.now().replace(microsecond=0).isoformat(sep=" ")}
    key = a.get("key_column")
    if key:
        zeros = key in a.get("zero_columns", [])
        r["trend"] = trend(folder, key, zeros)
        if a["groups"]:
            g = a["groups"][0]
            r["compare"] = compare(folder, g["column"], key, zeros)
    return r


def _label(a: dict, name: str) -> str:
    c = next((x for x in a["columns"] if x["name"] == name), None)
    if c and c["label"]:
        return f"{c['label']} ({name}{', ' + c['unit'] if c['unit'] and c['unit'] != 'N/A' else ''})"
    return name


def _sections(r: dict):
    """(level, heading, blocks): block = ("p", text) | ("list", [text]) | ("table", head, rows)."""
    T = TEXT[r["lang"]]
    a = r["analysis"]
    st = a["stats"]
    out = []
    summary = [f"{a['rows']:,} {T['rows']} · {st.get('files', 0)} {T['files']} · {st.get('parts', 0)} {T['parts']} · "
               f"{st.get('layers', 0)} {T['layers']} · {st.get('columns', 0)} {T['cols']}",
               f"{T['named']}{T['colon']}{a['dictionary_source']}" if a["dictionary_source"] else T["unnamed"],
               f"{T['generated']}{T['colon']}{r['generated']}"]
    out.append((2, T["summary"], [("list", summary)]))
    items = []
    for f in a["findings"]:
        if f["kind"] == "outliers":  # one table below the list: there can be one per column
            continue
        text = T["kinds"][f["kind"]].format(**{k: _fmt(v) if isinstance(v, float) else v for k, v in f.items()})
        if f.get("examples"):
            text += f" {T['example']} " + ", ".join(
                f"{x['file']} {T['line'].format(n=x['line'])}" for x in f["examples"])
        items.append(f"[{T['sev'][f['severity']]}] {text}")
    blocks = [("list", items)] if items else [("p", T["none"])]
    far = [f for f in a["findings"] if f["kind"] == "outliers"]
    if far:
        blocks += [("p", T["far_note"]), ("table", T["far_head"], [
            [f["columns"], _fmt(f["rows"]), f"{f['share']}%", f"{_fmt(f['low'])} – {_fmt(f['high'])}",
             ", ".join(f"{x['file']} {T['line'].format(n=x['line'])}" for x in f.get("examples", []))] for f in far])]
    out.append((2, T["findings"], blocks))
    rows = [[c["name"], c["label"] or "", c["unit"] or "", _fmt(c["count"]), c["empty_layers"] or "",
             f"{c['zero_share']}%" if c["zeros"] else "", f"{_fmt(c['min'])} – {_fmt(c['max'])}", _fmt(c["mean"]),
             _fmt(c["outliers"]) if c["outliers"] else "", _fmt(c["negative"]) if c["negative"] else ""]
            for c in a["columns"]]
    out.append((2, T["columns"], [("table", T["col_head"], rows)]))
    lrows = []
    by_part: dict = {}
    for x in a["layers"]:
        by_part.setdefault(x["part"], []).append(x["rows"])
    for part, counts in by_part.items():
        s = sorted(counts)
        lrows.append([_fmt(part), _fmt(len(s)), f"{s[0]:,} / {s[len(s) // 2]:,} / {s[-1]:,}"])
    out.append((2, T["complete"], [("table", T["layer_head"], lrows)]))
    if r.get("trend") and r["trend"]["points"]:
        pts = [p for p in r["trend"]["points"] if p["avg"] is not None]
        zeros = T["trend_zero"] if r["trend"]["exclude_zeros"] else ""
        k = min(50, max(1, len(pts) // 5))
        first = sum(p["avg"] for p in pts[:k]) / k
        last = sum(p["avg"] for p in pts[-k:]) / k
        lo, hi = min(pts, key=lambda p: p["avg"]), max(pts, key=lambda p: p["avg"])
        out.append((2, T["trend"], [
            ("p", T["trend_note"].format(label=_label(a, r["trend"]["column"]), zeros=zeros)),
            ("table", T["trend_head"], [[T["lowest"], _fmt(lo["layer"]), _fmt(lo["avg"])],
                                        [T["highest"], _fmt(hi["layer"]), _fmt(hi["avg"])]]),
            ("p", T["first_last"].format(k=k, a=_fmt(first), b=_fmt(last)))]))
    if r.get("compare"):
        c = r["compare"]
        zeros = T["trend_zero"] if c["exclude_zeros"] else ""
        out.append((2, T["groups"], [
            ("p", T["group_note"].format(by=_label(a, c["by"]), label=_label(a, c["column"]), zeros=zeros)),
            ("table", T["group_head"], [[_fmt(g["value"]), _fmt(g["rows"]), _fmt(g["avg"]),
                                         f"{_fmt(g['min'])} – {_fmt(g['max'])}"] for g in c["groups"]])]))
    hist = []
    if r["versions"]:
        hist.append(("table", T["ver_head"], [[f"v{v['version']}", v["id"], v.get("made") or ""] for v in r["versions"]]))
    if r["records"]:
        hist.append(("table", T["rec_head"], [[x["ref"], x["kind"], x["status"], x.get("author") or "",
                                                x.get("created") or "", _fmt(len(x.get("changes") or {})),
                                                (x.get("params") or {}).get("reason") or ""] for x in r["records"]]))
    out.append((2, T["history"], hist or [("p", T["no_history"])]))
    out.append((2, T["about"], [("list", T["about_text"])]))
    return out


def to_markdown(r: dict) -> str:
    T = TEXT[r["lang"]]
    lines = [f"# {T['title']}{T['colon']}{r['name']}", ""]
    for level, heading, blocks in _sections(r):
        lines += ["#" * level + " " + heading, ""]
        for b in blocks:
            if b[0] == "p":
                lines += [b[1], ""]
            elif b[0] == "list":
                lines += [f"- {x}" for x in b[1]] + [""]
            else:
                cell = lambda v: str(v).replace("|", "\\|")  # noqa: E731
                lines += ["| " + " | ".join(b[1]) + " |", "|" + "---|" * len(b[1])]
                lines += ["| " + " | ".join(cell(v) for v in row) + " |" for row in b[2]] + [""]
    return "\n".join(lines)


CSS = """
:root { color-scheme: light; --ink: #1f2328; --muted: #59636e; --line: #d1d9e0; --soft: #f6f8fa; }
* { box-sizing: border-box; }
body { margin: 0; font: 14px/1.6 system-ui, -apple-system, "Segoe UI", "Noto Sans TC", sans-serif; color: var(--ink); }
main { max-width: 1100px; margin: 0 auto; padding: 32px 24px 64px; }
h1 { font-size: 24px; margin: 0 0 16px; } h2 { font-size: 18px; margin: 28px 0 8px; border-bottom: 1px solid var(--line); padding-bottom: 4px; }
ul { padding-left: 20px; } li { margin: 4px 0; }
.wrap { overflow-x: auto; } table { border-collapse: collapse; width: 100%; font-size: 12.5px; }
th, td { border: 1px solid var(--line); padding: 4px 8px; text-align: left; vertical-align: top; }
th { background: var(--soft); font-weight: 600; }
.print { float: right; padding: 6px 12px; border: 1px solid var(--line); border-radius: 6px; background: white; cursor: pointer; }
@media print { .print { display: none; } main { padding: 0; } }
"""


def to_html(r: dict) -> str:
    e = html.escape
    T = TEXT[r["lang"]]
    out = [f'<!doctype html><html lang="{"zh-Hant" if r["lang"] == "zh" else "en"}"><head><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width, initial-scale=1">',
           f"<title>{e(T['title'])} · {e(r['name'])}</title><style>{CSS}</style></head><body><main>",
           f'<button class="print" onclick="window.print()">{e(T["print"])}</button>',
           f"<h1>{e(T['title'])}{e(T['colon'])}{e(r['name'])}</h1>"]
    for level, heading, blocks in _sections(r):
        out.append(f"<h{level}>{e(heading)}</h{level}>")
        for b in blocks:
            if b[0] == "p":
                out.append(f"<p>{e(b[1])}</p>")
            elif b[0] == "list":
                out.append("<ul>" + "".join(f"<li>{e(x)}</li>" for x in b[1]) + "</ul>")
            else:
                out.append('<div class="wrap"><table><thead><tr>' + "".join(f"<th>{e(h)}</th>" for h in b[1])
                           + "</tr></thead><tbody>")
                out += ["<tr>" + "".join(f"<td>{e(str(c))}</td>" for c in row) + "</tr>" for row in b[2]]
                out.append("</tbody></table></div>")
    out.append("</main></body></html>")
    return "\n".join(out)
