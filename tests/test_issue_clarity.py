"""Issues people can act on: no false alarms on plain data, one issue per cause, a fix only where it is safe, and
plain-language explanations (sheetir.explain) with A1 formulas, for the Issues page, the fix dialog and the chat."""

import sqlite3

import pytest
from openpyxl import Workbook

from sheetir import fixes
from sheetir.build import build_ir
from sheetir.explain import Explainer, digest
from sheetir.sample import make_quotation


def _book(tmp_path, fill):
    wb = Workbook()
    ws = wb.active
    ws.title = "S"
    fill(ws)
    src = tmp_path / "b.xlsx"
    wb.save(src)
    db = build_ir(src, tmp_path / "b.db", verify=False).db_path
    return sqlite3.connect(db), db, src


def _issues(con):
    return {(c, k): (s, d) for c, k, s, d in con.execute("SELECT cell_id, kind, severity, detail FROM issues")}


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    d = tmp_path_factory.mktemp("clarity")
    src = make_quotation(d / "q.xlsx")
    build_ir(src, d / "q.db", verify=False)
    return sqlite3.connect(d / "q.db")


def test_plain_data_is_not_an_unused_value(tmp_path):
    def fill(ws):
        ws.append(["Patient", "Arm", "Age", "Weight"])
        for i in range(30):
            ws.append([f"P{i}", "A" if i % 2 else "B", 40 + i, 60 + i])
        # beside it, inputs a formula reads: one of them is left over
        ws["G1"], ws["H1"] = "Rate", 0.1
        ws["G2"], ws["H2"] = "Fee", 5
        ws["G3"], ws["H3"] = "Old buffer", 0.05
        ws["G5"], ws["H5"] = "Result", "=H1*100+H2"
    con, _, _ = _book(tmp_path, fill)
    assert [c for (c, k) in _issues(con) if k == "orphan"] == ["S!H3"]


def test_text_in_a_computed_column_is_a_label_not_a_typed_over_value(tmp_path):
    def fill(ws):
        ws.append(["Item", "Qty", "Price", "Amount"])
        for r in range(2, 12):
            ws.append([f"i{r}", r, 10, f"=B{r}*C{r}"])
        ws["D6"] = "n/a"
        ws["D8"] = 99
    con, _, _ = _book(tmp_path, fill)
    issues = _issues(con)
    assert ("S!D8", "hardcoded_in_formula_column") in issues
    assert not any(c == "S!D6" for c, _ in issues)


def test_a_formula_reading_another_row_is_found_and_fixed(tmp_path):
    def fill(ws):
        ws.append(["Case", "Miles", "Low", "High"])
        for r in range(2, 9):
            ws.append([f"Case {r}", 100 * r, f"=B{r}*1200", f"=B{r}*1500"])
        ws["D6"] = "=B3*1500"  # copied from row 3 and never moved to its own row
    con, db, src = _book(tmp_path, fill)
    issues = _issues(con)
    severity, detail = issues[("S!D6", "row_mismatch")]
    assert severity == "high" and ("S!D6", "inconsistent_formula") not in issues  # one cause, one issue
    rec = next(i for i in fixes.recommend(db, src)["issues"] if i["kind"] == "row_mismatch")["recommendation"]
    assert rec["type"] == "own_row" and rec["edits"] == {"S!D6": "=B6*1500"}
    e = Explainer(con).explain({"cell": "S!D6", "kind": "row_mismatch", "detail": detail}, "en")
    assert "S!D6 (Case 6) reads S!B3 (300) from row 3" in e["text"] and "S!B6 (600)" in e["text"]
    assert e["fix"] == "Point it at S!B6 instead of S!B3."


def depreciation(ws):
    """capbudg's schedule, years across: each year's depreciation reads row 38 (in service) of its own column, and G61
    was copied with F38 left in. Column G reads column F on its own rows (G23 = F23+1, G60 = (F60-F61)*G38), which is
    no reason to point G61 at F61."""
    ws["B4"], ws["C4"], ws["B6"], ws["C6"], ws["B8"], ws["C8"] = "Cost", 1000, "Life", 4, "Straight line", 1
    for r, label in ((23, "Year"), (25, "Units"), (26, "Revenue"), (38, "In service"), (60, "Book value"),
                     (61, "Depreciation"), (62, "Ending")):
        ws[f"B{r}"] = label
    ws["C23"], ws["C25"], ws["C60"] = 1, 100, "=C4"
    for c in "CDEFGH":
        p = chr(ord(c) - 1)
        if c != "C":
            ws[f"{c}23"], ws[f"{c}25"], ws[f"{c}60"] = f"={p}23+1", f"={p}25*1.05", f"=({p}60-{p}61)*{c}38"
        ws[f"{c}26"] = f"={c}25*9"
        ws[f"{c}38"] = f"=IF({c}23>C6,0,1)"
        ws[f"{c}61"] = f"=IF(C8=1,(C4/C6)*{c}38,C4*0.5*{c}38)"
        ws[f"{c}62"] = f"={c}60-{c}61"
    ws["G61"] = "=IF(C8=1,(C4/C6)*F38,C4*0.5*G38)"


