"""L2/L3: detect tables, classify cell roles, find parameters and formula anomalies.

Everything here is deterministic. Names are slugs of nearby labels/headers; an LLM
may later replace them (only names change, never structure).
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field

from openpyxl.utils import range_boundaries

from .loader import CellKey, RawCell, RawWorkbook
from .refs import Ref, parse_ref
from .tablemodel import (
    _TOTAL_RE, HEADER_MARKS, Grid, block_features, default_scorer, header_features, is_label, is_value, year_cols,
)

_UNIT_RE = re.compile(r"\s*[\(（\[]([^\)）\]]*)[\)）\]]\s*")


def split_label(label: str) -> tuple[str, str | None]:
    """'Copper price (TWD/kg)' -> ('copper_price', 'TWD/kg')."""
    unit = None
    m = _UNIT_RE.search(label)
    if m:
        unit = m.group(1).strip() or None
        label = _UNIT_RE.sub(" ", label)
    label = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", label)  # LaborRate -> Labor Rate
    name = re.sub(r"\W+", "_", label.strip().lower()).strip("_")
    if name and name[0].isdigit():
        name = "_" + name
    return name or "unnamed", unit


def unique(name: str, taken: set[str]) -> str:
    out, i = name, 2
    while out in taken:
        out, i = f"{name}_{i}", i + 1
    taken.add(out)
    return out


@dataclass
class Field:
    col: int
    header: str
    name: str
    unit: str | None
    kind: str  # data | derived
    key: str | None  # majority R1C1 key for derived fields
    number_format: str | None
    share: float = 1.0  # derived fields: the fraction of the column's formulas that follow `key`


@dataclass
class Table:
    table_id: int
    sheet: str
    name: str
    source: str  # listobject (declared in Excel) | detected (from the layout) | user (defined by the user)
    header_row: int | None  # bottom header row; its cells name the fields
    row_start: int
    row_end: int
    c1: int
    c2: int
    total_row: int | None = None
    key_col: int | None = None
    kind: str = "data"  # data | parameter_list
    fields: list[Field] = field(default_factory=list)
    header_top: int | None = None  # first row of a multi-row header (group labels above header_row)
    gap_rows: list[int] = field(default_factory=list)  # blank rows tolerated inside the body
    confidence: float = 1.0  # header score for detected tables; 1.0 for declared Excel Tables

    @property
    def top(self) -> int:
        return self.header_top or self.header_row or self.row_start

    @property
    def bottom(self) -> int:
        return self.total_row or self.row_end

    def owns(self, row: int, col: int) -> bool:
        return self.top <= row <= self.bottom and self.c1 <= col <= self.c2

    def data_rows(self) -> list[int]:
        return [r for r in range(self.row_start, self.row_end + 1) if r not in self.gap_rows]


def _is_text(c: RawCell | None) -> bool:
    return c is not None and c.vtype == "text"


def _find_total(at, sheet, header, end, run, gaps, refs_of) -> int | None:
    """The body's total row: its last row, or one of the two rows before it when only stray cells follow it (a check
    figure under the total, a lone note). Those rows are then no part of the table."""
    def stray(r):
        filled = sum(at(sheet, r, c) is not None for c in run)
        return filled <= 1 or filled * 3 < len(run)

    for r in range(end, max(end - 3, header + 1), -1):
        if r < end and not stray(r + 1):
            return None
        if r not in gaps and _is_total_row(at, sheet, r, header + 1, run[0], run[-1], refs_of):
            return r
    return None


def _is_total_row(at, sheet, row, t_start, c1, c2, refs_of) -> bool:
    for col in range(c1, c2 + 1):
        c = at(sheet, row, col)
        if c is None:
            continue
        if _is_text(c) and _TOTAL_RE.search(str(c.value)):
            return True
        if c.vtype == "formula":
            for ref, _ in refs_of.get((sheet, row, col), []):
                if (ref.sheet == sheet and ref.c1 == ref.c2 == col and ref.r1 is not None
                        and ref.r2 < row and ref.r1 >= t_start and ref.r2 > ref.r1):
                    return True
    return False


# Whether a row is a header is scored (tablemodel.py): by a classifier trained on the StatSheets
# benchmark when its model files are packaged, else by hand-set weights. The rules here decide
# which rows are candidates and how far a table extends.
_MAX_PARENT_ROWS = 10    # header rows allowed above the bottom header row (group labels, series metadata)
_MAX_GAP_ROWS = 3        # rows empty across the table's columns that the body may continue past
_MAX_MERGE_CELLS = 10_000


def _merge_cover(raw: RawWorkbook) -> dict[CellKey, CellKey]:
    """Every cell inside a merged range -> the range's top-left cell, which holds the value."""
    cover: dict[CellKey, CellKey] = {}
    for sheet, rng in raw.merged:
        c1, r1, c2, r2 = range_boundaries(rng)
        if (r2 - r1 + 1) * (c2 - c1 + 1) > _MAX_MERGE_CELLS:
            continue
        for r in range(r1, r2 + 1):
            for c in range(c1, c2 + 1):
                cover[(sheet, r, c)] = (sheet, r1, c1)
    return cover


