"""A total whose range stops short of the values right next to it (Excel's "formula omits adjacent cells"), found
without the false alarms that rule is known for: the issue, its fix, its explanation and its excerpt."""

import sqlite3

import pytest
from openpyxl import Workbook

from sheetir import fixes
from sheetir.build import build_ir
from sheetir.explain import Explainer
from sheetir.issue_view import GridBuilder, twin_values

KIND = "range_omits_adjacent"


def _book(tmp_path, fill):
    wb = Workbook()
    ws = wb.active
    ws.title = "S"
    fill(ws)
    src = tmp_path / "b.xlsx"
    wb.save(src)
    db = build_ir(src, tmp_path / "b.db", verify=False).db_path
    return sqlite3.connect(db), db, src


def _omissions(con):
    return {c: (s, d) for c, s, d in con.execute("SELECT cell_id, severity, detail FROM issues WHERE kind = ?", (KIND,))}


def _fix(db, src, cell):
    return next(i for i in fixes.recommend(db, src)["issues"] if i["kind"] == KIND and i["cell"] == cell)["recommendation"]


def gas_model(ws):
    # Enron's Southpoint gas model: I34 = SUM(I9:I33) leaves out I8, which holds the same formula as I9:I31
    ws.append(["Hour", "MW", "HR", "Gas"])
    for r in range(2, 8):
        ws.append([f"he{r}", 400 + 10 * r, 7, f"=B{r}*C{r}"])
    ws["D9"] = "=SUM(D3:D8)"


def late_item(ws):
    ws.append(["Item", "Cost"])
    for name, v in (("rent", 1200), ("power", 300), ("water", 80), ("internet", 45)):
        ws.append([name, v])
    ws.append(["repairs", 260])  # row 6, added after the total was written
    ws.append(["Total", "=SUM(B2:B5)"])


def half_year(ws):
    ws.append(["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Half year"])
    ws.append(["Sales", 10, 20, 30, 40, 50, 60, "=SUM($B$2:$D$2)"])


def test_a_total_that_skips_the_first_row_of_its_column_is_found(tmp_path):
    con, db, src = _book(tmp_path, gas_model)
    assert _omissions(con) == {"S!D9": ("high", ("SUM(D3:D8) leaves out D2, next to its range and like the cells it "
                                                 "adds; D2:D8 would include it"))}
    assert _fix(db, src, "S!D9") == {"type": "widen_range", "params": {"from": "D3:D8", "to": "D2:D8"},
                                     "edits": {"S!D9": "=SUM(D2:D8)"}}


def test_a_value_added_between_a_range_and_its_total_is_found(tmp_path):
    con, db, src = _book(tmp_path, late_item)
    assert _omissions(con) == {"S!B7": ("high", ("SUM(B2:B5) leaves out B6, next to its range and like the cells it "
                                                 "adds; B2:B6 would include it"))}
    assert _fix(db, src, "S!B7")["edits"] == {"S!B7": "=SUM(B2:B6)"}
    # one cause, one issue: the value the total leaves out is not also reported as unused
    assert not con.execute("SELECT 1 FROM issues WHERE cell_id = 'S!B6'").fetchall()


def test_the_values_left_out_are_followed_to_the_total_and_anchors_are_kept(tmp_path):
    con, db, src = _book(tmp_path, half_year)
    assert _omissions(con) == {"S!H2": ("high", ("SUM(B2:D2) leaves out E2:G2, next to its range and like the cells "
                                                 "it adds; B2:G2 would include them"))}
    assert _fix(db, src, "S!H2")["edits"] == {"S!H2": "=SUM($B$2:$G$2)"}


def test_a_range_of_one_cell_is_a_range_too(tmp_path):
    # Enron's HPLN0601: G28 = SUM(G25:G25) leaves out G26, the block's next value
    def fill(ws):
        ws.append(["Pipe", "Volume"])
        ws.append(["north", 0])
        ws.append(["south", 13])
        ws["A5"], ws["B5"] = "Total", "=SUM(B2:B2)"
    con, db, src = _book(tmp_path, fill)
    assert _omissions(con) == {"S!B5": ("high", ("SUM(B2:B2) leaves out B3, next to its range and like the cells it "
                                                 "adds; B2:B3 would include it"))}
    assert _fix(db, src, "S!B5")["edits"] == {"S!B5": "=SUM(B2:B3)"}


