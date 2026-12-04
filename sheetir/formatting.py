"""The workbook's own formatting, so the Sheets view can draw a sheet the way Excel does.

Read from openpyxl's view of the file when it is parsed and stored in the IR (tables styles, cell_styles,
sheet_layout); nothing here feeds the analysis. A style lists only what differs from Excel's defaults, colors resolved
to #rrggbb (theme colors with their tint, indexed colors):

    b, i, s       bold, italic, strike-through       u        underline: "single" or "double"
    font, size    font name, size in points          color    text color
    fill          background color                   h, v     horizontal / vertical alignment, as Excel names them
    wrap, indent  wrap text, indent level            rot      text rotation, degrees
    bl br bt bb   left, right, top, bottom border: [style, color], the style as Excel names it (thin, medium, ...)

A sheet's layout: col_px and row_px (default column width and row height, pixels), cols and rows ({index: pixels} where
they differ), hidden_cols and hidden_rows, freeze ([rows, cols] kept in view), grid (gridlines shown), font ([name,
size] of the default font).

Formatting is kept within a sheet's data (the rows and columns that hold a value or a merged range): a header's fill
or a table's borders on empty cells are drawn, a format applied to whole columns down to the end of the sheet is not.
Conditional formatting, pattern fills other than solid (drawn in their foreground color), and pictures are left out.
"""

from __future__ import annotations

import colorsys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from openpyxl.styles.colors import COLOR_INDEX
from openpyxl.styles.fills import GradientFill
from openpyxl.utils import column_index_from_string, coordinate_to_tuple

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_SCHEME = ("dk1", "lt1", "dk2", "lt2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6", "hlink",
           "folHlink")
_OFFICE = ("000000", "FFFFFF", "44546A", "E7E6E6", "4472C4", "ED7D31", "A5A5A5", "FFC000", "5B9BD5", "70AD47", "0563C1",
           "954F72")
_THEME_ORDER = (1, 0, 3, 2, 4, 5, 6, 7, 8, 9, 10, 11)  # theme index n is _SCHEME[_THEME_ORDER[n]]: lt1, dk1, lt2, dk2, ...
DIGIT_PX = 7  # the widest digit of Calibri 11, Excel's unit of column width
MAX_STYLED = 300_000  # cells with a style kept per workbook; past it, the rest are drawn plain


@dataclass
class Formatting:
    styles: list[dict] = field(default_factory=list)  # style_id = index + 1
    cells: list[tuple[str, int, int, int]] = field(default_factory=list)  # (sheet, row, col, style_id)
    layouts: dict[str, dict] = field(default_factory=dict)


def theme_colors(wb) -> list[str]:
    """The workbook's theme colors by theme index (lt1, dk1, lt2, dk2, accent1-6, hlink, folHlink), as RRGGBB."""
    xml = getattr(wb, "loaded_theme", None)
    if not xml:
        from openpyxl.writer.theme import theme_xml  # what openpyxl writes into a workbook it creates

        xml = theme_xml
    found: dict[str, str] = {}
    try:
        scheme = ET.fromstring(xml).find(f".//{_A}clrScheme")
        for el in scheme if scheme is not None else ():
            c = el[0] if len(el) else None
            if c is not None:
                found[el.tag.removeprefix(_A)] = c.get("val") if c.tag == f"{_A}srgbClr" else c.get("lastClr")
    except ET.ParseError:
        pass
    colors = [(found.get(n) or d).upper() for n, d in zip(_SCHEME, _OFFICE)]
    return [colors[i] for i in _THEME_ORDER]


def _tinted(rgb: str, tint: float) -> str:
    """Excel's tint: lighten (tint > 0) or darken (tint < 0) a color's luminance."""
    if not tint:
        return rgb
    r, g, b = (int(rgb[i:i + 2], 16) / 255 for i in (0, 2, 4))
    h, lum, s = colorsys.rgb_to_hls(r, g, b)
    lum = lum * (1 + tint) if tint < 0 else lum * (1 - tint) + tint
    return "".join(f"{round(x * 255):02X}" for x in colorsys.hls_to_rgb(h, lum, s))


class _Colors:
    def __init__(self, wb):
        self.theme = theme_colors(wb)
        self.palette = list(getattr(wb, "_colors", None) or COLOR_INDEX)

    def __call__(self, c) -> str | None:
        """#rrggbb of an openpyxl Color; None for automatic (Excel's default) or one that cannot be read."""
        if c is None:
            return None
        try:
            if c.type == "rgb":
                rgb = c.rgb if isinstance(c.rgb, str) and len(c.rgb) >= 6 else None
                rgb = rgb and rgb[-6:]
            elif c.type == "theme":
                rgb = self.theme[c.theme] if c.theme is not None and 0 <= c.theme < len(self.theme) else None
            elif c.type == "indexed":  # 64 and 65 are the system foreground and background: automatic
                i = c.indexed
                rgb = self.palette[i][-6:] if i is not None and 0 <= i < min(64, len(self.palette)) else None
            else:
                rgb = None
            if rgb is None or any(ch not in "0123456789abcdefABCDEF" for ch in rgb):
                return None
            return "#" + _tinted(rgb.upper(), float(c.tint or 0)).lower()
        except (AttributeError, TypeError, ValueError, IndexError):
            return None