def make_grid(raw: RawWorkbook, refs_of: dict[CellKey, list], group_starts=frozenset()) -> Grid:
    cover = _merge_cover(raw)
    row_cols: dict[str, dict[int, set[int]]] = {}
    for (sheet, row, col) in [*raw.cells, *cover]:
        row_cols.setdefault(sheet, {}).setdefault(row, set()).add(col)
    # A cell some formula points at individually is an input value, not a column header.
    pointed_at = {(r.sheet, r.r1, r.c1) for refs in refs_of.values() for r, _ in refs if r.is_cell}
    return Grid(raw.cells, cover, set(group_starts), pointed_at, row_cols)


def _header_capable(c: RawCell | None, col: int, years: set[int]) -> bool:
    if c is None:
        return False
    return is_label(c, col, years) or (c.vtype in ("number", "formula") and bool(c.style & HEADER_MARKS))


def _labels_next(grid: Grid, sheet: str, row: int, col: int) -> bool:
    """Text ending in '=' or ':' with one value right after it and nothing beyond ('NPV =' | 47,928): the label of
    that value, which starts no header run."""
    c, nxt = grid.at(sheet, row, col), grid.at(sheet, row, col + 1)
    return (_is_text(c) and str(c.value).rstrip().endswith(("=", ":", "：")) and is_value(nxt)
            and grid.at(sheet, row, col + 2) is None)


def header_candidates(grid: Grid, sheet: str, claimed: set[CellKey] = frozenset()):
    """(row, columns) of every run of two or more adjacent, unclaimed header-like cells."""
    rows = grid.row_cols.get(sheet, {})
    for row in sorted(rows):
        cols = sorted(rows[row])
        years = year_cols(grid, sheet, row, cols)
        run: list[int] = []
        for col in cols:
            c = grid.at(sheet, row, col)
            ok = (_header_capable(c, col, years) and (sheet, row, col) not in claimed
                  and (c.sheet, c.row, c.col) not in grid.pointed_at and not _labels_next(grid, sheet, row, col))
            if ok and run and col == run[-1] + 1:
                run.append(col)
            else:
                if len(run) >= 2:
                    yield row, run
                run = [col] if ok else []
        if len(run) >= 2:
            yield row, run


def _header_score(grid: Grid, scorer, sheet, row, run, found: dict | None = None) -> float | None:
    """Score of `row` as the header of the columns in `run`, or None if it cannot be one.

    When label-only rows sit between the run and its first values, and the last of them is a
    header in its own right, that lower row is the header (this one at most a group label above it:
    years over 'Q1 | Q2 | Q3 | Q4'). A blank row may part that lower row from the values when its labels
    all differ; a row that repeats one label ('$m | $m') is a line of units then, and `row` stays the header.
    `found` learns the lower row's score over these columns: (sheet, lower row, column) -> score.

    A row that got such a score keeps it when its own, wider run scores less or has too little under it
    (columns filled every other row): it was already taken for the header, and the row above gave way to it.

    The look-ahead for the first values is short. When it ends on a row of labels, and rows of labels lead from the
    run straight down to the values with no blank row among them, the last of them is the header instead if it is
    one in its own right and its labels go on beyond the run: the run is then a line of a title block above a
    wider table ('Source: | <link>' three rows over the header), not the header of a table of text.
    """
    f = header_features(grid, sheet, row, run)
    earlier = max((found[(sheet, row, c)] for c in run if (sheet, row, c) in found), default=None) if found else None
    if f is None:
        return earlier
    if f["dist_values"] > 1:
        first = row + int(f["dist_values"])
        if not any(is_value(grid.at(sheet, first, c)) for c in run):
            values = _first_values(grid, sheet, row, run, row + _MAX_PARENT_ROWS + 1)
            if values is not None and _goes_on(grid, sheet, values - 1, run):
                own = header_features(grid, sheet, values - 1, run, lookahead=False)
                if own is not None and scorer.header(own) >= scorer.threshold:
                    if found is not None:
                        found.update({(sheet, values - 1, c): scorer.header(own) for c in run})
                    return None
        lower = next((r for r in range(first - 1, row, -1) if any(grid.at(sheet, r, c) is not None for c in run)), None)
        if lower is not None:
            apart = lower < first - 1
            own = header_features(grid, sheet, lower, run, lookahead=apart)
            if own is not None and scorer.header(own) >= scorer.threshold and (own["unique"] or not apart):
                if found is not None:
                    found.update({(sheet, lower, c): scorer.header(own) for c in run})
                return None
    return max(scorer.header(f), earlier or 0.0)


def _first_values(grid: Grid, sheet: str, after: int, run: list[int], last: int) -> int | None:
    """The first row below `after`, down to `last`, that holds values in `run`, when every row in between holds
    something there (rows of labels): a row blank across the run ends the search."""
    for r in range(after + 1, last + 1):
        cells = [grid.at(sheet, r, c) for c in run]
        if any(is_value(c) for c in cells):
            return r
        if all(c is None for c in cells):
            return None
    return None


def _goes_on(grid: Grid, sheet: str, row: int, run: list[int]) -> bool:
    """Do the labels of `row` go on beyond `run`, on either side?"""
    def label(col):
        c = grid.at(sheet, row, col) if col >= 1 else None
        return c is not None and c.vtype in ("text", "date")
    return label(run[0] - 1) or label(run[-1] + 1)


