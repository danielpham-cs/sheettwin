"""Table detection on layouts beyond 'one row of text labels over numbers'."""

import json
import sqlite3

import pytest
from openpyxl import Workbook
from openpyxl.styles import Border, Font, PatternFill, Side

from sheetir import build_ir


@pytest.fixture
def run(tmp_path):
    cons = []

    def build(fill_sheet):
        wb = Workbook()
        ws = wb.active
        ws.title = "Data"
        fill_sheet(ws)
        n = len(cons)
        wb.save(tmp_path / f"t{n}.xlsx")
        res = build_ir(tmp_path / f"t{n}.xlsx", tmp_path / f"t{n}.db")
        con = sqlite3.connect(res.db_path)
        con.row_factory = sqlite3.Row
        cons.append(con)
        return con
    yield build
    for con in cons:
        con.close()


def tables(con):
    return [dict(r) for r in con.execute("SELECT * FROM tables ORDER BY table_id")]


def fields(con, table_id=1):
    return [dict(r) for r in con.execute("SELECT * FROM fields WHERE table_id=? ORDER BY col", (table_id,))]


def put(ws, rows, start=1):
    for i, row in enumerate(rows):
        for j, v in enumerate(row, start=1):
            if v is not None:
                ws.cell(start + i, j, v)


def test_year_headers(run):
    con = run(lambda ws: put(ws, [
        ["Region", 2023, 2024, 2025],
        ["North", 10, 12, 15],
        ["South", 8, 9, 11],
        ["East", 5, 7, 6],
    ]))
    (t,) = tables(con)
    assert (t["header_row"], t["row_start"], t["row_end"], t["key_col"]) == (1, 2, 4, 1)
    assert [f["header"] for f in fields(con)] == ["Region", "2023", "2024", "2025"]


def test_lone_number_next_to_label_is_not_a_header(run):
    # 'Discount | 2000' (an amount, not a year sequence) above more label/value pairs
    con = run(lambda ws: put(ws, [["Discount", 2000], ["Freight", 120], ["Tax", 0.05]]))
    assert tables(con) == []


def test_styled_all_text_table(run):
    def fill(ws):
        put(ws, [["Name", "Department", "Office"],
                 ["An", "Sales", "Taipei"],
                 ["Binh", "R&D", "Tainan"],
                 ["Chi", "Finance", "Taipei"]])
        for c in ws[1]:
            c.font = Font(bold=True)
            c.border = Border(bottom=Side(style="thin"))
    (t,) = tables(run(fill))
    assert (t["header_row"], t["row_end"], t["key_col"]) == (1, 4, 1)


def test_unstyled_all_text_block_is_not_a_table(run):
    con = run(lambda ws: put(ws, [["Name", "Department"], ["An", "Sales"], ["Binh", "R&D"]]))
    assert tables(con) == []


def test_styled_numeric_header(run):
    def fill(ws):
        put(ws, [["Size", 10, 20, 50],
                 ["S", 1.0, 1.9, 4.5],
                 ["M", 1.2, 2.3, 5.4],
                 ["L", 1.5, 2.8, 6.6]])
        for c in ws[1]:
            c.fill = PatternFill("solid", fgColor="DDDDDD")
    con = run(fill)
    (t,) = tables(con)
    assert t["header_row"] == 1 and t["row_end"] == 4
    assert [f["name"] for f in fields(con)] == ["size", "_10", "_20", "_50"]


def test_two_row_header_with_merged_groups(run):
    def fill(ws):
        put(ws, [["Region", "2024", None, "2025", None],
                 [None, "Q1", "Q2", "Q1", "Q2"],
                 ["North", 1, 2, 3, 4],
                 ["South", 5, 6, 7, 8],
                 ["East", 9, 10, 11, 12]])
        ws.merge_cells("A1:A2")
        ws.merge_cells("B1:C1")
        ws.merge_cells("D1:E1")
    con = run(fill)
    (t,) = tables(con)
    assert (t["header_top"], t["header_row"], t["row_start"], t["row_end"], t["key_col"]) == (1, 2, 3, 5, 1)
    assert [f["header"] for f in fields(con)] == ["Region", "2024 / Q1", "2024 / Q2", "2025 / Q1", "2025 / Q2"]
    assert [f["name"] for f in fields(con)] == ["region", "_2024_q1", "_2024_q2", "_2025_q1", "_2025_q2"]
    sem = con.execute("SELECT semantic FROM cells WHERE cell_id='Data!C4'").fetchone()[0]
    assert sem == 'data["South"]._2024_q2'


