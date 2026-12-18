import sqlite3

import pytest
from fastapi.testclient import TestClient

import sheetir.web.app
from sheetir import build_ir
from sheetir.llm import LLMError
from sheetir.sample import make_quotation
from sheetir.web import graph
from sheetir.web.app import app
from sheetir.web.charts import charts
from sheetir.web.chat import answer, find_cells


@pytest.fixture(scope="module")
def con(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("web")
    res = build_ir(make_quotation(tmp / "quotation.xlsx"), tmp / "q.db")
    c = sqlite3.connect(res.db_path)
    yield c
    c.close()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SHEETIR_DATA", str(tmp_path))
    return TestClient(app)


@pytest.fixture
def wid(client):
    return client.post("/api/workbooks/sample").json()["id"]


# ---- HTTP API -------------------------------------------------------------------------------------

def test_sample_is_one_workbook_however_often_it_is_loaded(client, wid):
    assert client.post("/api/workbooks/sample").json()["id"] == wid
    assert [w["id"] for w in client.get("/api/workbooks").json()] == [wid]


def test_graph_outputs_and_cross_sheet_sources(client, wid):
    base = f"/api/workbooks/{wid}/graph"
    result = client.get(f"{base}/outputs", params={"sheet": "Quote", "limit": 1}).json()
    assert len(result["items"]) == 1
    assert result["items"][0]["sheet"] == "Quote"
    assert result["more"] is True

    groups = client.get(f"{base}/upstream", params={"cell": "quote!i13"}).json()
    assert groups["target"]["id"] == "Quote!I13"
    assert {group["sheet"] for group in groups["items"]} == {"Quote", "Inputs"}
    inputs = client.get(f"{base}/upstream", params={"cell": "Quote!I13", "source_sheet": "Inputs"}).json()
    assert [item["id"] for item in inputs["items"]] == ["Inputs!B6"]
    assert client.get(f"{base}/upstream", params={"cell": "Quote!Z999"}).status_code == 404


def test_graph_large_range_is_grouped_and_paginated(client):
    from io import BytesIO

    from openpyxl import Workbook

    wb = Workbook()
    raw = wb.active
    raw.title = "Inputs"
    raw.append(["Item", "Amount"])
    for n in range(60):
        raw.append([f"Item {n}", n])
    output = wb.create_sheet("Summary")
    output["A1"] = "=SUM(Inputs!B2:B61,Inputs!B2:B9)"
    buffer = BytesIO()
    wb.save(buffer)
    upload = client.post("/api/workbooks", files={"file": ("ranges.xlsx", buffer.getvalue())}).json()
    url = f"/api/workbooks/{upload['id']}/graph/upstream"
    params = {"cell": "Summary!A1"}
    groups = client.get(url, params=params).json()
    group, = groups["items"]
    assert (group["field"], group["cells"], group["sheet"]) == ("Amount", 60, "Inputs")
    params.update(source_sheet=group["sheet"], field_id=group["field_id"])
    first = client.get(url, params=params).json()
    last = client.get(url, params={**params, "offset": 48}).json()
    assert first["more"] and len(first["items"]) == 24
    assert not last["more"] and len(last["items"]) == 12
    assert all(item["exists_in_workbook"] for item in first["items"] + last["items"])
    assert {item["id"] for item in first["items"]}.isdisjoint(item["id"] for item in last["items"])


def test_summary_has_per_sheet_stats(client, wid):
    s = client.get(f"/api/workbooks/{wid}/summary").json()
    assert not s["stale"] and s["table_scorer"] == "hand"
    stats = {x["sheet"]: x for x in s["sheet_stats"]}
    assert stats["Quote"]["tables"] == 1 and stats["Quote"]["issues_high"] == 2
    assert s["counts"]["issues"] == 7 and s["counts"]["edges"] > 0


def test_sheet_carries_tables_and_params(client, wid):
    d = client.get(f"/api/workbooks/{wid}/sheet", params={"name": "Quote"}).json()
    (t,) = d["tables"]
    assert (t["name"], t["header_row"], t["total_row"]) == ("quote", 1, 22)
    assert [f["name"] for f in t["fields"]][-1] == "margin"
    inputs = client.get(f"/api/workbooks/{wid}/sheet", params={"name": "Inputs"}).json()
    assert {p["name"] for p in inputs["params"]} >= {"copper_price", "labor_rate"}


def test_cell_names_say_what_cells_are_in_words(client, wid):
    names = client.get(f"/api/workbooks/{wid}/cell-names",
                       params={"ids": "Inputs!B3, Quote!F21,Quote!J22,Report!B3,Materials!C2,Nope!A1"}).json()
    assert set(names) == {"Inputs!B3", "Quote!F21", "Quote!J22", "Report!B3", "Materials!C2"}  # unknown cells left out
    pick = lambda c: tuple(names[c][k] for k in ("param", "header", "table", "row_label"))  # noqa: E731
    assert pick("Inputs!B3") == ("Copper price (TWD/kg)", None, None, None)  # a parameter: its label
    assert pick("Quote!F21") == (None, "Material cost", "quote", "Fan bracket")  # in a table: column and row
    assert pick("Materials!C2") == (None, "Price factor", "materials", "CU")
    assert pick("Report!B3") == (None, None, None, "Lowest margin")  # on its own: the text left of it
    assert names["Quote!F21"]["semantic"] == 'quote["Fan bracket"].material_cost'
    assert client.get(f"/api/workbooks/{wid}/cell-names", params={"ids": ""}).json() == {}


def test_layout_for_minimaps(client, wid):
    lay = client.get(f"/api/workbooks/{wid}/layout").json()
    assert set(lay) == {"Inputs", "Materials", "Quote", "Report"}
    assert any(c[4] == "high" for c in lay["Quote"]["cells"])
    assert lay["Quote"]["tables"][0]["name"] == "quote"


def test_download_rebuild_delete(client, wid):
    r = client.get(f"/api/workbooks/{wid}/db")
    assert r.status_code == 200 and r.content[:15] == b"SQLite format 3"
    assert client.post(f"/api/workbooks/{wid}/rebuild").json()["counts"]["tables"] == 2
    assert client.delete(f"/api/workbooks/{wid}").json() == {"deleted": wid}
    assert client.get("/api/workbooks").json() == []
    assert client.get(f"/api/workbooks/{wid}/summary").status_code == 404


def test_rejects_bad_ids_and_writes(client, wid):
    assert client.get("/api/workbooks/../../etc/summary").status_code in (400, 404)
    assert client.delete("/api/workbooks/not-an-id").status_code == 400
    r = client.post(f"/api/workbooks/{wid}/sql", json={"query": "DELETE FROM cells"})
    assert r.status_code == 400


def test_fixes_apply_as_the_next_version(client, wid):
    s = client.get(f"/api/workbooks/{wid}/fixes").json()
    assert s["can_apply"] and [f["fix"] for f in s["fixes"]] == ["=Quote!J5"]
    assert client.post(f"/api/workbooks/{wid}/fixes/apply", json={"cells": ["Report!A1"]}).status_code == 400
    r = client.post(f"/api/workbooks/{wid}/fixes/apply", json={"cells": ["Report!B6"]}).json()
    assert r["applied"] == ["Report!B6"] and r["status"] == "verified" and r["id"] != wid
    new = next(w for w in client.get("/api/workbooks").json() if w["id"] == r["id"])
    assert (new["name"], new["version"], new["previous"]) == ("quotation_sample.xlsx", 2, wid)
    assert client.get(f"/api/workbooks/{r['id']}/fixes").json()["fixes"] == []


def _issue(client, wid, cell, kind):
    return next(i for i in client.get(f"/api/workbooks/{wid}/resolve").json()["issues"]
                if i["cell"] == cell and i["kind"] == kind)


def test_issue_pages_and_single_cell_recommendation(client, wid):
    base = f"/api/workbooks/{wid}"
    first = client.get(f"{base}/issue-page", params={"limit": 1, "severity": "high"}).json()
    second = client.get(f"{base}/issue-page", params={"limit": 1, "offset": 1, "severity": "high"}).json()
    expected = client.get(f"{base}/summary").json()["counts"]["issues"]
    assert first["counts"] == second["counts"] and sum(first["counts"].values()) == expected
    assert first["issues"][0]["explain"]["zh"]["text"]
    assert first["issues"][0]["grid"]["sheet"]
    (issue,) = first["issues"]
    assert issue["severity"] == second["issues"][0]["severity"] == "high"
    assert second["issues"][0] != issue
    all_fixes = client.get(f"{base}/resolve").json()["issues"]
    one_cell = client.get(f"{base}/resolve", params={"cell": issue["cell"]}).json()["issues"]
    assert one_cell == [f for f in all_fixes if f["cell"] == issue["cell"]]



def test_ignored_issues_stop_being_reported_and_carry_over(client, wid):
    i = _issue(client, wid, "Report!B1", "volatile")
    key = {"cell": i["cell"], "kind": i["kind"], "detail": i["detail"]}
    assert client.post(f"/api/workbooks/{wid}/ignored", json={**key, "note": "report date on purpose"}).json()["status"] == "partial"
    r = client.get(f"/api/workbooks/{wid}/resolve").json()
    assert all(x["cell"] != "Report!B1" for x in r["issues"])
    assert [(x["cell"], x["note"]) for x in r["ignored"]] == [("Report!B1", "report date on purpose")]
    assert all(x["cell_id"] != "Report!B1" for x in client.get(f"/api/workbooks/{wid}/issues").json())
    # not-understood formulas cannot be ignored
    b6 = _issue(client, wid, "Report!B6", "dynamic_ref")
    assert client.post(f"/api/workbooks/{wid}/ignored", json={k: b6[k] for k in ("cell", "kind", "detail")}).status_code == 400
    # the next version keeps the ignore
    v2 = client.post(f"/api/workbooks/{wid}/edits", json={"edits": {"Inputs!B9": ""}}).json()
    assert v2["edited"] == ["Inputs!B9"]
    assert [x["cell"] for x in client.get(f"/api/workbooks/{v2['id']}/resolve").json()["ignored"]] == ["Report!B1"]
    # and it can be reported again
    client.post(f"/api/workbooks/{wid}/ignored/remove", json=key)
    assert _issue(client, wid, "Report!B1", "volatile")


def test_resolve_explains_every_issue_in_both_languages(client, wid):
    issues = client.get(f"/api/workbooks/{wid}/resolve").json()["issues"]
    assert issues and all(i["explain"][lang]["text"] for i in issues for lang in ("en", "zh"))
    assert not any("RC[" in i["explain"]["en"]["text"] for i in issues)
    i13 = next(i for i in issues if i["cell"] == "Quote!I13")
    assert i13["explain"]["en"]["title"] == "Inconsistent formula in a column"
    assert "Report!B3 (Lowest margin)" in i13["explain"]["en"]["impact"]


def test_resolve_draws_each_issue_in_place_and_previews_its_fix(client, wid):
    i13 = _issue(client, wid, "Quote!I13", "inconsistent_formula")
    assert i13["grid"]["focus"] == "I13" and i13["grid"]["marks"]["I13"] == "bad" and i13["grid"]["highlight"] == ["1.12"]
    r = client.post(f"/api/workbooks/{wid}/preview", json={"edits": i13["recommendation"]["edits"]}).json()
    first = r["cells"][0]
    assert (first["cell"], first["caption"], first["base"], first["value"]) == ("Quote!I13", "Cover plate · Price", 552.096, 563.67)
    assert any(c["cell"] == "Quote!J13" and c["caption"] == "Cover plate · Margin" for c in r["cells"])
    assert client.post(f"/api/workbooks/{wid}/preview", json={"edits": {}}).status_code == 400
    assert client.post(f"/api/workbooks/{wid}/preview", json={"edits": {"Quote!I13": "=INDIRECT(\"H13\")"}}).status_code == 400


def test_a_sheet_never_calculated_by_excel_shows_computed_values(client, wid):
    """The sample is written by openpyxl: no formula has a saved value, so the sheet view gets SheetTwin's."""
    quote = {c["cell_id"]: c for c in client.get(f"/api/workbooks/{wid}/sheet", params={"name": "Quote"}).json()["cells"]}
    assert quote["Quote!I13"]["cached"] is None and quote["Quote!I13"]["computed"] == 552.096
    assert quote["Quote!G17"]["value"] == 3250 and "computed" not in quote["Quote!G17"]  # a typed-in number
    report = {c["cell_id"]: c for c in client.get(f"/api/workbooks/{wid}/sheet", params={"name": "Report"}).json()["cells"]}
    assert report["Report!B6"]["computed"] == pytest.approx(0.2469217, rel=1e-6)  # =INDIRECT(...), by pycel
    assert isinstance(report["Report!B1"]["computed"], (int, float))  # =TODAY()


def test_a_sheet_carries_its_formatting(client, wid, tmp_path):
    fmt = client.get(f"/api/workbooks/{wid}/sheet", params={"name": "Quote"}).json()["format"]
    assert fmt["layout"]["col_px"] == 64 and fmt["layout"]["font"] == ["Calibri", 11.0]
    assert fmt["merges"] == [] and fmt["styles"] == {} and fmt["cells"] == []  # the sample has no formatting
    # a result parsed before SheetIR kept formatting: no Excel look, the rest of the sheet as before
    con = sqlite3.connect(tmp_path / wid / "ir.db")
    con.execute("DROP TABLE cell_styles")
    con.commit()
    con.close()
    sheet = client.get(f"/api/workbooks/{wid}/sheet", params={"name": "Quote"}).json()
    assert sheet["format"] is None and sheet["cells"]


def test_preview_of_an_indirect_fix_shows_the_value_now(client, wid):
    """Report!B6 =INDIRECT("Quote!"&B5) in a file Excel never calculated: pycel gives the value it has now."""
    b6 = _issue(client, wid, "Report!B6", "dynamic_ref")
    first = client.post(f"/api/workbooks/{wid}/preview", json={"edits": b6["recommendation"]["edits"]}).json()["cells"][0]
    assert first["cell"] == "Report!B6" and first["base_from"] == "reference"
    assert first["base"] == pytest.approx(first["value"]) and abs(first["delta"]) < 1e-12  # INDIRECT read Quote!J5


def test_edits_write_what_the_user_typed(client, wid):
    g17 = _issue(client, wid, "Quote!G17", "hardcoded_in_formula_column")
    assert g17["recommendation"]["edits"] == {"Quote!G17": "=E17*LaborRate"}
    r = client.post(f"/api/workbooks/{wid}/edits", json={"edits": {"Quote!G17": "=E17*LaborRate", "Inputs!A12": "note",
                                                                   "Inputs!B12": "42"}}).json()
    cell = lambda c: client.get(f"/api/workbooks/{r['id']}/cell", params={"id": c}).json()["cell"]
    assert cell("Quote!G17")["formula"] == "=E17*LaborRate"
    assert (cell("Inputs!A12")["value"], cell("Inputs!B12")["value"]) == ("note", 42)
    assert all(i["cell"] != "Quote!G17" for i in client.get(f"/api/workbooks/{r['id']}/resolve").json()["issues"])
    bad = client.post(f"/api/workbooks/{wid}/edits", json={"edits": {"Quote!G17": "=SUM(("}})
    assert bad.status_code == 400


def test_sql_check_compiles_without_running(client, wid):
    check = lambda q: client.post(f"/api/workbooks/{wid}/sql/check", json={"query": q}).json()["error"]
    assert check("SELECT * FROM cells LIMIT 5") is None
    assert check("SELECT * FROM cells limt 10") == 'near "10": syntax error'
    assert check("SELECT semantik FROM cells") == "no such column: semantik"
    assert check("DELETE FROM cells") == "only SELECT / WITH queries are allowed"


# ---- provenance: which file produced which result ------------------------------------------------------

def _workbook(path, price):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["Item", "Qty", "Price", "Amount"])
    ws.append(["Pen", 2, price, "=B2*C2"])
    ws.append(["Ink", 3, 5, "=B3*C3"])
    wb.save(path)
    return path.read_bytes()


