"""Issues drawn in place (sheetir.issue_view) and fixes computed before they are applied (Engine.preview)."""

import sqlite3

import pytest
from openpyxl import Workbook

from sheetir.build import build_ir
from sheetir.issue_view import GridBuilder, differing_parts, twin_values
from sheetir.sample import make_quotation
from sheetir.twin import reference_values
from sheetir.whatif import Engine, WhatIfError


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    d = tmp_path_factory.mktemp("view")
    build_ir(make_quotation(d / "q.xlsx"), d / "q.db", verify=False)
    return d / "q.db"


def _issue(con, cell, kind):
    detail = con.execute("SELECT detail FROM issues WHERE cell_id = ? AND kind = ?", (cell, kind)).fetchone()[0]
    return {"cell": cell, "kind": kind, "detail": detail}


def test_a_formula_that_breaks_its_column_is_shown_among_the_rows_that_follow_it(sample):
    con = sqlite3.connect(sample)
    g = GridBuilder(con, twin_values(sample)).grid(_issue(con, "Quote!I13", "inconsistent_formula"))
    assert (g["mode"], g["rows"], [c["letter"] for c in g["cols"]]) == ("window", [11, 12, 13, 14, 15], ["A", "H", "I"])
    assert [c["label"] for c in g["cols"]] == ["Product", "Unit cost", "Price"]
    assert g["marks"] == {"I13": "bad", "I11": "ok", "I12": "ok", "I14": "ok", "I15": "ok"}
    assert g["highlight"] == ["1.12"]
    # a file Excel never calculated still shows numbers: the twin computes them
    assert (g["cells"]["I11"]["v"], g["cells"]["I11"]["f"]) == (615.65, "=H11*1.15+Inputs!$B$6")
    assert g["cells"]["A13"]["v"] == "Cover plate"


def test_a_typed_over_value_sits_beside_the_cells_its_formula_would_read(sample):
    con = sqlite3.connect(sample)
    g = GridBuilder(con, twin_values(sample)).grid(_issue(con, "Quote!G17", "hardcoded_in_formula_column"))
    assert [c["letter"] for c in g["cols"]] == ["A", "E", "G"]  # E: what =E17*LaborRate would read
    assert g["marks"]["G17"] == "bad" and g["marks"]["G16"] == "ok"
    assert g["cells"]["G17"]["v"] == 3250 and g["cells"]["G17"]["f"] is None