def test_unmerged_group_labels_span_to_the_right(run):
    con = run(lambda ws: put(ws, [
        [None, "Actual", None, "Budget", None],
        ["Item", "Qty", "Amount", "Qty", "Amount"],
        ["Pen", 1, 10, 2, 20],
        ["Ink", 3, 30, 4, 40],
    ]))
    (t,) = tables(con)
    assert t["header_top"] == 1
    assert [f["header"] for f in fields(con)] == ["Item", "Actual / Qty", "Actual / Amount", "Budget / Qty", "Budget / Amount"]


def test_title_above_header_is_not_a_group_header(run):
    def fill(ws):
        put(ws, [["Sales report 2025"], [None], ["Item", "Qty", "Price"],
                 ["Pen", 1, 10], ["Ink", 3, 30]])
        ws.merge_cells("A1:C1")
    (t,) = tables(run(fill))
    assert (t["header_top"], t["header_row"]) == (None, 3)

    def fill_adjacent(ws):
        put(ws, [["Sales report 2025"], ["Item", "Qty", "Price"], ["Pen", 1, 10], ["Ink", 3, 30]])
        ws.merge_cells("A1:C1")
    (t,) = tables(run(fill_adjacent))
    assert (t["header_top"], t["header_row"]) == (None, 2)


def test_form_field_above_header_is_not_a_group_header(run):
    con = run(lambda ws: put(ws, [
        ["Customer", "ACME"],
        ["Item", "Qty", "Price"], ["Pen", 1, 10], ["Ink", 3, 30],
    ]))
    (t,) = tables(con)
    assert (t["header_top"], t["header_row"]) == (None, 2)
    assert [f["header"] for f in fields(con)] == ["Item", "Qty", "Price"]


def test_title_block_of_form_fields_over_a_wider_table_is_not_its_header(run):
    # 'Label: | <text merged over B:D>' lines, group labels from the third column on, then a header twice as wide
    def fill(ws):
        put(ws, [["Date updated:", "January 2026"],
                 ["Created by:", "Research desk"],
                 ["Data website:", "https://example.com/data"],
                 ["Variable definitions:", "https://example.com/variables"],
                 [None, None, "Gross income based", "Net income based"],
                 ["Industry name", "Number of firms", "Gross margin", "Net margin", "Pre-tax margin",
                  "After-tax margin", "EBITDA/Sales", "R&D/Sales"],
                 ["Advertising", 52, 0.36, 0.01, 0.13, 0.10, 0.14, 0.03],
                 ["Aerospace", 79, 0.17, 0.05, 0.10, 0.09, 0.11, 0.04],
                 ["Air transport", 23, 0.25, 0.03, 0.06, 0.05, 0.10, 0.01],
                 ["Apparel", 37, 0.52, 0.04, 0.11, 0.10, 0.13, 0.02]])
        for r in range(1, 5):
            ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=4)
            ws.cell(r, 1).font = Font(bold=True)
            for c in (ws.cell(r, 1), ws.cell(r, 2)):
                c.fill = PatternFill("solid", fgColor="DDDDDD")
        ws.merge_cells("D5:F5")
        ws.merge_cells("G5:H5")  # merged and left empty
        for c in (ws["C5"], ws["D5"]):
            c.font = Font(bold=True)
        for c in ws[6]:
            c.border = Border(bottom=Side(style="thin"))
    con = run(fill)
    (t,) = tables(con)
    assert (t["header_top"], t["header_row"], t["row_start"], t["row_end"]) == (5, 6, 7, 10)
    assert (t["col_start"], t["col_end"], t["key_col"]) == (1, 8, 1)
    assert [f["header"] for f in fields(con)] == [
        "Industry name", "Number of firms", "Gross income based / Gross margin", "Net income based / Net margin",
        "Net income based / Pre-tax margin", "Net income based / After-tax margin", "EBITDA/Sales", "R&D/Sales"]


