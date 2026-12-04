"""The workbook's own formatting, kept for the Sheets view's Excel look (sheetir.formatting)."""

import json
import sqlite3

import pytest
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.styles.colors import Color

from sheetir.build import build_ir
from sheetir.formatting import theme_colors


@pytest.fixture
def formatted(tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.title = "Quote"
    ws["A1"] = "Quotation"
    ws.merge_cells("A1:D1")
    ws["A1"].font = Font(bold=True, size=14, color="FFFFFF")
    ws["A1"].fill = PatternFill("solid", fgColor="1F4E78")
    ws["A1"].alignment = Alignment(horizontal="center")
    header = PatternFill("solid", fgColor=Color(theme=4, tint=0.7999816888943144))  # Accent 1, lighter 80%
    for a1, text in (("A3", "Item"), ("B3", "Qty"), ("C3", "Price"), ("D3", None)):  # D3: formatted, empty
        ws[a1] = text
        ws[a1].fill = header
        ws[a1].border = Border(bottom=Side("medium", color="000000"))
    ws["A4"], ws["B4"], ws["C4"] = "Bolt", 3, 1.5
    ws["C4"].number_format = "#,##0.00"
    ws["A5"] = "A note longer than its column"
    ws["A5"].alignment = Alignment(wrap_text=True, vertical="top", indent=1)
    ws["H40"].fill = PatternFill("solid", fgColor="FF0000")  # beyond the data: not kept
    ws.column_dimensions["A"].width = 20
    ws.column_dimensions["D"].hidden = True
    ws.row_dimensions[1].height = 30
    ws.freeze_panes = "A4"
    ws.sheet_view.showGridLines = False
    wb.save(tmp_path / "f.xlsx")
    return build_ir(tmp_path / "f.xlsx", tmp_path / "f.db", verify=False).db_path


def _styles(db):
    con = sqlite3.connect(db)
    specs = {sid: json.loads(spec) for sid, spec in con.execute("SELECT style_id, spec FROM styles")}
    at = {(r, c): specs[s] for r, c, s in con.execute("SELECT row, col, style_id FROM cell_styles WHERE sheet = 'Quote'")}
    layout = json.loads(con.execute("SELECT spec FROM sheet_layout WHERE sheet = 'Quote'").fetchone()[0])
    return at, layout


def test_cells_keep_their_fonts_fills_borders_and_alignment(formatted):
    at, _ = _styles(formatted)
    assert at[(1, 1)] == {"b": 1, "size": 14.0, "color": "#ffffff", "fill": "#1f4e78", "h": "center"}
    head = at[(3, 1)]
    assert head["bb"] == ["medium", "#000000"]
    # a theme color with its tint: openpyxl's default theme has Accent 1 = 4F81BD, which Excel shows 80% lighter as
    # DCE6F1 (its integer arithmetic rounds a unit differently)
    got = [int(head["fill"][i:i + 2], 16) for i in (1, 3, 5)]
    assert all(abs(g - e) <= 1 for g, e in zip(got, (0xDC, 0xE6, 0xF1)))
    assert at[(3, 4)] == head  # an empty cell keeps its formatting inside the data
    assert at[(5, 1)] == {"wrap": 1, "v": "top", "indent": 1}
    assert (40, 8) not in at and (4, 3) not in at  # beyond the data; a number format is not a style here


def test_sheet_layout(formatted):
    _, layout = _styles(formatted)
    assert layout["cols"] == {"1": 140} and layout["col_px"] == 64  # width 20 as stored: Excel draws 140 pixels
    assert layout["hidden_cols"] == [4] and layout["rows"] == {"1": 40} and layout["row_px"] == 20
    assert layout["freeze"] == [3, 0] and layout["grid"] is False and layout["font"] == ["Calibri", 11.0]


def test_theme_colors():
    colors = theme_colors(Workbook())
    assert colors[:5] == ["FFFFFF", "000000", "EEECE1", "1F497D", "4F81BD"]  # lt1, dk1, lt2, dk2, accent1