def test_same_bytes_are_one_result_and_reupload_says_so(client, tmp_path):
    data = _workbook(tmp_path / "a.xlsx", 10)
    first = client.post("/api/workbooks", files={"file": ("orders.xlsx", data)}, data={"last_modified": "1767225600000"}).json()
    again = client.post("/api/workbooks", files={"file": ("orders-copy.xlsx", data)}).json()
    assert (first["duplicate"], again["duplicate"]) == (False, True)
    assert again["id"] == first["id"] and not again["reparsed"] and again["counts"] == first["counts"]
    (w,) = client.get("/api/workbooks").json()
    assert (w["name"], w["aliases"], w["uploads"], w["version"], w["versions"]) == ("orders.xlsx", ["orders-copy.xlsx"], 2, 1, 1)
    assert w["sha256"].startswith(w["id"]) and w["size"] == len(data) and w["file_modified"].startswith("2026-01-01")


def test_versions_by_file_name_and_diff(client, tmp_path):
    v1 = client.post("/api/workbooks", files={"file": ("orders.xlsx", _workbook(tmp_path / "1.xlsx", 10))}).json()["id"]
    v2 = client.post("/api/workbooks", files={"file": ("orders.xlsx", _workbook(tmp_path / "2.xlsx", 12))}).json()["id"]
    other = client.post("/api/workbooks", files={"file": ("prices.xlsx", _workbook(tmp_path / "3.xlsx", 99))}).json()["id"]
    cat = {w["id"]: w for w in client.get("/api/workbooks").json()}
    assert (cat[v1]["version"], cat[v2]["version"], cat[v2]["versions"], cat[v2]["previous"]) == (1, 2, 2, v1)
    assert (cat[other]["version"], cat[other]["versions"]) == (1, 1)
    d = client.get(f"/api/workbooks/{v2}/diff", params={"against": v1}).json()
    assert d["counts"] == {"added": 0, "removed": 0, "changed": 1} and not d["identical"]
    assert d["cells"] == [{"cell_id": "Sheet!C2", "change": "changed", "old": "10", "new": "12"}]
    assert client.get(f"/api/workbooks/{v2}/diff", params={"against": v2}).json()["identical"]