def test_styled_text_header_keeps_its_table_when_the_numbers_start_lower_down(run):
    # three rows of text under the header, numbers from the fourth on: the row over the numbers is no new header
    def fill(ws):
        put(ws, [["Batch", "Yield", "Scrap"],
                 ["B-01", "n/a", "n/a"],
                 ["B-02", "n/a", "n/a"],
                 ["B-03", "void", "void"],
                 ["B-04", 0.93, 12],
                 ["B-05", 0.95, 9],
                 ["B-06", 0.91, 15]])
        for c in ws[1]:
            c.font = Font(bold=True)
            c.border = Border(bottom=Side(style="thin"))
    con = run(fill)
    (t,) = tables(con)
    assert (t["header_top"], t["header_row"], t["row_start"], t["row_end"]) == (None, 1, 2, 7)
    assert (t["col_start"], t["col_end"]) == (1, 3)
    assert [f["header"] for f in fields(con)] == ["Batch", "Yield", "Scrap"]


def test_single_blank_row_inside_body(run):
    def fill(ws):
        put(ws, [["Item", "Qty", "Price", "Amount"],
                 ["Pen", 1, 10, None], ["Ink", 3, 30, None],
                 [None],
                 ["Pad", 2, 15, None], ["Cap", 5, 2, None]])
        for r in (2, 3, 5, 6):
            ws.cell(r, 4, f"=B{r}*C{r}")
    con = run(fill)
    (t,) = tables(con)
    assert (t["row_start"], t["row_end"]) == (2, 6)
    issues = con.execute("SELECT cell_id, kind FROM issues WHERE kind='missing_formula'").fetchall()
    assert issues == []  # the blank row is a gap, not a row missing its formula
    assert con.execute("SELECT semantic FROM cells WHERE cell_id='Data!D5'").fetchone()[0] == 'data["Pad"].amount'


def test_total_row_after_blank_row(run):
    def fill(ws):
        put(ws, [["Item", "Qty", "Price"], ["Pen", 1, 10], ["Ink", 3, 30], ["Pad", 2, 15],
                 [None], ["Total", "=SUM(B2:B4)", None]])
    (t,) = tables(run(fill))
    assert (t["row_end"], t["total_row"]) == (4, 6)


def test_blank_row_then_new_header_starts_a_new_table(run):
    con = run(lambda ws: put(ws, [
        ["Item", "Qty", "Price"], ["Pen", 1, 10], ["Ink", 3, 30],
        [None],
        ["Code", "Rate", "Limit"], ["A", 0.1, 100], ["B", 0.2, 200],
    ]))
    ts = tables(con)
    assert [(t["header_row"], t["row_end"]) for t in ts] == [(1, 3), (5, 7)]


def test_sections_separated_by_blank_rows_and_headings_stay_one_table(run):
    # statistical layout: a section heading in the stub column between blank rows
    con = run(lambda ws: put(ws, [
        [None, "2023", "2024"],
        [None, "$m", "$m"],
        ["Receipts", None, None],
        ["Taxes", 10, 12], ["Fees", 3, 4],
        [None],
        ["Payments", None, None],
        ["Wages", 7, 8], ["Rent", 2, 2],
    ]))
    (t,) = tables(con)
    # the stub column names the rows, though a blank row keeps it from being a strict key
    assert (t["header_row"], t["col_start"], t["row_end"], t["key_col"]) == (1, 1, 9, 1)
    assert [f["header"] for f in fields(con)][1:] == ["2023", "2024"]


def test_four_blank_rows_end_the_table(run):
    con = run(lambda ws: put(ws, [
        ["Item", "Qty", "Price"], ["Pen", 1, 10], ["Ink", 3, 30],
        [None], [None], [None], [None],
        ["Pad", 2, 15], ["Cap", 5, 2],
    ]))
    (t,) = tables(con)
    assert t["row_end"] == 3


def test_series_metadata_rows_belong_to_the_header(run):
    # time-series layout: descriptor rows above the series IDs, dates down the first column
    con = run(lambda ws: put(ws, [
        [None, "Wages; Total", "Wages; Public"],
        ["Unit", "Percent", "Percent"],
        ["Frequency", "Quarter", "Quarter"],
        ["Series ID", "A01", "A02"],
        ["Q1", 1.1, 0.9], ["Q2", 1.2, 1.0], ["Q3", 1.0, 0.8],
    ]))
    (t,) = tables(con)
    assert (t["header_top"], t["header_row"], t["row_end"]) == (1, 4, 7)


def test_stub_column_without_header_joins_the_table(run):
    con = run(lambda ws: put(ws, [
        [None, "Earners", "Income"],
        ["North", 10, 100], ["South", 8, 90], ["East", 5, 70],
    ]))
    (t,) = tables(con)
    assert (t["col_start"], t["key_col"]) == (1, 1)