def test_a_formula_reading_another_row_is_compared_with_its_kind(tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.title = "S"
    ws.append(["Case", "Miles", "Low", "High"])
    for r in range(2, 9):
        ws.append([f"Case {r}", 100 * r, f"=B{r}*1200", f"=B{r}*1500"])
    ws["D6"] = "=B3*1500"
    wb.save(tmp_path / "b.xlsx")
    db = build_ir(tmp_path / "b.xlsx", tmp_path / "b.db", verify=False).db_path
    con = sqlite3.connect(db)
    g = GridBuilder(con, twin_values(db)).grid(_issue(con, "S!D6", "row_mismatch"))
    assert g["mode"] == "compare" and 6 in g["rows"] and len(g["rows"]) == 6
    assert {k: v for k, v in g["marks"].items() if v != "ok"} == {"D6": "bad", "B3": "ref_bad", "B6": "ref_good"}
    assert g["highlight"] == ["B3"] and g["row_labels"]["6"] == "Case 6"
    assert "C" in [c["letter"] for c in g["cols"]]  # C6 = B6*1200 reads its own row: the contrast beside D6
    assert g["cells"]["D6"]["v"] == 450000  # B3 * 1500, computed by the twin


def test_a_formula_reading_another_column_is_shown_on_its_row_under_the_row_it_reads(tmp_path):
    from test_issue_clarity import depreciation
    wb = Workbook()
    ws = wb.active
    ws.title = "S"
    depreciation(ws)
    wb.save(tmp_path / "b.xlsx")
    db = build_ir(tmp_path / "b.xlsx", tmp_path / "b.db", verify=False).db_path
    con = sqlite3.connect(db)
    g = GridBuilder(con, twin_values(db)).grid(_issue(con, "S!G61", "col_mismatch"))
    assert (g["mode"], g["rows"], [c["letter"] for c in g["cols"]]) == ("window", [38, 61], ["B", "E", "F", "G", "H"])
    assert g["marks"] == {"G61": "bad", "F38": "ref_bad", "G38": "ref_good",
                          "E61": "ok_row", "F61": "ok_row", "H61": "ok_row"}
    assert g["highlight"] == ["F38"] and g["cells"]["B61"]["v"] == "Depreciation"
    assert (g["cells"]["F38"]["v"], g["cells"]["G38"]["v"], g["cells"]["G61"]["v"]) == (1, 0, 250)  # year 5 of 4


def test_captions_name_cells_the_way_the_sheet_does(sample):
    gb = GridBuilder(sqlite3.connect(sample))
    assert [gb.caption(c) for c in ("Quote!I13", "Quote!J13", "Quote!I22", "Report!B3", "Inputs!B6")] == [
        "Cover plate · Price", "Cover plate · Margin", "Total · Price", "Lowest margin", "Freight per unit (TWD)"]


def test_differing_parts():
    assert differing_parts("=H13*1.12+Inputs!$B$6", "=H13*1.15+Inputs!$B$6") == ["1.12"]
    assert differing_parts("=SUM(A1:A9)", "=SUM(A1:A10)") == ["A1:A9"]


def test_a_fix_is_computed_before_it_is_applied(sample):
    eng = Engine(sample)
    r = eng.preview({"Quote!I13": "=H13*1.15+Inputs!$B$6"})
    by = {c["cell"]: c for c in r["cells"]}
    assert by["Quote!I13"]["edited"] and (by["Quote!I13"]["base"], by["Quote!I13"]["value"]) == (552.096, 563.67)
    assert set(by) == {"Quote!I13", "Quote!J13", "Quote!I22", "Quote!J22"} and r["n_changed"] == 3
    typed_over = {c["cell"]: c for c in eng.preview({"Quote!G17": "=E17*LaborRate"})["cells"]}
    assert (typed_over["Quote!G17"]["base"], typed_over["Quote!G17"]["value"]) == (3250.0, 195.0)
    assert typed_over["Quote!I17"]["delta"] < 0
    # values as well as formulas; the workbook itself is not touched
    assert eng.preview({"Inputs!B6": "150"})["n_changed"] > 20
    assert eng.preview({"Quote!I13": "=H13*1.15+Inputs!$B$6"})["cells"][0]["base"] == 552.096


def test_results_parsed_by_an_older_sheetir_still_show_their_issues(tmp_path):
    """A database of IR schema < 5 has no tables.gap_rows: the issue list, its explanations and excerpts still work."""
    from sheetir import explain, fixes

    src = make_quotation(tmp_path / "q.xlsx")
    db = build_ir(src, tmp_path / "q.db", verify=False).db_path
    con = sqlite3.connect(db)
    con.execute("ALTER TABLE tables DROP COLUMN gap_rows")
    con.commit()
    res = fixes.recommend(db, src)
    explain.Explainer(con).annotate(res["issues"])
    GridBuilder(con, twin_values(db)).annotate(res["issues"])
    i13 = next(i for i in res["issues"] if i["cell"] == "Quote!I13")
    assert i13["recommendation"]["type"] == "follow_column" and i13["grid"]["marks"]["I13"] == "bad"
    assert "Cover plate" in i13["explain"]["en"]["text"]


def test_a_value_before_the_twin_cannot_compute_comes_from_the_reference(sample):
    """Report!B6 =INDIRECT("Quote!"&B5): the twin cannot translate it and the file holds no saved value."""
    xlsx = sample.parent / "q.xlsx"
    eng = Engine(sample)
    bare = eng.preview({"Report!B6": "=Quote!J5"})["cells"][0]
    assert bare["base"] is None and "base_from" not in bare
    b6 = eng.preview({"Report!B6": "=Quote!J5"}, reference=lambda cells: reference_values(xlsx, cells))["cells"][0]
    assert b6["base_from"] == "reference" and b6["base"] == pytest.approx(eng.value(eng.key("Quote!J5")))
    assert abs(b6["delta"]) < 1e-12
    # a reference that fails leaves the value unknown, the preview still stands
    failing = Engine(sample).preview({"Report!B6": "=Quote!J5"}, reference=lambda cells: 1 / 0)
    assert failing["cells"][0]["base"] is None
    # an edit of a cell the twin does compute does not ask
    asked = []
    Engine(sample).preview({"Quote!I13": "=H13*1.15+Inputs!$B$6"}, reference=lambda cells: asked.append(cells) or {})
    assert asked == []


def test_values_shown_leave_out_what_the_twin_does_not_know(sample):
    """A file Excel never calculated: the twin's values, but none for Report!B6 (INDIRECT) or Report!B1 (TODAY) unless
    pycel gives them."""
    eng = Engine(sample)
    assert sorted(eng.unknown()) == [("Report", 1, 2), ("Report", 6, 2)]
    assert ("Report", 6, 2) not in eng.shown_values() and eng.shown_values()[("Quote", 13, 9)] == 552.096
    calls = []

    def reference(cells):
        calls.append(cells)
        return reference_values(sample.parent / "q.xlsx", cells)

    assert eng.shown_values(reference)[("Report", 6, 2)] == pytest.approx(0.2469217, rel=1e-6)
    eng.shown_values(reference)
    assert len(calls) == 1 and sorted(calls[0]) == [("Report", 1, 2), ("Report", 6, 2)]  # asked once per engine
    shown = twin_values(sample, sample.parent / "q.xlsx")
    assert shown["Report!B6"] == pytest.approx(0.2469217, rel=1e-6) and shown["Quote!I13"] == 552.096
    assert "Report!B6" not in twin_values(sample)  # no file to read it from


def test_reference_values_reads_through_indirect(sample):
    xlsx = sample.parent / "q.xlsx"
    got = reference_values(xlsx, [("Report", 6, 2), ("Quote", 13, 9)])
    assert got[("Report", 6, 2)] == pytest.approx(0.2469217, rel=1e-6)  # INDIRECT("Quote!J5"), J5 never computed before
    assert got[("Quote", 13, 9)] == pytest.approx(552.096)
    assert reference_values(None, [("Report", 6, 2)]) == {} and reference_values(xlsx, []) == {}
    assert reference_values(sample, [("Report", 6, 2)]) == {}  # not an Excel file


def test_a_fix_the_twin_cannot_compute_says_why(sample):
    with pytest.raises(WhatIfError, match="cannot compute"):
        Engine(sample).preview({"Quote!I13": '=INDIRECT("Quote!H13")*1.15'})
    with pytest.raises(WhatIfError):
        Engine(sample).preview({})