def test_re_parsing_a_result_from_before_source_records_keeps_its_version(client, tmp_path):
    """A result stored before source.json existed takes its upload time from ir.db's built_at, which a parse replaces:
    re-parsing the first version must not make it the latest."""
    v1 = client.post("/api/workbooks", files={"file": ("orders.xlsx", _workbook(tmp_path / "1.xlsx", 10))}).json()["id"]
    v2 = client.post("/api/workbooks", files={"file": ("orders.xlsx", _workbook(tmp_path / "2.xlsx", 12))}).json()["id"]
    for wid, stamp in ((v1, "2026-01-01T09:00:00"), (v2, "2026-02-01T09:00:00")):
        (tmp_path / wid / "source.json").unlink()
        con = sqlite3.connect(tmp_path / wid / "ir.db")
        con.execute("UPDATE meta SET value = ? WHERE key = 'built_at'", (stamp,))
        con.commit()
        con.close()
    assert client.post(f"/api/workbooks/{v1}/rebuild").json()["failed"] is False
    cat = {w["id"]: w for w in client.get("/api/workbooks").json()}
    assert (cat[v1]["version"], cat[v2]["version"], cat[v2]["previous"]) == (1, 2, v1)
    assert cat[v1]["first_uploaded"] == cat[v1]["last_uploaded"] == "2026-01-01T09:00:00"
    assert cat[v1]["built_at"] != "2026-01-01T09:00:00"  # the result itself is new
    assert (tmp_path / v1 / "source.json").exists() and not (tmp_path / v2 / "source.json").exists()