def test_spacer_column_does_not_split_a_wide_table(run):
    con = run(lambda ws: put(ws, [
        ["Country", "Men", "Women", None, "Men", "Women"],
        ["FR", 1, 2, None, 3, 4], ["DE", 5, 6, None, 7, 8], ["IT", 9, 10, None, 11, 12],
    ]))
    (t,) = tables(con)
    assert (t["col_start"], t["col_end"]) == (1, 6)


def test_formula_columns_raise_confidence(run):
    def fill(formulas):
        def f(ws):
            put(ws, [["Item", "Grade", "Score"], ["Pen", "A", 1], ["Ink", "B", 0], ["Pad", "A", 1]])
            if formulas:
                for r in (2, 3, 4):
                    ws.cell(r, 3, f'=IF(B{r}="A",1,0)')
        return f
    (typed,) = tables(run(fill(False)))
    con = run(fill(True))
    (computed,) = tables(con)
    assert computed["confidence"] > typed["confidence"]
    assert fields(con)[2]["kind"] == "derived"


def test_confidence_is_stored(run):
    con = run(lambda ws: put(ws, [["Item", "Qty"], ["Pen", 1], ["Ink", 3]]))
    (t,) = tables(con)
    assert 0.7 <= t["confidence"] <= 1.0


# ---- statements: blocks side by side, a blank row under the header, a label column, a total with rows after it ------

def issues(con, *kinds):
    marks = ",".join("?" * len(kinds))
    return [tuple(r) for r in con.execute(
        f"SELECT cell_id, kind FROM issues WHERE kind IN ({marks}) ORDER BY cell_id", kinds)]


def names(con, *cells):
    marks = ",".join("?" * len(cells))
    return dict(con.execute(f"SELECT a1, semantic FROM cells WHERE a1 IN ({marks})", cells).fetchall())


COLUMN_RULES = ("inconsistent_formula", "missing_formula", "hardcoded_in_formula_column")


def test_total_row_followed_by_a_check_figure_ends_the_table(run):
    def fill(ws):
        put(ws, [["Hospital", "Q1", "Q2", "Year"],
                 ["North", 1, 2, "=B2+C2"], ["South", 3, 4, "=B3+C3"], ["West", 5, 6, "=B4+C4"],
                 ["Total", "=SUM(B2:B4)", "=SUM(C2:C4)", "=SUM(D2:D4)"],
                 [None, None, None, "=D5-21"]])  # a check under the total
    con = run(fill)
    (t,) = tables(con)
    assert (t["row_end"], t["total_row"]) == (4, 5)
    assert issues(con, *COLUMN_RULES) == []  # the total and the check are no rows of the 'Year' column
    assert names(con, "D5") == {"D5": "data.total.year"}


def test_rows_after_the_total_stay_in_the_table_when_they_are_full_rows(run):
    con = run(lambda ws: put(ws, [
        ["Item", "Q1", "Q2"], ["Pen", 1, 2], ["Ink", 3, 4], ["Subtotal", "=SUM(B2:B3)", "=SUM(C2:C3)"],
        ["Pad", 5, 6], ["Cap", 7, 8]]))
    (t,) = tables(con)
    assert (t["row_end"], t["total_row"]) == (6, None)


def test_header_parted_from_its_values_by_a_blank_row(run):
    # years over quarters, a blank row, then the statement's lines
    con = run(lambda ws: put(ws, [
        [None, "1999", None, "2000", None],
        ["Income statement", "Q1", "Q2", "Q1", "Q2"],
        [None],
        ["Net sales", 10, 11, 12, 13], ["Cost of goods", 4, 5, 6, 7], ["Gross profit", 6, 6, 6, 6],
    ]))
    (t,) = tables(con)
    assert (t["header_top"], t["header_row"], t["row_end"], t["col_start"], t["key_col"]) == (1, 2, 6, 1, 1)
    assert [f["header"] for f in fields(con)][1:] == ["1999 / Q1", "1999 / Q2", "2000 / Q1", "2000 / Q2"]
    assert names(con, "D5") == {"D5": 'data["Cost of goods"]._2000_q1'}
    assert issues(con, "missing_formula") == []