def _row_classes(row: list[RawCell | None]) -> list[str | None]:
    return [None if c is None else ("value" if is_value(c) else "label") for c in row]


def _continues_body(body: list[list[str | None]], nxt: list[RawCell | None]) -> bool:
    """After a blank row, does `nxt` look like more rows of the same body (and not a new header)?"""
    classes = _row_classes(nxt)
    filled = [i for i, k in enumerate(classes) if k is not None]
    if len(filled) < math.ceil(len(classes) / 2) or "value" not in classes:
        return False
    body = [r for r in body if "value" in r]  # label-only rows (units, headings) set no pattern
    if not body:
        return True
    agree = 0
    for i in filled:
        seen = Counter(r[i] for r in body if r[i] is not None)
        agree += bool(seen) and seen.most_common(1)[0][0] == classes[i]
    return agree >= 0.8 * len(filled)


def user_table(sheet: str, spec: dict, at) -> Table:
    """A table the user defined: {"range": "A3:F20", "header_rows": 1, "total": false, "name": optional}.

    The first `header_rows` rows are the header (0: none), the last row is the total row when `total` is set, and rows
    empty across the range inside the body are gaps."""
    c1, r1, c2, r2 = range_boundaries(spec["range"].replace("$", ""))
    n = max(0, int(spec.get("header_rows", 1)))
    header_row = r1 + n - 1 if n else None
    total = r2 if spec.get("total") else None
    start, end = r1 + n, (r2 - 1 if total else r2)
    gaps = [r for r in range(start, end + 1) if all(at(sheet, r, c) is None for c in range(c1, c2 + 1))]
    return Table(0, sheet, spec.get("name") or "", "user", header_row, start, end, c1, c2, total_row=total,
                 header_top=r1 if n > 1 else None, gap_rows=gaps, confidence=1.0)


def detect_tables(raw: RawWorkbook, refs_of: dict[CellKey, list],
                  group_starts: set[CellKey] = frozenset(), scorer=None,
                  user_tables: dict[str, list[dict]] | None = None) -> list[Table]:
    """Declared Excel Tables first, then tables the user defined, then tables inferred from the layout.

    `group_starts` are the first cells of filled-down formula groups: a computed column
    starting right under a row is evidence that the row is a header. `scorer` decides which
    rows are headers (default: tablemodel.default_scorer()). `user_tables` maps a sheet to the tables
    the user defined there (see user_table); such a sheet gets exactly those, and no detection.
    """
    user_tables = user_tables or {}
    scorer = scorer or default_scorer()
    grid = make_grid(raw, refs_of, group_starts)
    at = grid.at
    tables: list[Table] = []
    claimed: set[CellKey] = set()

    def claim(t: Table):
        tables.append(t)
        for r in range(t.top, t.bottom + 1):
            for c in range(t.c1, t.c2 + 1):
                claimed.add((t.sheet, r, c))

    for td in raw.tables:
        ref = parse_ref(td.ref)
        if ref is None or ref.r1 is None or ref.c1 is None:
            continue
        header = ref.r1 if td.header_rows else None
        start = ref.r1 + td.header_rows
        end = ref.r2 - td.totals_rows
        claim(Table(len(tables) + 1, td.sheet, td.name, "listobject", header, start, end,
                    ref.c1, ref.c2, total_row=ref.r2 if td.totals_rows else None))

    for sheet, specs in user_tables.items():
        for spec in specs:
            t = user_table(sheet, spec, at)
            t.table_id = len(tables) + 1
            claim(t)

    # AutoFilter ranges and named ranges (design §6.3.1): a header row the author marked, then its body
    for sheet, ref, source, name, conf in _declared_ranges(raw):
        if sheet in user_tables:
            continue
        t = _range_table(at, sheet, ref, source, name, conf, claimed, refs_of)
        if t is not None:
            t.table_id = len(tables) + 1
            claim(t)

    for sheet in raw.sheets:
        if sheet in user_tables:
            continue
        found: dict = {}  # (sheet, header row, column) -> its score when a row above gave way to it
        for row, run in header_candidates(grid, sheet, claimed):
            if any((sheet, row, c) in claimed for c in run):
                continue
            score = _header_score(grid, scorer, sheet, row, run, found)
            if score is None or score < scorer.threshold:
                continue
            end, gaps = _extend_body(at, sheet, row, run, claimed)
            if end - row - len(gaps) < 2:  # a single row under labels is a label/value pair, not a table
                continue
            total = _find_total(at, sheet, row, end, run, gaps, refs_of) if end > row + 1 else None
            if total is not None:
                end = total - 1
                gaps = [g for g in gaps if g <= end]
                while end in gaps:
                    gaps.remove(end)
                    end -= 1
            data_rows = [r for r in range(row + 1, end + 1) if r not in gaps]
            c1 = _extend_stub(at, sheet, row, run[0], data_rows, claimed)
            top = _header_top(grid, scorer, sheet, row, list(range(c1, run[-1] + 1)), claimed)
            claim(Table(len(tables) + 1, sheet, "", "detected", row, row + 1, end, c1, run[-1],
                        total_row=total, header_top=top if top < row else None, gap_rows=gaps,
                        confidence=round(min(score, 1.0), 2)))
        for t in _period_tables(grid, sheet, claimed):
            t.table_id = len(tables) + 1
            claim(t)

    tables = _drop_body_pieces(_merge_side_by_side(tables), at)
    _join_spaced_columns(tables, grid)
    _raise_headers(tables, grid, scorer)
    taken: set[str] = set()
    per_sheet = Counter(t.sheet for t in tables)
    for t in tables:
        base = (t.name if t.source == "listobject"
                else split_label(t.name)[0] if t.source in ("user", "named_range") and t.name
                else split_label(t.sheet)[0])
        if t.source not in ("listobject", "named_range") and per_sheet[t.sheet] > 1 and t.header_row:
            first = at(t.sheet, t.header_row, t.c1)
            if first is None and t.header_row > 1:  # an empty corner over the row labels: the title above, if any
                first = next((c for c in (at(t.sheet, t.header_row - 1, k) for k in range(t.c1, t.c2 + 1))
                              if _is_text(c)), None)
            if first is not None and split_label(str(first.value))[0] == "unnamed":  # only a unit: '(NT$ million)'
                first = next((c for c in (at(t.sheet, r, t.c1) for r in range(t.header_row - 1, t.top - 1, -1))
                              if c is not None and split_label(str(c.value))[0] != "unnamed"), first)
            base = f"{base}_{split_label(str(first.value))[0]}" if first else base
        t.name = unique(base, taken)
        _describe_table(t, at)
    return tables