def test_downloads_name_the_result(client, wid):
    r = client.get(f"/api/workbooks/{wid}/exports/ir.db")
    assert f"quotation_sample.{wid}.sheetir.db" in r.headers["content-disposition"]
    assert client.get(f"/api/workbooks/{wid}/summary").json()["source"]["name"] == "quotation_sample.xlsx"


# ---- chat, graphs, charts ---------------------------------------------------------------------------

def test_find_cells_normalizes_sheet_case(con):
    assert find_cells(con, "quote!j13 和 Inputs!B3, quote!J13") == ["Quote!J13", "Inputs!B3"]


def test_chat_cell_reply_traces_precedents(con):
    res = answer(con, "Quote!J13 怎麼算的")
    assert res["cells"] == ["Quote!J13"]
    assert 'quote["Cover plate"].margin' in res["reply"]
    assert "Quote!I13" in res["reply"]


def test_chat_cell_reply_explains_in_plain_language(con):
    reply = answer(con, "Quote!I13", "en")["reply"]
    intro = reply.split("\n---\n")[0]  # the plain-language part, above the technical details
    assert "is the **price** of **Cover plate** in table `quote`" in intro
    assert "`Inputs!B6` parameter freight_per_unit = 120" in intro and "the number 1.12" in intro
    # the column's own formula, written for this cell, instead of R1C1 patterns
    assert "would have `=H13*1.15+Inputs!$B$6` here, but this cell has `=H13*1.12+Inputs!$B$6`" in intro
    assert "RC[-1]" not in intro and "R1C1" in reply
    assert "**Used by:** `Quote!I22` (total price), `Quote!J13` (margin of Cover plate)" in intro

    zh = answer(con, "Quote!I13", "zh")["reply"].split("\n---\n")[0]
    assert "是表格 `quote` 中 **Cover plate** 這一列的 **price**" in zh and "同欄其他列在這裡會是" in zh

    param = answer(con, "Inputs!B3", "en")["reply"]
    assert "input parameter **copper_price** (in TWD/kg)" in param and "20 cells in all" in param
    today = answer(con, "Report!B1", "en")["reply"]
    assert "**How it is calculated:** `=TODAY()`." in today and "from:" not in today.split("---")[0]