def running_total(ws):
    ws.append(["Day", "Amount", "So far"])
    for r in range(2, 8):
        ws.append([f"d{r}", r * 10, f"=SUM($B$2:B{r})"])  # not in line with what it adds


def year_header(ws):
    ws.append(["Region", 2024])  # a year typed as a number heads the column
    for r, v in zip(range(2, 6), (120, 80, 45, 300)):
        ws.append([f"r{r}", v])
    ws.append(["Total", "=SUM(B2:B5)"])


def subtotals(ws):
    ws.append(["Item", "Cost"])
    for name, v in (("a", 10), ("b", 20), ("c", 30)):
        ws.append([name, v])
    ws.append(["Subtotal A", "=SUM(B2:B4)"])
    for name, v in (("d", 40), ("e", 50)):
        ws.append([name, v])
    ws.append(["Subtotal B", "=SUM(B6:B7)"])  # B5 above its range is the other block's subtotal
    ws.append(["Total", "=B5+B8"])


def added_back(ws):
    ws.append(["Item", "Cost"])
    for r, v in zip(range(2, 6), (120, 80, 45, 300)):
        ws.append([f"i{r}", v])
    ws.append(["Shipping", 50])
    ws.append(["Goods", "=SUM(B2:B5)"])
    ws.append(["Total", "=B7+B6"])  # shipping is left out of the goods on purpose and added here


def last_three_years(ws):
    ws.append(["", "2019", "2020", "2021", "2022", "2023", "Last 3 years"])
    ws.append(["Sales", 100, 110, 125, 140, 150, "=AVERAGE(D2:F2)"])
    ws.append(["Growth", None, "=C2/B2-1", "=D2/C2-1", "=E2/D2-1", "=F2/E2-1"])  # C2, before the range, is used


def in_another_argument(ws):
    ws.append(["Item", "Cost"])
    for r, v in zip(range(2, 7), (120, 80, 45, 300, 60)):
        ws.append([f"i{r}", v])
    ws.append(["Total", "=SUM(B2:B5,B6)"])


def lookup(ws):
    ws.append(["Code", "Rate"])
    for k, v in (("A", 1.1), ("B", 1.2), ("C", 1.3), ("D", 1.4), ("E", 1.5)):
        ws.append([k, v])
    ws["D2"] = '=VLOOKUP("C",A2:B5,2,FALSE)'


def blank_row_between(ws):
    ws.append(["Item", "Cost"])
    for r, v in zip(range(2, 5), (10, 20, 30)):
        ws.append([f"i{r}", v])
    ws["A6"], ws["B6"] = "other", 99  # row 5 is blank: B6 is not next to the range
    ws["A8"], ws["B8"] = "Total", "=SUM(B2:B4)"


def picks_its_lines(ws):
    ws.append(["Line", "MW"])
    for r, v in zip(range(2, 9), (50, 60, 70, 80, 90, 100, 110)):
        ws.append([f"l{r}", v])
    ws.append(["Net", "=-SUM(B2:B3)+SUM(B5:B7)"])  # not the total of a block: it picks the lines it nets


def skips_a_column_on_purpose(ws):
    ws.append(["", "Mon", "Tue", "Wed", "Hold", "Thu", "Fri", "Total"])
    ws.append(["Volume", 10, 20, 30, 99, 40, 50, "=SUM(B2:D2,F2:G2)"])  # E2, between its ranges, is skipped


def row_attributes(ws):
    ws.append(["Deal", "Volume", "Price", "Day 1", "Day 2", "Day 3", "Total"])
    ws.append(["d1", 500, 3, 10, 20, 30, "=SUM(D2:F2)"])  # what precedes a row's days describes the row