_MIN_PERIODS = 4  # numbers in a row of period numbers (0 | 1 | 2 | 3 ...) that heads a table
_STUB_REACH = 2   # columns left of the period numbers searched for the column of row labels


def _period_run(grid: Grid, sheet: str, row: int, claimed) -> list[int]:
    """Columns of the longest run of whole numbers counting up by one from 0 or 1 in adjacent cells of `row`
    (0 | 1 | 2 | ... | 10): the periods of a projection. Formulas read them (=IF(C23>C6,0,1)), so the header
    search, which takes a cell some formula points at for an input, does not see them."""
    best: list[int] = []
    for col in sorted(grid.row_cols.get(sheet, {}).get(row, ())):
        c = grid.at(sheet, row, col)
        v = c.value if c is not None and c.vtype == "number" and (sheet, row, col) not in claimed else None
        if not isinstance(v, (int, float)) or isinstance(v, bool) or v != int(v):
            continue
        run = [col]
        while True:
            n = grid.at(sheet, row, run[-1] + 1)
            if (n is None or n.vtype != "number" or n.value != v + len(run)
                    or (sheet, row, run[-1] + 1) in claimed):
                break
            run.append(run[-1] + 1)
        if v in (0, 1) and len(run) > len(best):
            best = run
    return best if len(best) >= _MIN_PERIODS else []


def _period_tables(grid: Grid, sheet: str, claimed: set[CellKey]):
    """Tables headed by a row of period numbers, with a column of line items on their left: a projection laid out
    as a statement (years 0 to 10 across, 'Revenues', 'EBITDA', 'NATCF' down). The body is every row with a label
    in that column, past up to _MAX_GAP_ROWS blank rows, and ends at the last one holding values under the
    periods; rows labelled but empty under them (section headings) are gaps. Its first rows may fill only the
    first period (the initial investment, in year 0), which leaves a header run nothing to score against."""
    at = grid.at
    for row in sorted(grid.row_cols.get(sheet, {})):
        run = _period_run(grid, sheet, row, claimed)
        if not run:
            continue
        stub = None
        for col in range(run[0] - 1, max(0, run[0] - 1 - _STUB_REACH), -1):
            below = [at(sheet, r, col) for r in range(row + 1, row + 1 + _MAX_GAP_ROWS + 1)]
            if any(_is_text(c) for c in below):
                stub = col
                break
            if any(c is not None for c in below):
                break
        if stub is None or at(sheet, row, stub) is not None:
            continue
        cols = range(stub, run[-1] + 1)
        valued, gaps, r, blank = [], [], row + 1, 0
        while blank <= _MAX_GAP_ROWS:
            if any((sheet, r, c) in claimed for c in cols):
                break
            label = at(sheet, r, stub)
            values = any(is_value(at(sheet, r, c)) for c in run)
            if label is None:
                if any(at(sheet, r, c) is not None for c in run):
                    break  # values without a line item: another block
                blank += 1
            elif not _is_text(label):
                break
            else:
                blank = 0
                (valued if values else gaps).append(r)
            r += 1
        if len(valued) < 2:
            continue
        end = valued[-1]
        gaps = [g for g in range(row + 1, end) if g not in valued]
        if len(valued) * 2 < end - row:
            continue
        yield Table(0, sheet, "", "detected", row, row + 1, end, stub, run[-1], gap_rows=gaps, confidence=0.8)
        claimed.update((sheet, rr, c) for rr in range(row, end + 1) for c in cols)