def test_chat_issues_explains_the_likely_mistakes_first(con):
    reply = answer(con, "有哪些問題")["reply"]
    assert reply.startswith("發現 **2 個可能的錯誤**（共 7 項）")
    assert "Quote!I13" in reply and "同一欄的公式不一致" in reply and "=H13*1.15+Inputs!$B$6" in reply
    assert "沒有被使用的值 2 項" in reply  # what else is worth a look, by kind
    assert "inconsistent_formula" not in reply and "RC[" not in reply


def test_overview_collapses_blocks(con):
    g = graph.overview(con)
    by_label = {n["label"]: n for n in g["nodes"]}
    margin = by_label["quote[*].margin"]  # 20 rows + total cell, one group
    assert margin["kind"] == "formula" and margin["cells"] == 21
    assert by_label["quote[*].copper"]["kind"] == "input"
    assert by_label["params.copper_price"]["kind"] == "param"
    # the typed-over cell and the off-pattern formula stand alone, with their issues
    assert by_label['quote["Contact spring"].labor_cost']["issues"]["severity"] == "high"
    assert "inconsistent_formula" in by_label['quote["Cover plate"].price']["issues"]["kinds"]
    ids = {n["id"] for n in g["nodes"]}
    assert all(e["source"] in ids and e["target"] in ids and e["source"] != e["target"] for e in g["edges"])
    assert len(g["nodes"]) < 40


def test_overview_scope_keeps_cross_sheet_edges_and_caps_output(con, monkeypatch):
    scoped = graph.overview(con, "Inputs")
    sheet_of = {node["id"]: node["sheet"] for node in scoped["nodes"]}
    assert any(sheet_of[e["source"]] != sheet_of[e["target"]] for e in scoped["edges"])
    assert all("Inputs" in (sheet_of[e["source"]], sheet_of[e["target"]]) for e in scoped["edges"])

    monkeypatch.setattr(graph, "MAX_OVERVIEW_NODES", 4)
    monkeypatch.setattr(graph, "MAX_RENDER_EDGES", 2)
    preview = graph.overview(con)
    assert preview["truncated"] and preview["total_nodes"] > len(preview["nodes"]) == 4
    assert preview["total_edges"] > len(preview["edges"]) <= 2
    ids = {n["id"] for n in preview["nodes"]}
    assert all(e["source"] in ids and e["target"] in ids for e in preview["edges"])



def test_focus_has_precedents_and_dependents(con):
    g = graph.focus(con, "Quote!I13")
    depth = {n["id"]: n["depth"] for n in g["nodes"]}
    assert depth["Quote!I13"] == 0
    assert depth["Quote!H13"] == 1 and depth["Inputs!B6"] == 1
    assert depth["Quote!J13"] == -1
    assert {"source": "Quote!H13", "target": "Quote!I13", "weight": 1} in g["edges"]