def test_units_row_over_a_blank_row_is_not_the_header(run):
    con = run(lambda ws: put(ws, [
        [None, "2023", "2024"],
        [None, "$m", "$m"],
        [None],
        ["Taxes", 10, 12], ["Fees", 3, 4], ["Rent", 2, 2],
    ]))
    (t,) = tables(con)
    assert t["header_row"] == 1
    assert [f["header"] for f in fields(con)][1:] == ["2023", "2024"]


def test_label_of_one_value_starts_no_table(run):
    # 'IRR =' | value pairs next to a heading must not be read as a header row over the lines below them
    con = run(lambda ws: put(ws, [
        ["Investment measures", None, None],
        ["Summary", "NPV =", 47928],
        ["Check", "IRR =", 0.18],
        ["Result", "ROC =", 0.21],
    ]))
    assert tables(con) == []


def test_headed_columns_across_a_spacer_join_the_table(run):
    # every second column is an empty spacer; a run of header cells is found only for the last two columns
    con = run(lambda ws: put(ws, [
        ["Hospital", None, "Original", None, "Corrected", None, "Change", "Share"],
        ["North", None, 10, None, 12, None, 2, 0.2], ["South", None, 20, None, 21, None, 1, 0.05],
        ["West", None, 30, None, 33, None, 3, 0.1], ["East", None, 40, None, 40, None, 0, 0.0],
    ]))
    (t,) = tables(con)
    assert (t["col_start"], t["col_end"], t["key_col"]) == (1, 8, 1)
    assert [f["header"] for f in fields(con)] == ["Hospital", "col_2", "Original", "col_4", "Corrected", "col_6",
                                                  "Change", "Share"]
    assert names(con, "E3") == {"E3": 'data["South"].corrected'}


def test_sparse_block_and_its_label_column_join_the_table_on_their_side(run):
    # two statements side by side, each with its own label column; the second one's last year has one quarter only
    def fill(ws):
        put(ws, [
            ["Assets", "Q1", "Q2", None, "Income", None, "Q1", "Q2", None, "Q1", "Q2", "Q3"],
            ["Cash", 1, 2, None, "Net sales", None, 5, 6, None, 9, None, None],
            ["Stock", 3, 4, None, "Cost", None, 7, 8, None, 4, None, None],
            ["Plant", 5, 6, None, "Profit", None, 9, 1, None, 5, None, None],
            ["Land", 7, 8, None, "Tax", None, 2, 3, None, 1, None, None],
        ])
    left, right = tables(run(fill))
    assert (left["col_start"], left["col_end"], left["key_col"]) == (1, 3, 1)
    assert (right["col_start"], right["col_end"], right["key_col"]) == (5, 12, 5)


def test_lower_part_of_a_block_is_not_a_table_of_its_own(run):
    # the right-hand block stops for four rows; its last rows start under figures with a line below them
    def fill(ws):
        put(ws, [["Item", "Q1", "Q2", None, "Q3", "Q4"]]
            + [[f"Line {i}", i, i + 1, None, i + 2, i + 3] for i in range(1, 4)]
            + [[f"Line {i}", i, i + 1] for i in range(4, 8)]
            + [[f"Line {i}", i, i + 1, None, i + 2, i + 3] for i in range(8, 11)])
        for c in (5, 6):
            ws.cell(9, c).border = Border(bottom=Side(style="thin"))
    (t,) = tables(run(fill))
    assert (t["col_start"], t["col_end"], t["header_row"], t["row_end"]) == (1, 6, 1, 11)


def test_group_labels_over_blocks_side_by_side(run):
    # one merged year over each block: over a single block it could be a title, over the whole table it is a group
    def fill(ws):
        put(ws, [[None, "1999", None, None, "2000", None],
                 ["Item", "Q1", "Q2", None, "Q1", "Q2"],
                 ["Sales", 1, 2, None, 3, 4], ["Costs", 5, 6, None, 7, 8], ["Tax", 9, 1, None, 2, 3]])
        ws.merge_cells("B1:C1")
        ws.merge_cells("E1:F1")
    con = run(fill)
    (t,) = tables(con)
    assert (t["header_top"], t["header_row"], t["col_end"]) == (1, 2, 6)
    assert [f["header"] for f in fields(con)] == ["Item", "1999 / Q1", "1999 / Q2", "col_4", "2000 / Q1", "2000 / Q2"]


def test_label_written_over_two_rows(run):
    con = run(lambda ws: put(ws, [
        [None, "Amount", "Totals"],
        ["Month", "in Dispute", "by Month"],
        ["Jan", 10, 10], ["Feb", 20, 30], ["Mar", 5, 35],
    ]))
    (t,) = tables(con)
    assert (t["header_top"], t["header_row"]) == (1, 2)
    assert [f["header"] for f in fields(con)] == ["Month", "Amount / in Dispute", "Totals / by Month"]