def _declared_ranges(raw: RawWorkbook):
    """(sheet, ref, source, name, confidence) of the ranges the author declared as data: each sheet's AutoFilter, then
    defined names covering a block of at least 3 rows and 2 columns. Excel's own names (_xlnm.*) are skipped."""
    for sheet, ref in raw.filters:
        yield sheet, ref, "autofilter", "", 0.9
    for n in raw.names:
        if n.name.lower().startswith("_xlnm") or not n.refers_to:
            continue
        r = parse_ref(n.refers_to.lstrip("="))
        if (r is None or r.sheet not in raw.sheets or (n.scope and n.scope != r.sheet)
                or None in (r.r1, r.c1, r.r2, r.c2) or r.r2 - r.r1 < 2 or r.c2 == r.c1):
            continue
        yield r.sheet, r.a1(host=r.sheet), "named_range", n.name, 0.85


def _range_table(at, sheet, ref, source, name, conf, claimed, refs_of) -> Table | None:
    """A table whose header is the first row of a declared range. A range of the header row alone (an AutoFilter often
    is) extends down over the body as a detected table would. None when the range overlaps a table already found or
    its first row is not a header (mostly labels)."""
    try:
        c1, r1, c2, r2 = range_boundaries(ref.split("!")[-1].replace("$", ""))
    except (ValueError, TypeError):
        return None
    if c1 is None or r1 is None or c2 - c1 < 1:
        return None
    cols = list(range(c1, c2 + 1))
    if any((sheet, r, c) in claimed for r in range(r1, r2 + 1) for c in cols):
        return None
    head = [at(sheet, r1, c) for c in cols]
    filled = [c for c in head if c is not None]
    if len(filled) < 2 or sum(c.vtype in ("text", "date") for c in filled) * 2 < len(filled):
        return None
    if r2 > r1:
        end = r2
        while end > r1 and all(at(sheet, end, c) is None for c in cols):
            end -= 1
    else:
        end, _ = _extend_body(at, sheet, r1, cols, claimed)
    gaps = [r for r in range(r1 + 1, end + 1) if all(at(sheet, r, c) is None for c in cols)]
    total = None
    if end > r1 + 1 and _is_total_row(at, sheet, end, r1 + 1, c1, c2, refs_of):
        total, end = end, end - 1
    if end - r1 - len([g for g in gaps if g <= end]) < 1:
        return None
    return Table(0, sheet, name, source, r1, r1 + 1, end, c1, c2, total_row=total,
                 gap_rows=[g for g in gaps if g <= end], confidence=conf)


def _extend_body(at, sheet, row, run, claimed) -> tuple[int, list[int]]:
    """Last body row under the header at `row`. Up to _MAX_GAP_ROWS rows that are empty across
    the table's columns (blank rows, or section headings written only in a column to the left)
    are skipped when the row after them continues the body (same label/value pattern per column),
    and so are blank rows between the header and the first body row."""
    def cells_at(r):
        return [at(sheet, r, c) for c in run]

    def taken(r):
        return any((sheet, r, c) in claimed for c in run)

    end, gaps = row + 1, []
    first = next((r for r in range(row + 1, row + 2 + _MAX_GAP_ROWS) if any(c is not None for c in cells_at(r))), end)
    if first > end and not taken(first):  # the header stands a blank row or two above its body
        end, gaps = first, list(range(row + 1, first))
    body = [_row_classes(cells_at(end))]
    while True:
        nxt = cells_at(end + 1)
        if any(c is not None for c in nxt) and not taken(end + 1):
            end += 1
            body.append(_row_classes(nxt))
            continue
        for k in range(end + 2, end + 2 + _MAX_GAP_ROWS):
            after = cells_at(k)
            if any(c is not None for c in after):
                break
        if not taken(k) and _continues_body(body, after):
            gaps.extend(range(end + 1, k))
            end = k
            body.append(_row_classes(after))
            continue
        return end, gaps


def _extend_stub(at, sheet, row, c1, data_rows, claimed) -> int:
    """First column of the table, widened left over row-label (stub) columns: an empty header cell
    over a column of text labels, as in statistical tables whose header row starts at the values.
    An empty spacer column is crossed only when a stub column lies beyond it."""
    def stub(col):
        if col < 1 or at(sheet, row, col) is not None or any((sheet, r, col) in claimed for r in data_rows):
            return False
        body = [c for c in (at(sheet, r, col) for r in data_rows) if c is not None]
        return len(body) >= 0.3 * len(data_rows) and sum(_is_text(c) for c in body) >= 0.8 * len(body)

    def empty(col):
        return col >= 1 and all(at(sheet, r, col) is None for r in [row, *data_rows])

    while True:
        if stub(c1 - 1):
            c1 -= 1
        elif empty(c1 - 1) and stub(c1 - 2):
            c1 -= 2
        else:
            return c1


def _merge_side_by_side(tables: list[Table]) -> list[Table]:
    """Join detected tables that are one table split by empty spacer columns: neighbours at most one
    column apart, with headers ending within one row of each other and nearly the same body rows."""
    out: list[Table] = []
    for t in sorted(tables, key=lambda t: (t.sheet, t.c1)):
        prev = next((p for p in reversed(out) if p.sheet == t.sheet and p.source == t.source == "detected"
                     and 0 <= t.c1 - p.c2 - 1 <= 1 and abs(t.header_row - p.header_row) <= 1), None)
        if prev is not None:
            overlap = min(prev.bottom, t.bottom) - max(prev.row_start, t.row_start) + 1
            if overlap >= 0.8 * min(prev.bottom - prev.row_start + 1, t.bottom - t.row_start + 1):
                top = min(prev.top, t.top)
                prev.header_row = max(prev.header_row, t.header_row)
                prev.header_top = top if top < prev.header_row else None
                prev.row_start = prev.header_row + 1
                prev.row_end = max(prev.row_end, t.row_end)
                prev.total_row = max(prev.total_row or 0, t.total_row or 0) or None
                prev.gap_rows = sorted(set(prev.gap_rows) & set(t.gap_rows))
                prev.c2 = t.c2
                prev.confidence = max(prev.confidence, t.confidence)
                continue
        out.append(t)
    out.sort(key=lambda t: t.table_id)
    for i, t in enumerate(out, start=1):
        t.table_id = i
    return out