def test_chart_data_has_stats_and_table_rows(con):
    c = charts(con)
    assert sum(r["n"] for r in c["roles"]) == con.execute("SELECT COUNT(*) FROM cells").fetchone()[0]
    assert {r["severity"] for r in c["severity"]} == {"high", "medium", "low"}
    quote = next(t for t in c["tables"] if t["name"] == "quote")
    assert quote["total_rows"] == len(quote["rows"]) == 20  # total row excluded
    fields = {f["name"]: f for f in quote["fields"]}
    assert fields["copper"]["numeric"] and fields["copper"]["unit"] == "kg"
    assert fields["material"]["distinct"] == 3 and not fields["material"]["numeric"]
    # written by openpyxl, never recalculated: formula columns have no cached values
    assert fields["price"]["numeric"] and fields["price"]["missing"] == 20
    assert quote["rows"][0]["values"]["copper"] == 1.8


def test_chat_replies_in_english(con):
    assert "Found **2 likely mistakes** (out of 7 items)" in answer(con, "What issues are there?", "en")["reply"]
    reply = answer(con, "Quote!I13", "en")["reply"]
    assert "**Formula**:" in reply and "Calculated from" in reply
    assert "rule-based assistant" in answer(con, "hello", "en")["reply"]
    assert "**quotation.xlsx** has 4 sheets" in answer(con, "Give me a summary", "en")["reply"]


# ---- user corrections to table detection ------------------------------------------------------------

def _tables(client, wid, sheet):
    return client.get(f"/api/workbooks/{wid}/sheet", params={"name": sheet}).json()["tables"]


def test_user_defines_tables_on_a_sheet(client, wid):
    r = client.put(f"/api/workbooks/{wid}/user-tables/Inputs",
                   json={"tables": [{"range": "a3:b7", "header_rows": 0, "name": "Assumptions"}]})
    assert r.status_code == 200 and r.json()["status"] in ("verified", "partial")
    (t,) = _tables(client, wid, "Inputs")
    assert (t["source"], t["name"], t["header_row"], t["row_start"], t["row_end"]) == ("user", "assumptions", None, 3, 7)
    # the correction is stored with the result and applied again on every parse
    assert client.get(f"/api/workbooks/{wid}/user-tables").json()["sheets"]["Inputs"][0]["range"] == "A3:B7"
    client.post(f"/api/workbooks/{wid}/rebuild")
    assert _tables(client, wid, "Inputs")[0]["source"] == "user"
    assert client.get(f"/api/workbooks/{wid}/summary").json()["user_tables"]["Inputs"][0]["range"] == "A3:B7"
    # other sheets keep automatic detection
    assert [t["source"] for t in _tables(client, wid, "Quote")] == ["detected"]


def test_user_table_header_and_total_rows(client, wid):
    client.put(f"/api/workbooks/{wid}/user-tables/Quote", json={"tables": [{"range": "A1:J22", "header_rows": 1, "total": True}]})
    (t,) = _tables(client, wid, "Quote")
    assert (t["header_row"], t["row_start"], t["row_end"], t["total_row"], t["key_col"]) == (1, 2, 21, 22, 1)
    s = client.get(f"/api/workbooks/{wid}/cell", params={"id": "Quote!J13"}).json()["cell"]["semantic"]
    assert s == 'quote["Cover plate"].margin'


def test_resetting_a_sheet_restores_detection(client, wid):
    client.put(f"/api/workbooks/{wid}/user-tables/Quote", json={"tables": []})
    assert _tables(client, wid, "Quote") == []
    client.delete(f"/api/workbooks/{wid}/user-tables/Quote")
    assert [t["source"] for t in _tables(client, wid, "Quote")] == ["detected"]
    assert client.get(f"/api/workbooks/{wid}/user-tables").json() == {"sheets": {}}


@pytest.mark.parametrize("tables, kind", [
    ([{"range": "A1:C2", "header_rows": 1, "total": True}], "too_small"),
    ([{"range": "A1:C9"}, {"range": "C5:E9"}], "overlap"),
    ([{"range": "not a range"}], "bad_range"),
])
def test_bad_user_tables_are_refused(client, wid, tables, kind):
    r = client.put(f"/api/workbooks/{wid}/user-tables/Quote", json={"tables": tables})
    assert r.status_code == 400 and r.json()["detail"]["kind"] == kind
    assert [t["source"] for t in _tables(client, wid, "Quote")] == ["detected"]


def test_unknown_sheet(client, wid):
    r = client.put(f"/api/workbooks/{wid}/user-tables/Nope", json={"tables": []})
    assert r.status_code == 404


def test_the_next_version_keeps_the_users_tables(client, wid):
    client.put(f"/api/workbooks/{wid}/user-tables/Inputs",
               json={"tables": [{"range": "A3:B7", "header_rows": 0, "name": "Assumptions"}]})
    v2 = client.post(f"/api/workbooks/{wid}/edits", json={"edits": {"Inputs!B9": ""}}).json()
    assert not v2["failed"]
    assert v2["learned"] == {"tables_from": wid}
    assert _tables(client, v2["id"], "Inputs")[0]["source"] == "user"
    got = client.get(f"/api/workbooks/{v2['id']}/user-tables").json()
    assert got["sheets"]["Inputs"][0]["range"] == "A3:B7" and got["inherited_from"] == wid