def next_block(ws):
    ws.append(["Deal", "MWh"])
    for r, v in zip(range(2, 8), (10, 20, 30, 40, 50, 60)):
        ws.append([f"d{r}", v])
    ws["A9"], ws["B9"] = "Block 1", "=SUM(B2:B4)"
    ws["A10"], ws["B10"] = "Block 2", "=SUM(B5:B7)"  # rows 5 to 7 are the next block's


def test_a_value_only_a_column_total_or_a_grand_total_reads_is_still_left_out(tmp_path):
    # Enron's EPE_MAY_2002: AE18 = SUM(M18:Q18,V18:V18) leaves out W18:X18, though the row's grand total AC18 and the
    # columns' totals read them
    def fill(ws):
        ws.append(["Region", "Q1", "Q2", "Q3", "Q4", "Year", "All"])
        for r, name in zip(range(2, 5), ("north", "south", "east")):
            ws.append([name, 10 * r, 11 * r, 12 * r, 13 * r, f"=SUM(B{r}:D{r})", f"=SUM(B{r}:E{r})"])
        ws.append(["Total", "=SUM(B2:B4)", "=SUM(C2:C4)", "=SUM(D2:D4)", "=SUM(E2:E4)"])
    con, _, _ = _book(tmp_path, fill)
    assert set(_omissions(con)) == {"S!F2", "S!F3", "S!F4"}
    assert _omissions(con)["S!F2"][1].startswith("SUM(B2:D2) leaves out E2,")


@pytest.mark.parametrize("fill", [running_total, year_header, subtotals, added_back, last_three_years,
                                  in_another_argument, lookup, blank_row_between, picks_its_lines,
                                  skips_a_column_on_purpose, row_attributes, next_block])
def test_no_false_alarm(tmp_path, fill):
    con, _, _ = _book(tmp_path, fill)
    assert _omissions(con) == {}


def test_the_omission_is_explained_in_plain_words(tmp_path):
    con, _, _ = _book(tmp_path, late_item)
    (_, detail), = _omissions(con).values()
    issue = {"cell": "S!B7", "kind": KIND, "detail": detail}
    en = Explainer(con).explain(issue, "en")
    assert en["title"] == "Range leaves out an adjacent value"
    assert "computes SUM over B2:B5 and leaves out S!B6 (260) right next to it" in en["text"]
    assert en["fix"] == "Widen the range to B2:B6."
    zh = Explainer(con).explain(issue, "zh")
    assert zh["title"] == "範圍漏掉相鄰的值"
    assert "卻漏掉緊鄰的 S!B6（260）" in zh["text"] and zh["fix"] == "把範圍擴大到 B2:B6。"


def test_several_values_left_out_are_counted(tmp_path):
    con, _, _ = _book(tmp_path, half_year)
    (_, detail), = _omissions(con).values()
    en = Explainer(con).explain({"cell": "S!H2", "kind": KIND, "detail": detail}, "en")
    assert "leaves out S!E2:G2 (3 cells) right next to it" in en["text"] and en["fix"] == "Widen the range to B2:G2."


def test_the_excerpt_shows_the_values_left_out_beside_the_edge_of_the_range(tmp_path):
    con, db, _ = _book(tmp_path, gas_model)
    (_, detail), = _omissions(con).values()
    g = GridBuilder(con, twin_values(db)).grid({"cell": "S!D9", "kind": KIND, "detail": detail})
    assert (g["mode"], g["rows"], [c["letter"] for c in g["cols"]]) == ("window", [2, 3, 4, 9], ["A", "D"])
    assert g["marks"] == {"D9": "bad", "D2": "ref_good"}
    assert g["highlight"] == ["D3:D8"]


def test_the_excerpt_of_a_row_total_shows_the_columns_left_out(tmp_path):
    con, db, _ = _book(tmp_path, half_year)
    (_, detail), = _omissions(con).values()
    g = GridBuilder(con, twin_values(db)).grid({"cell": "S!H2", "kind": KIND, "detail": detail})
    assert (g["rows"], [c["letter"] for c in g["cols"]]) == ([2], ["A", "D", "E", "F", "H"])
    assert g["marks"] == {"H2": "bad", "E2": "ref_good", "F2": "ref_good"}
    assert g["highlight"] == ["$B$2:$D$2"]