def test_a_formula_reading_another_column_is_found_and_fixed(tmp_path):
    con, db, src = _book(tmp_path, depreciation)
    issues = _issues(con)
    assert [(c, k) for c, k in issues if k.endswith("_mismatch")] == [("S!G61", "col_mismatch")]
    severity, detail = issues[("S!G61", "col_mismatch")]
    assert severity == "high" and detail == ("reads S!F38 from column F; the other formulas of row 61 written like it "
                                             "read row 38 in their own column (S!G38 here)")
    rec = next(i for i in fixes.recommend(db, src)["issues"] if i["kind"] == "col_mismatch")["recommendation"]
    assert rec["type"] == "own_column" and rec["params"] == {"from": "S!F38", "to": "S!G38"}
    assert rec["edits"] == {"S!G61": "=IF(C8=1,(C4/C6)*G38,C4*0.5*G38)"}
    e = Explainer(con).explain({"cell": "S!G61", "kind": "col_mismatch", "detail": detail}, "en")
    assert "reads S!F38" in e["text"] and "from column F" in e["text"] and "S!G38" in e["text"]
    assert e["fix"] == "Point it at S!G38 instead of S!F38."
    zh = Explainer(con).explain({"cell": "S!G61", "kind": "col_mismatch", "detail": detail}, "zh")
    assert "F 欄的 S!F38" in zh["text"] and zh["fix"] == "把 S!F38 改成 S!G38。"


def test_a_column_that_mixes_formulas_gets_no_copy_the_column_fix(tmp_path):
    def fill(ws):
        ws.append(["Item", "Qty", "Cost"])
        for r, k in zip(range(2, 7), (10, 10, 20, 10, 20)):
            ws.append([f"i{r}", r, f"=B{r}*{k}"])
    con, db, src = _book(tmp_path, fill)
    off = {c: s for (c, k), (s, _) in _issues(con).items() if k == "inconsistent_formula"}
    assert off == {"S!C4": "medium", "S!C6": "medium"}  # 3 of 5 follow the pattern: worth a look, not an alarm
    recs = {i["cell"]: i["recommendation"] for i in fixes.recommend(db, src)["issues"] if i["kind"] == "inconsistent_formula"}
    assert recs == {"S!C4": None, "S!C6": None}


def test_only_the_cells_in_a_loop_are_circular(tmp_path):
    def fill(ws):
        ws["A1"], ws["A2"], ws["A3"] = "=A2+1", "=A1+1", "=A2*2"  # A3 only reads the loop: its formula is fine
        ws["C1"] = "=C1+1"  # reads itself
    con, _, _ = _book(tmp_path, fill)
    assert sorted(c for (c, k) in _issues(con) if k == "cycle") == ["S!A1", "S!A2", "S!C1"]


def test_one_constant_is_one_issue_however_the_column_is_split(sample):
    # I13 breaks the price column into two groups; its own 1.12 is what makes it inconsistent, not a second issue
    assert sample.execute("SELECT cell_id, detail FROM issues WHERE kind = 'hardcoded_constant'").fetchall() == [
        ("Quote!I2", "literal 1.15 in =RC[-1]*1.15+Inputs!R6C2 (applies to 19 cells)")]


def test_unused_values_get_no_clear_this_cell_fix(tmp_path):
    src = make_quotation(tmp_path / "q.xlsx")
    db = build_ir(src, tmp_path / "q.db", verify=False).db_path
    orphans = [i for i in fixes.recommend(db, src)["issues"] if i["kind"] == "orphan"]
    assert {i["cell"] for i in orphans} == {"Inputs!B9", "Quote!E17"} and all(not i["recommendation"] for i in orphans)


def test_explanations_are_plain_and_concrete(sample):
    ex = Explainer(sample)
    detail = sample.execute("SELECT detail FROM issues WHERE cell_id = 'Quote!I13'").fetchone()[0]
    issue = {"cell": "Quote!I13", "kind": "inconsistent_formula", "detail": detail}
    en = ex.explain(issue, "en")
    assert en["title"] == "Inconsistent formula in a column"
    assert en["text"].startswith("Quote!I13 (Cover plate) is =H13*1.12+Inputs!$B$6, but the rest of the “Price” column "
                                 "would have =H13*1.15+Inputs!$B$6 here (19 of 20 formulas follow it).")
    assert en["fix"] == "Use the column's formula: =H13*1.15+Inputs!$B$6."
    assert en["impact"] == "It feeds 5 other cells, including Quote!J22 (Total · Margin), Report!B3 (Lowest margin)."
    zh = ex.explain(issue, "zh")
    assert "「Price」欄其他格在這裡會是 =H13*1.15+Inputs!$B$6" in zh["text"] and "RC[" not in zh["text"]
    unused = ex.explain({"cell": "Inputs!B9", "kind": "orphan", "detail": ""}, "en")
    assert unused["text"].startswith("Inputs!B9 (“Unused buffer”) holds 0.05, but no formula uses it")


def test_digest_puts_the_likely_mistakes_first(sample):
    d = digest(sample, "en")
    assert (d["issues_total"], d["likely_mistakes_total"]) == (7, 2)
    assert [x["cell"] for x in d["likely_mistakes"]] == ["Quote!I13", "Quote!G17"]
    # a chat renders Markdown: formulas are code, or their `*` would turn into emphasis
    assert "would have `=H13*1.15+Inputs!$B$6` here" in d["likely_mistakes"][0]["explanation"]
    assert {w["problem"]: w["count"] for w in d["worth_a_look"]} == {
        "Unused value": 2, "Constant hard-coded in formulas": 1, "Dynamic reference (INDIRECT / OFFSET)": 1,
        "Changes on every open (TODAY, NOW…)": 1}