def test_inherited_tables_that_no_longer_fit_are_dropped(client, wid, tmp_path):
    """A table kept from the last version that the new file cannot take (here, its sheet is gone) is dropped, and the
    new version is parsed with automatic detection instead of failing."""
    from sheetir.web import provenance
    client.put(f"/api/workbooks/{wid}/user-tables/Inputs", json={"tables": [{"range": "A3:B7", "header_rows": 0}]})
    sheets = provenance.user_tables(tmp_path / wid)
    provenance.save_user_tables(tmp_path / wid, {**sheets, "Gone": [{"range": "A1:B5", "header_rows": 1}]})
    v2 = client.post(f"/api/workbooks/{wid}/edits", json={"edits": {"Inputs!B9": ""}}).json()
    assert not v2["failed"] and "learned" not in v2
    assert client.get(f"/api/workbooks/{v2['id']}/user-tables").json() == {"sheets": {}}


# ---- chat with a language model -------------------------------------------------------------------

class _ScriptedLLM:
    """Scripted replies for sheetir.understand.ask. The chat's routing step is answered with `route` (default:
    structure, which sends the question to ask) without using a scripted reply. The tests that use it turn the
    agent's workbook environment off (`_no_environment`): with it on, the agent answers these questions first."""
    model = "scripted"

    def __init__(self, *replies, route="structure"):
        self.replies, self.route = list(replies), route

    def json(self, system, user, schema, name="answer"):
        if name == "route":
            return {"route": self.route}
        if not self.replies:
            raise LLMError("cannot reach the model")
        return self.replies.pop(0)


def _no_environment(monkeypatch):
    """agent.environment off: questions about structure and issues go to the one-shot answer from the IR."""
    monkeypatch.setattr(sheetir.web.app, "_workbook_tools", lambda wids: None)


def test_chat_without_a_model_uses_the_rules(client, wid):
    s = client.get("/api/llm").json()
    assert s["enabled"] is False and s["model"] is None and s["reason"]
    r = client.post(f"/api/workbooks/{wid}/chat", json={"message": "有哪些問題？", "lang": "zh"}).json()
    assert r["source"] == "rules" and "Quote!I13" in r["reply"]


def test_chat_answers_with_the_model_from_the_data(client, wid, monkeypatch):
    llm = _ScriptedLLM({"route": "data", "answer": "", "sql": "SELECT product FROM table_quote WHERE material = 'AL'"},
                       {"answer": "Heat sink 40, Heat sink 60, Shield can and Gear housing use AL (see Quote!B6, "
                                  "`Quote!B7`)."})
    monkeypatch.setattr(sheetir.web.app, "get_llm", lambda: llm)
    _no_environment(monkeypatch)
    r = client.post(f"/api/workbooks/{wid}/chat", json={"message": "Which products use AL?", "lang": "zh"}).json()
    assert r["source"] == "llm" and r["model"] == "scripted" and r["route"] == "data"
    assert r["grounded"] and "table_quote" in r["sql"] and "Gear housing" in r["reply"]
    assert "(see `Quote!B6`, `Quote!B7`)" in r["reply"]  # cell ids become clickable code, once


def test_chat_bare_cell_gets_the_rule_based_card(client, wid, monkeypatch):
    monkeypatch.setattr(sheetir.web.app, "get_llm", lambda: _ScriptedLLM())
    r = client.post(f"/api/workbooks/{wid}/chat", json={"message": "quote!j13", "lang": "en"}).json()
    assert r["source"] == "rules" and "fallback" not in r and r["cells"] == ["Quote!J13"]


def test_chat_falls_back_to_the_rules_when_the_model_fails(client, wid, monkeypatch):
    monkeypatch.setattr(sheetir.web.app, "get_llm", lambda: _ScriptedLLM())
    _no_environment(monkeypatch)
    r = client.post(f"/api/workbooks/{wid}/chat", json={"message": "What issues are there?", "lang": "en"}).json()
    assert r["source"] == "rules" and "cannot reach the model" in r["fallback"] and "Quote!I13" in r["reply"]


# ---- catalog and agent ------------------------------------------------------------------------------

def test_upload_builds_the_catalog(client, wid):
    s = client.get(f"/api/workbooks/{wid}/summary").json()
    assert s["catalog"]["built"] and {c["card_id"] for c in s["catalog"]["cards"]} == {"quote__t1", "materials__t1"}
    full = client.get(f"/api/workbooks/{wid}/catalog").json()
    quote = next(c for c in full["cards"] if c["card_id"] == "quote__t1")
    assert "price" in [x["name"] for x in quote["columns"]] and full["relations"]
    assert client.post(f"/api/workbooks/{wid}/catalog/rebuild").json()["built"]