def _drop_body_pieces(tables: list[Table], at) -> list[Table]:
    """Without the detected tables that lie inside another one and whose header row holds no text: a block whose
    body broke off early (a stray cell in a blank row) leaves its lower part to be found again under a row of
    underlined figures, and once the blocks are joined side by side that part lies inside the table it belongs to."""
    def piece(t):
        inside = any(o is not t and o.sheet == t.sheet and o.source == "detected" and o.top <= t.top
                     and t.bottom <= o.bottom and o.c1 <= t.c1 and t.c2 <= o.c2 for o in tables)
        return (inside and t.source == "detected" and t.header_row
                and not any(_is_text(at(t.sheet, t.header_row, c)) for c in range(t.c1, t.c2 + 1)))

    out = [t for t in tables if not piece(t)]
    for i, t in enumerate(out, start=1):
        t.table_id = i
    return out


_MIN_JOIN_FILL = 0.5  # share of the table's rows a column one spacer away must hold something on to belong to it


def _join_spaced_columns(tables: list[Table], grid: Grid) -> None:
    """Widen detected tables over headed columns that stand one empty spacer column away, which the header run that
    started the table could not reach: a column on its own (a run needs two header cells side by side), or a block
    too sparse to be found as a table (a year with only its first quarter reported). The columns must hold cells on
    the table's rows and end where it ends.

    Every table is widened to the left first, then to the right: across a spacer, a column of row labels belongs to
    the values on its right, not to the table that ends on its left."""
    at = grid.at
    claimed = {(t.sheet, r, c) for t in tables for r in range(t.top, t.bottom + 1) for c in range(t.c1, t.c2 + 1)}

    def free(t, col):
        return col >= 1 and not any((t.sheet, r, col) in claimed for r in range(t.top, t.bottom + 1))

    def spacer(t, col):
        return free(t, col) and all(at(t.sheet, r, col) is None for r in range(t.top, t.bottom + 1))

    def headed(t, col):
        h = at(t.sheet, t.header_row, col)
        return (h is not None and (h.sheet, h.row, h.col) not in grid.pointed_at
                and _header_capable(h, col, year_cols(grid, t.sheet, t.header_row, [col])))

    def block(t, col, step):
        cols = []
        while free(t, col) and headed(t, col):
            cols.append(col)
            col += step
        rows = t.data_rows()
        used = sum(any(at(t.sheet, r, c) is not None for c in cols) for r in rows)
        longer = any(at(t.sheet, t.bottom + 1, c) is not None for c in cols)
        return cols if cols and used >= _MIN_JOIN_FILL * len(rows) and not longer else []

    def join(t, cols):
        t.c1, t.c2 = min(t.c1, *cols), max(t.c2, *cols)
        # a row that was blank across the table stays a gap when the new columns only label it (a section heading)
        t.gap_rows = [g for g in t.gap_rows if all(c is None or _is_text(c) for c in (at(t.sheet, g, k) for k in cols))]
        claimed.update((t.sheet, r, c) for r in range(t.top, t.bottom + 1) for c in range(t.c1, t.c2 + 1))

    detected = [t for t in tables if t.source == "detected" and t.header_row]
    for step in (-1, 1):
        for t in detected:
            while True:
                edge = t.c1 if step < 0 else t.c2
                cols = block(t, edge + 2 * step, step) if spacer(t, edge + step) else []
                if not cols:
                    break
                join(t, cols)


def _raise_headers(tables: list[Table], grid: Grid, scorer) -> None:
    """Look again for group-label rows above each detected table's header, now over its full width. A table put
    together from blocks side by side (one per year, each under a merged year label) shows only then that the row
    above holds several labels: over a single block it is one merged cell, which could as well be a title."""
    claimed = {(t.sheet, r, c): t.table_id for t in tables
               for r in range(t.top, t.bottom + 1) for c in range(t.c1, t.c2 + 1)}
    for t in tables:
        if t.source != "detected" or not t.header_row:
            continue
        others = {ck for ck, tid in claimed.items() if tid != t.table_id and ck[0] == t.sheet}
        top = _header_top(grid, scorer, t.sheet, t.top, list(range(t.c1, t.c2 + 1)), others)
        if top < t.top:
            t.header_top = top
            claimed.update({(t.sheet, r, c): t.table_id for r in range(top, t.header_row) for c in range(t.c1, t.c2 + 1)})