def test_merged_group_label_covers_only_the_columns_it_was_merged_over(run):
    def fill(ws):
        put(ws, [[None, "Cost of capital", None, None, "Debt ratio", None],
                 ["Industry", "Low", "High", "Beta", "Low", "High"],
                 ["Steel", 1, 2, 0.9, 3, 4], ["Retail", 3, 4, 1.1, 5, 6], ["Banks", 5, 6, 0.7, 7, 8]])
        ws.merge_cells("B1:C1")
        ws.merge_cells("E1:F1")
    con = run(fill)
    assert [f["header"] for f in fields(con)] == ["Industry", "Cost of capital / Low", "Cost of capital / High", "Beta",
                                                  "Debt ratio / Low", "Debt ratio / High"]


def test_rows_are_named_after_a_label_column_with_repeats_and_blanks(run):
    con = run(lambda ws: put(ws, [
        ["Line", "2023", "2024"],
        ["Net sales ", 10, 12], ["Others", 1, 2], ["Cost of goods", 4, 5], ["Others", 2, 2],
        [None, 3, 4], ["Tax", 1, 1], ["Net income", 2, 3],
    ]))
    (t,) = tables(con)
    assert t["key_col"] == 1
    got = names(con, "B2", "B3", "B5", "B6")
    assert got == {"B2": 'data["Net sales"]._2023', "B3": 'data["Others"]._2023', "B5": 'data["Others_2"]._2023',
                   "B6": 'data["4"]._2023'}


def test_subtotals_and_empty_rows_inside_a_formula_column_are_not_flagged(run):
    def fill(ws):
        put(ws, [["Item", "Qty", "Price", "Amount"],
                 ["Pen", 1, 10, "=B2*C2"], ["Ink", 3, 30, "=B3*C3"], ["Pad", 2, 15, "=B4*C4"],
                 ["Office", None, None, "=SUM(D2:D4)"],     # a subtotal of the rows above it
                 ["Later", None, None, None],               # nothing to multiply on this row
                 ["Cap", 5, 2, "=B7*C7"], ["Box", 4, 3, "=B8*C8"]])
    con = run(fill)
    assert issues(con, *COLUMN_RULES) == []


def test_row_that_differs_the_same_way_in_every_column_is_not_flagged(run):
    def fill(ws):
        put(ws, [["Line", "Q1", "Q2", "Q3", "Q4"]]
            + [[f"L{r}", *(f"={c}{r + 10}*2" for c in "BCDE")] for r in range(2, 6)]
            + [["Margin", "=B2/B5", "=C2/C5", "=D2/D5", "=E2/E5"]]
            + [[f"L{r}", *(f"={c}{r + 10}*2" for c in "BCDE")] for r in range(7, 9)])
        for r in range(12, 19):
            for c in range(2, 6):
                ws.cell(r + 10, c, r * c)
    con = run(fill)
    assert issues(con, "inconsistent_formula") == []


def test_opening_value_a_running_column_starts_from_is_not_flagged(run):
    def fill(ws):
        put(ws, [["Day", "In", "Out", "Balance"],
                 ["Opening", None, None, 100],
                 ["Mon", 5, 2, "=D2+B3-C3"], ["Tue", 1, 4, "=D3+B4-C4"], ["Wed", 6, 1, "=D4+B5-C5"],
                 ["Thu", 2, 2, "=D5+B6-C6"]])
    con = run(fill)
    assert issues(con, "hardcoded_in_formula_column") == []

    def fill_typed_over(ws):
        fill(ws)
        ws["D5"] = 107
    assert issues(run(fill_typed_over), "hardcoded_in_formula_column") == [("Data!D5", "hardcoded_in_formula_column")]