def _fill(fill, color) -> str | None:
    if fill is None:
        return None
    if isinstance(fill, GradientFill):
        return color(fill.stop[0].color) if fill.stop else None
    if fill.fill_type in (None, "none"):
        return None
    return color(fill.fgColor) or (color(fill.bgColor) if fill.fill_type != "solid" else None)


def _spec(cell, color, base_font: tuple[str | None, float | None]) -> dict:
    out: dict = {}
    f = cell.font
    if f is not None:
        if f.b:
            out["b"] = 1
        if f.i:
            out["i"] = 1
        if f.strike:
            out["s"] = 1
        if f.u and f.u != "none":
            out["u"] = "double" if str(f.u).startswith("double") else "single"
        if f.name and f.name != base_font[0]:
            out["font"] = f.name
        if f.sz and float(f.sz) != base_font[1]:
            out["size"] = float(f.sz)
        c = color(f.color)
        if c and c != "#000000":
            out["color"] = c
    bg = _fill(cell.fill, color)
    if bg:
        out["fill"] = bg
    al = cell.alignment
    if al is not None:
        if al.horizontal and al.horizontal != "general":
            out["h"] = al.horizontal
        if al.vertical and al.vertical != "bottom":
            out["v"] = al.vertical
        if al.wrap_text:
            out["wrap"] = 1
        if al.indent:
            out["indent"] = int(al.indent)
        if al.text_rotation:
            out["rot"] = int(al.text_rotation)
    b = cell.border
    if b is not None:
        for key, side in (("bl", b.left), ("br", b.right), ("bt", b.top), ("bb", b.bottom)):
            if side is not None and side.style:
                out[key] = [side.style, color(side.color) or "#000000"]
    return out


def _col_px(width: float) -> int:
    """Pixels of a column `width` as the file stores it (characters of the widest digit, padding included)."""
    return int(((256 * width + int(128 / DIGIT_PX)) / 256) * DIGIT_PX)


def _layout(ws, max_row: int, max_col: int, base_font) -> dict:
    fmt = ws.sheet_format
    if fmt.defaultColWidth:
        col_px = _col_px(fmt.defaultColWidth)
    else:  # Excel rounds the default width (base width in digits, plus padding) up to a multiple of 8 pixels
        base = fmt.baseColWidth or 8
        col_px = -(-(base * DIGIT_PX + 5) // 8) * 8
    row_px = round((fmt.defaultRowHeight or 15) * 4 / 3)
    cols: dict[int, int] = {}
    hidden_cols: set[int] = set()
    for letter, d in ws.column_dimensions.items():
        lo = d.min or column_index_from_string(letter)
        for c in range(lo, min(d.max or lo, max_col) + 1):
            if d.hidden or (d.width is not None and d.width <= 0):
                hidden_cols.add(c)
            elif d.width and _col_px(d.width) != col_px:
                cols[c] = _col_px(d.width)
    rows: dict[int, int] = {}
    hidden_rows: set[int] = set()
    for r, d in ws.row_dimensions.items():
        if r > max_row:
            continue
        if d.hidden:
            hidden_rows.add(r)
        elif d.ht is not None and round(d.ht * 4 / 3) != row_px:
            rows[r] = round(d.ht * 4 / 3)
    out: dict = {"col_px": col_px, "row_px": row_px, "font": list(base_font)}
    if cols:
        out["cols"] = {str(c): px for c, px in sorted(cols.items())}
    if rows:
        out["rows"] = {str(r): px for r, px in sorted(rows.items())}
    if hidden_cols:
        out["hidden_cols"] = sorted(hidden_cols)
    if hidden_rows:
        out["hidden_rows"] = sorted(hidden_rows)
    try:
        if ws.freeze_panes:
            r, c = coordinate_to_tuple(ws.freeze_panes)
            if r > 1 or c > 1:
                out["freeze"] = [r - 1, c - 1]
    except (ValueError, TypeError):
        pass
    view = ws.sheet_view
    if view is not None and view.showGridLines is False:
        out["grid"] = False
    return out


def read(wb) -> Formatting:
    """The formatting of every sheet of an openpyxl workbook loaded with its styles (not read-only)."""
    color = _Colors(wb)
    base = wb._fonts[0] if len(wb._fonts) else None
    base_font = (base.name if base is not None else "Calibri", float(base.sz) if base is not None and base.sz else 11.0)
    out = Formatting()
    ids: dict[str, int] = {}
    by_style: dict[tuple, int | None] = {}
    for ws in wb.worksheets:
        max_row = max_col = 0
        for (r, c), cell in ws._cells.items():
            if cell.value is not None:
                max_row, max_col = max(max_row, r), max(max_col, c)
        for m in ws.merged_cells.ranges:
            max_row, max_col = max(max_row, m.max_row), max(max_col, m.max_col)
        out.layouts[ws.title] = _layout(ws, max_row, max_col, base_font)
        for (r, c), cell in sorted(ws._cells.items()):
            if r > max_row or c > max_col or not cell.has_style or len(out.cells) >= MAX_STYLED:
                continue
            s = cell._style
            key = (s.fontId, s.fillId, s.borderId, s.alignmentId)
            if key not in by_style:
                spec = _spec(cell, color, base_font)
                if spec:
                    text = repr(sorted(spec.items()))
                    if text not in ids:
                        out.styles.append(spec)
                        ids[text] = len(out.styles)
                    by_style[key] = ids[text]
                else:
                    by_style[key] = None
            if by_style[key] is not None:
                out.cells.append((ws.title, r, c, by_style[key]))
    return out