def _header_top(grid: Grid, scorer, sheet, row, cols, claimed) -> int:
    """Topmost row of a multi-row header: rows directly above `row` join the header while the scorer
    takes them for header rows (group labels, units, series metadata) rather than a title or other
    content. A blank row ends the header, and so does a form field (a line of a title block)."""
    top = row
    for _ in range(_MAX_PARENT_ROWS):
        r = top - 1
        if r < 1 or all(grid.at(sheet, r, c) is None for c in cols) or any((sheet, r, c) in claimed for c in cols):
            break
        if _form_field(grid, sheet, r, cols):
            break
        if not scorer.block(block_features(grid, sheet, r, cols)):
            break
        top = r
    return top


def _form_field(grid: Grid, sheet: str, row: int, cols: list[int]) -> bool:
    """A label ending in ':' or '=' in the table's first column, with one cell after it and nothing more over the
    table's columns ('Source: | <a link merged over six columns>'): the label names that cell, not the columns
    under it. Two plain cells that fill a two-column table are left to the scorer: a line of units over a narrow
    table reads the same."""
    cells = [grid.at(sheet, row, c) for c in cols]
    distinct = list({id(c): c for c in cells if c is not None}.values())
    if len(distinct) != 2 or cells[0] is not distinct[0] or not _is_text(cells[0]):
        return False
    if not str(cells[0].value).rstrip().endswith(("=", ":", "：")):
        return False
    return len(cols) > 2


def _header_text(t: Table, at, col: int) -> str | None:
    """Header of one column, with group labels above it joined: '2024 / Q1'."""
    if not t.header_row:
        return None
    if all(at(t.sheet, r, col) is None for r in [t.header_row, *t.data_rows()]):
        return None  # a spacer column: the group label on its left does not reach over it
    parts: list[str] = []
    for r in range(t.top, t.header_row + 1):
        c = at(t.sheet, r, col)
        if c is None and r < t.header_row:
            # an unmerged group label spans rightwards until the next label in its row; a merged cell covers
            # the columns it was merged over and no more (nor does one merged down, e.g. the key column's header)
            k = next((k for k in range(col - 1, t.c1 - 1, -1) if at(t.sheet, r, k) is not None), None)
            c = at(t.sheet, r, k) if k else None
            if c is not None and (c.row, c.col) != (r, k):
                c = None
        if c is not None and c.value is not None:
            text = str(c.value)
            if not parts or parts[-1] != text:
                parts.append(text)
    return " / ".join(parts) or None


def _describe_table(t: Table, at) -> None:
    taken: set[str] = set()
    for col in range(t.c1, t.c2 + 1):
        data = [at(t.sheet, r, col) for r in t.data_rows()]
        present = [c for c in data if c is not None]
        if t.key_col is None and present and len(present) == len(data) and all(_is_text(c) for c in present):
            values = [str(c.value).strip() for c in present]
            if len(set(values)) == len(values):
                t.key_col = col

        header = _header_text(t, at, col) or f"col_{col}"
        name, unit = split_label(header.replace(" / ", " "))
        formulas = [c for c in present if c.vtype == "formula"]
        kind = "derived" if len(formulas) * 2 > len(data) else "data"
        key = None
        fmts = Counter(c.number_format for c in present)
        t.fields.append(Field(col, header, unique(name, taken), unit, kind, key,
                              fmts.most_common(1)[0][0] if fmts else None))
    if t.key_col is None:
        t.key_col = _label_col(t, at)


def _label_col(t: Table, at) -> int | None:
    """The first column when it names the rows without being a strict key: text labels on at least half the rows,
    nearly all different (a statement's line items, where a blank row or a repeated 'Others' is normal), next to
    columns that hold values. Cells are then named after their row's label instead of its position."""
    rows = t.data_rows()
    labels = [str(c.value).strip() for c in (at(t.sheet, r, t.c1) for r in rows) if c is not None]
    first = [at(t.sheet, r, t.c1) for r in rows]
    if len(rows) < 3 or t.c2 == t.c1 or not all(c is None or _is_text(c) for c in first):
        return None
    if len(labels) * 2 < len(rows) or len(set(labels)) < 0.8 * len(labels):
        return None
    valued = any(c is not None and not _is_text(c) for r in rows for c in (at(t.sheet, r, k) for k in range(t.c1 + 1, t.c2 + 1)))
    return t.c1 if valued else None


def assign_field_keys(t: Table, keys: dict[CellKey, str]) -> None:
    for f in t.fields:
        if f.kind == "derived":
            counts = Counter(keys[(t.sheet, r, f.col)] for r in t.data_rows() if (t.sheet, r, f.col) in keys)
            f.key, f.share = (None, 1.0) if not counts else (counts.most_common(1)[0][0],
                                                              counts.most_common(1)[0][1] / sum(counts.values()))


# A column pattern that at least this share of the column's formulas follow: a cell that breaks it is likely a
# mistake, and copying the pattern is a safe fix. Below it the column mixes formulas (items and subtotals, several
# cases side by side) and a different formula may well be intended.
STRONG_PATTERN = 2 / 3