def _projection(ws):
    """A projection laid out as a statement: periods 0-4 across (read by a formula), line items down, the first rows
    filling only year 0, section headings and blank rows inside, and a block of measures below."""
    put(ws, [
        ["Lifetime", 3],
        [],
        [None, 0, 1, 2, 3, 4],
        ["INITIAL INVESTMENT"],
        ["Investment", 1000],
        ["Tax credit", 100],
        [],
        ["OPERATING CASHFLOWS"],
        ["Lifetime index", None, "=IF(C3>$B$1,0,1)", "=IF(D3>$B$1,0,1)", "=IF(E3>$B$1,0,1)", "=IF(F3>$B$1,0,1)"],
        ["Revenues", None, 500, "=C10*1.1", "=D10*1.1", "=E10*1.1"],
        ["Cash flow", "=-B5+B6", "=C10*C9", "=D10*D9", "=E10*E9", "=F10*F9"],
        [],
        [None, "NPV =", "=SUM(B11:F11)"],
    ])


def test_period_numbers_over_line_items_head_a_table(run):
    con = run(_projection)
    (t,) = tables(con)
    assert (t["header_row"], t["row_start"], t["row_end"], t["col_start"], t["col_end"], t["key_col"]) == (3, 4, 11, 1, 6, 1)
    assert json.loads(t["gap_rows"]) == [4, 7, 8]
    assert [f["header"] for f in fields(con)][1:] == ["0", "1", "2", "3", "4"]
    assert names(con, "C10", "B5")["C10"].endswith('["Revenues"]._1')
    assert issues(con, *COLUMN_RULES) == []


def test_row_of_counts_without_line_items_heads_no_table(run):
    con = run(lambda ws: put(ws, [[None, 0, 1, 2, 3], [None, 5, 6, 7, 8], [None, 1, 2, 3, 4]]))
    assert tables(con) == []


def test_table_is_named_after_the_title_over_its_empty_corner(run):
    def fill(ws):
        _projection(ws)
        put(ws, [["GROWTH"], [None, 1, 2, 3, 4], ["Revenues", 0.1, 0.1, 0.1, 0.1], ["Costs", 0.05, 0.05, 0.05, 0.05]],
            start=15)
    con = run(fill)
    assert [t["name"] for t in tables(con)] == ["data", "data_growth"]


# ---- 'label | value' pairs side by side (a form or calculator) --------------------------------------------------------

def test_pairs_side_by_side_name_each_value_after_the_label_on_its_left(run):
    def fill(ws):
        ws["B1"] = "ECONOMIC CALCULATOR FOR FIRM VERSUS NON-FIRM PURCHASE"
        ws.merge_cells("B1:I1")
        pairs = [("Current Hour =", 8, "Next Hour =", "=E2+1"),
                 ("Enter Local Generation Avail:", 540, "Projected Control Area Load:", 780),
                 ("Enter Remote Generation:", 650, "PNM Contingent:", 43),
                 ("Firm Purchases into EPE:", 0, "TNP Firm:", 25),
                 ("Non-Firm Purchases into EPE:", 0, "IID Firm + Contingent:", 148),
                 ("SPS Firm:", 0, "Firm Sales:", 130),
                 (None, 0, "Non-Firm Sales:", 0),
                 ("Total Generation for Load:", "=+SUM(E3:E7)", "Total Load Next Hour:", "=SUM(I3:I8)"),
                 (None, None, None, None),
                 ("Enter Total Spin Required:", 75, "PNM Contract:", 53),
                 ("Spin Required:", "=E11/2", "IID Firm Contract:", 100),
                 ("Non-Spin Required:", "=E11-E12", "TNP Contract:", 25)]
        for i, (a, b, c, d) in enumerate(pairs, start=2):
            for col, v in ((4, a), (5, b), (8, c), (9, d)):
                if v is not None:
                    ws.cell(i, col, v)
    con = run(fill)
    got = {a1: n.split('"')[1] for a1, n in names(con, "E3", "I3", "E9", "I9", "E12", "I12").items()}
    assert got == {"E3": "Enter Local Generation Avail:", "I3": "Projected Control Area Load:",
                   "E9": "Total Generation for Load:", "I9": "Total Load Next Hour:",
                   "E12": "Spin Required:", "I12": "IID Firm Contract:"}


def test_text_columns_under_their_own_headers_keep_one_row_name(run):
    con = run(lambda ws: put(ws, [["Product", "Price", "Supplier", "Qty"],
                                  ["Bolt", 1.5, "Acme", 10], ["Nut", 0.5, "Bolts Inc", 20],
                                  ["Washer", 0.2, "Fasten Co", 30], ["Screw", 0.7, "Metal Ltd", 40]]))
    got = names(con, "B2", "D2", "D5")
    assert got == {"B2": 'data["Bolt"].price', "D2": 'data["Bolt"].qty', "D5": 'data["Screw"].qty'}