class _AgentLLM:
    """Routes to the agent and plays a fixed sequence of agent actions."""
    model = "scripted-agent"

    def __init__(self, *actions):
        self.actions = list(actions)

    def json(self, system, user, schema, name="answer"):
        return {"route": "data"}

    def chat_json(self, messages, schema, **kw):
        return schema(**self.actions.pop(0))


def _actions():
    return [{"thought": "count", "tool": "run_sql",
             "args": {"sql": "SELECT COUNT(*) AS n FROM t_quote__t1 WHERE material = 'AL'"}},
            {"thought": "done", "tool": "final_answer", "args": {"answer": "4 products use AL.", "result_ids": ["r1"]}}]


def test_chat_sends_data_questions_to_the_agent(client, wid, monkeypatch):
    monkeypatch.setattr(sheetir.web.app, "get_llm", lambda: _AgentLLM(*_actions()))
    r = client.post(f"/api/workbooks/{wid}/chat", json={"message": "How many products use AL?", "lang": "en"}).json()
    assert r["source"] == "agent" and r["grounded"] and r["reply"] == "4 products use AL."
    assert [s["tool"] for s in r["steps"]] == ["run_sql", "final_answer"]
    assert r["results"][0]["rows"] == [[4]] and r["provenance"][0]["sheet"] == "Quote"


class _EnvLLM(_AgentLLM):
    """Routes a question to `route` and plays agent actions; when they run out, the model has stopped answering."""

    def __init__(self, *actions, route="issues", then=None):
        super().__init__(*actions)
        self.route, self.then = route, then

    def json(self, system, user, schema, name="answer"):
        if name == "route":
            return {"route": self.route}
        if self.then is None:
            raise LLMError("cannot reach the model")
        return self.then.pop(0)

    def chat_json(self, messages, schema, **kw):
        if not self.actions:
            raise LLMError("cannot reach the model")
        return schema(**self.actions.pop(0))


def test_chat_sends_questions_about_the_workbook_to_the_agent_and_its_environment(client, wid, monkeypatch):
    """With agent.environment on (the default), a question about issues or structure is the agent's: it reads the
    audit and the cells with its workbook tools, and the answer's numbers are checked against what they returned."""
    llm = _EnvLLM({"thought": "what did the audit find", "tool": "list_issues", "args": {"severity": "high"}},
                  {"thought": "try the fix it gives", "tool": "sandbox_edit",
                   "args": {"edits": {"Quote!I13": "=H13*1.15+Inputs!$B$6"}}},
                  {"thought": "done", "tool": "final_answer",
                   "args": {"answer": "`Quote!I13` uses 1.12 where its column uses 1.15 (result x1).",
                            "result_ids": ["v1", "x1"]}})
    monkeypatch.setattr(sheetir.web.app, "get_llm", lambda: llm)
    r = client.post(f"/api/workbooks/{wid}/chat", json={"message": "What is wrong in this quote?", "lang": "en"}).json()
    assert r["source"] == "agent" and r["grounded"] and not r["stopped"]
    assert [s["tool"] for s in r["steps"]] == ["list_issues", "sandbox_edit", "final_answer"]
    assert r["reply"] == "`Quote!I13` uses 1.12 where its column uses 1.15."  # the result's id is not shown
    tried = r["steps"][1]["result"]["edited"][0]
    assert tried["cell"] == "Quote!I13" and tried["contents_before"].startswith("=H13*1.12")
    assert {"sheet": "Quote", "range": "I13"} == {k: r["provenance"][0][k] for k in ("sheet", "range")}


def test_chat_answers_from_the_ir_when_the_agent_cannot_finish(client, wid, monkeypatch):
    """The agent stops on a question about the workbook (here the model fails at its first step): the one-shot
    answer from the IR is given instead, as before the environment."""
    llm = _EnvLLM(route="structure", then=[{"route": "structure", "answer": "It prices 20 products.", "sql": ""},
                                           {"answer": "It prices 20 products."}])
    monkeypatch.setattr(sheetir.web.app, "get_llm", lambda: llm)
    r = client.post(f"/api/workbooks/{wid}/chat", json={"message": "What does this workbook do?", "lang": "en"}).json()
    assert r["source"] == "llm" and r["route"] == "structure" and "20 products" in r["reply"]


def test_chat_stream_sends_steps_then_the_answer(client, wid, monkeypatch):
    monkeypatch.setattr(sheetir.web.app, "get_llm", lambda: _AgentLLM(*_actions()))
    with client.stream("POST", f"/api/workbooks/{wid}/chat/stream",
                       json={"message": "How many products use AL?", "lang": "en"}) as res:
        body = "".join(res.iter_text())
    events = [block.split("\n")[0].removeprefix("event: ") for block in body.strip().split("\n\n")]
    assert events == ["step", "step", "final"]
    import json
    final = json.loads(body.strip().split("\n\n")[-1].split("data: ", 1)[1])
    assert final["source"] == "agent" and final["reply"] == "4 products use AL."