def field_anomalies(t: Table, cells: dict[CellKey, RawCell], keys: dict[CellKey, str],
                    refs_of: dict[CellKey, list] | None = None):
    """Cells in a derived column that break the column's pattern. Yields (cell, kind, detail, strong), `strong` when
    the column follows its pattern closely (STRONG_PATTERN).

    Not reported: anything in a column whose most common formula is not even a majority (no pattern to break or to
    miss); text in a computed column (a sub-heading, a note); a formula that differs from its column but is the one
    its row holds (_follows_row: a line computed across the table). With `refs_of` (each formula's references) also:
    a formula that adds up the rows above it (_adds_rows_above: a subtotal), an empty cell whose formula would have
    nothing to compute (_reads_nothing), and a constant that the column's formula reads (_feeds_column: its input)."""
    for f in t.fields:
        if f.kind != "derived" or f.key is None:
            continue
        strong, patterned = f.share >= STRONG_PATTERN, f.share > 0.5
        for r in t.data_rows():
            ck = (t.sheet, r, f.col)
            c = cells.get(ck)
            if c is None:
                if patterned and not (refs_of and _reads_nothing(t, f, r, cells, keys, refs_of)):
                    yield ck, "missing_formula", f"column '{f.header}' expects {f.key}", strong
            elif c.vtype == "text":
                continue
            elif c.vtype != "formula":
                if refs_of and _feeds_column(t, f, ck, keys, refs_of):
                    continue
                yield (ck, "hardcoded_in_formula_column", f"constant {c.value!r} where column '{f.header}' computes "
                       f"{f.key}", strong)
            elif (keys[ck] != f.key and patterned and not _follows_row(t, keys, ck)
                  and not (refs_of and _adds_rows_above(ck, refs_of))):
                yield ck, "inconsistent_formula", f"{keys[ck]} differs from column pattern {f.key}", strong


_MAX_READ = 500  # cells looked at to decide that a formula would read nothing


def _feeds_column(t: Table, f: Field, ck: CellKey, keys, refs_of) -> bool:
    """Whether the column's first formula reads this cell by itself: a rate written at the top of the column it
    applies to, the opening figure of a running balance. It is the column's input, not a value typed over a result."""
    model = next(((t.sheet, r, f.col) for r in t.data_rows() if keys.get((t.sheet, r, f.col)) == f.key), None)
    return any(ref.is_cell and (ref.sheet or t.sheet, ref.r1, ref.c1) == ck for ref, _ in refs_of.get(model) or ())


def _reads_nothing(t: Table, f: Field, row: int, cells, keys, refs_of) -> bool:
    """Whether the column's formula, written on `row`, would have nothing to compute: the cells of its own row that
    it reads are all empty (a spacer line, a year's total on a line with no figures for that year); for a formula
    that reads nothing on its own row, every cell it reads is. Its absence is then no omission."""
    model = next(((t.sheet, r, f.col) for r in t.data_rows() if keys.get((t.sheet, r, f.col)) == f.key), None)
    refs = refs_of.get(model) if model else None
    if not refs:
        return False
    rels = [ref.relativize(model[1], model[2]) for ref, _ in refs]
    own = [rel for rel in rels if not rel.ar1 and not rel.ar2 and rel.r1 == rel.r2 == 0]
    seen = 0
    for rel in own or rels:
        there = rel.absolutize(row, f.col)
        if None in (there.r1, there.c1, there.r2, there.c2):
            return False  # a whole column or row
        for r in range(there.r1, there.r2 + 1):
            for c in range(there.c1, there.c2 + 1):
                seen += 1
                if seen > _MAX_READ or (there.sheet or t.sheet, r, c) in cells:
                    return False
    return True


def _adds_rows_above(ck: CellKey, refs_of) -> bool:
    """Whether the formula reads a range of its own column above it (=SUM(E4:E91) in E92): a subtotal line, which
    is meant to differ from the rows it adds up."""
    sheet, row, col = ck
    return any(ref.sheet in (None, sheet) and ref.c1 == ref.c2 == col and ref.r1 is not None and ref.r1 < ref.r2 < row
               for ref, _ in refs_of.get(ck) or ())


def _follows_row(t: Table, keys: dict[CellKey, str], ck: CellKey) -> bool:
    """Whether the formula is the one at least two other cells of its row hold (the same in R1C1): it was filled
    across, as a subtotal line is in a statement with one column per period, and is no break in a column filled
    down. A formula written wrong in one cell matches neither its column nor its row."""
    sheet, row, col = ck
    return sum(keys.get((sheet, row, c)) == keys[ck] for c in range(t.c1, t.c2 + 1) if c != col) >= 2


def classify_roles(cells: dict[CellKey, RawCell], referenced: set[CellKey]) -> dict[CellKey, str]:
    roles = {}
    for ck, c in cells.items():
        if c.vtype == "formula":
            roles[ck] = "derived" if ck in referenced else "output"
        elif ck in referenced:
            roles[ck] = "input"
        else:
            roles[ck] = "label" if c.vtype == "text" else "orphan"
    return roles


def find_label(cells: dict[CellKey, RawCell], sheet: str, row: int, col: int) -> str | None:
    for c in range(col - 1, max(0, col - 4), -1):
        cell = cells.get((sheet, row, c))
        if cell is not None:
            return str(cell.value) if _is_text(cell) else None
    above = cells.get((sheet, row - 1, col))
    return str(above.value) if _is_text(above) else None


def cell_in(refs: list[Ref], sheet: str, row: int, col: int) -> bool:
    return any(r.sheet == sheet and r.contains(row, col) for r in refs)
