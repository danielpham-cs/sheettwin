# How SheetIR reads a workbook

[← README](../README.md)

**SheetIR** is the first stage of SheetTwin and the base of everything else. It parses a workbook into a layered,
queryable **intermediate representation (IR)** stored in one SQLite file (`ir.db`). The issues, the audit report, the
Python twin, the chat and the data catalog all read from it. Parsing is deterministic Python; no language model is
involved, so the same file always gives the same IR.

## What a parse produces

Given an `.xlsx` workbook (`.xlsm`, `.xls`, `.ods` and `.csv` are converted first), SheetIR produces:

| Output | Example (bundled sample workbook) |
|---|---|
| Every non-empty cell with its **role** | 251 cells classified as input, derived, output, label or orphan |
| **Formula groups**: cells that perform the same computation | 108 formulas → 13 groups (e.g. the 21-cell *Margin* column is one group) |
| **Tables** with a key column, fields and total row | `quote` (20 products, key = *Product*), `materials` |
| **Parameters** named from nearby labels, with units and allowed range | `copper_price` (TWD/kg, 100–1000), `labor_rate` (from defined name `LaborRate`) |
| A **semantic address** for every cell | `Quote!J13` → `quote["Cover plate"].margin` |
| The **dependency graph** | Trace any number back to its inputs |
| **Relations** read from lookups and conditional aggregates | `quote.material` → `materials.code`, returning `price_factor` (exact `VLOOKUP`, 20 cells) |
| **Issues** found during parsing | Inconsistent formula in a column, constant typed over a formula, hard-coded `1.15`, unused values, `TODAY()`, `INDIRECT` |
| **Self-check** results | Formula coverage, independent re-derivation of groups, cycle detection |
| An **audit report** (HTML, printable to PDF, or Markdown) | Findings by severity, each explained, with the parse verification |
| **Answers** to questions, grounded in the IR (optional language model) | *Which products use material CU?* → the 9 products, from a SQL query, numbers checked |

The original workbook is never modified.

## Architecture

```mermaid
flowchart LR
    X["Workbook<br/>.xlsx · .xls · .ods · .csv<br/>(never modified)"] --> CV["convert.py"] --> L0
    subgraph SheetIR["SheetIR build (deterministic)"]
        L0["L0 Raw<br/>loader.py"] --> L1["L1 Formula<br/>formula.py · refs.py"]
        L1 --> L2["L2 Structure<br/>groups.py · structure.py · relations.py"]
        L2 --> L3["L3 Semantic<br/>build.py"]
        L3 --> CK["Self-checks + independent re-read<br/>build.py · verify.py"]
    end
    CK --> DB[("ir.db<br/>SQLite")]
    DB --> ISS["Issues, fixes, audit report<br/>explain.py · fixes.py · report.py"]
    DB --> TW["Python twin, V1 / V2<br/>transpile.py · xl.py · twin.py"]
    TW --> WI["What-if, sensitivity, goal seek<br/>whatif.py"] --> HI[("history.db<br/>history.py")]
    DB --> CAT["Clean tables + catalog<br/>clean/ · catalog/ (DuckDB)"]
    CAT --> AG["Agent and its environment<br/>agent/"]
    DB --> AG
    ISS --> AG
    WI --> AG
    AG <--> GW["LLM gateway<br/>llm.py"] <--> M["OpenAI-compatible endpoint<br/>(Ollama, vLLM, llama.cpp, cloud)"]
    ISS & TW & HI & AG --> API["FastAPI<br/>web/app.py"] --> UI["Browser app<br/>frontend/ (Next.js)"]
    DB --> CLI["CLI<br/>build · trace · sql · twin"]
```

The rest of this page covers the SheetIR build. The twin is in [twin.md](twin.md), the catalog and agent in
[chat.md](chat.md).

The IR has four layers. Each layer is derived from the one below it:

| Layer | Holds | Built by |
|---|---|---|
| **L0 Raw** | Cells, constants, formulas, cached values, number formats, Excel Tables, defined names, data validation | `loader.py` |
| **L1 Formula** | Tokens, resolved references (A1, cross-sheet, defined names, `Table[Column]`), R1C1 templates, literals, dependency edges | `formula.py`, `refs.py` |
| **L2 Structure** | Formula groups, tables (header, key column, total row, fields), cell roles, anomalies, relations | `groups.py`, `structure.py`, `relations.py` |
| **L3 Semantic** | Names for parameters, fields and outputs; semantic address of every cell | `build.py` (slugs from labels; LLM renaming is a later stage) |

## How the analysis works

### 1. Read the workbook (L0)

`openpyxl` opens the file **twice**: once for formulas and once with `data_only=True` for the values Excel last calculated. The cached values are the ground truth for later L1 parity checks. The loader also reads Excel Tables, defined names (global and sheet-scoped), data validation rules and merged ranges. Array formulas and data tables are flagged.

### 2. Parse formulas and normalize references (L1)

Each formula is split by openpyxl's tokenizer. Range operands are then resolved:

- **A1 references**, including `$` anchors, whole columns/rows and quoted sheet names, are parsed by `refs.parse_ref`.
- **Defined names** are resolved to their target ranges.
- **Structured references** (`Sales[Amount]`, `[@Qty]`, `Sales[[#This Row],[Price]]`) are resolved against Excel Tables.
- **External links**, `#REF!`, unknown sheets and unresolvable names become issues.

Every reference is converted to **relative R1C1 form**, which makes a formula independent of its position:

```
F2:  =D2*E2*$H$1   →  =RC[-2]*RC[-1]*R1C8
F3:  =D3*E3*$H$1   →  =RC[-2]*RC[-1]*R1C8     same key = same computation
```

Ranges are kept as single nodes and are not expanded cell by cell, so `VLOOKUP(x, A1:Z10000, …)` adds one edge, not 260,000. Numeric literals are recorded with the function that encloses them. This lets the auditor ignore structural arguments such as a `VLOOKUP` column index.

### 3. Group formulas (L2)

Adjacent cells with identical R1C1 keys are grouped: first down columns (`axis = col`), then across rows (`axis = row`). Anything left over becomes a single-cell group. A group is one vectorizable computation. Later stages name, explain and translate groups, not thousands of individual cells.

### 4. Detect tables and roles (L2)

- **Tables**: declared Excel Tables are used first. Otherwise, a run of two or more adjacent header-like cells is **scored** as a possible header (`HandScorer` in `tablemodel.py`, threshold 0.7), and needs at least two body rows below it. Header-like cells are text, dates, runs of consecutive years (`2023 | 2024 | 2025`), and numbers or formulas formatted as headers (bold, fill or bottom border). Evidence adds up:

  | Signal | Weight |
  |---|---|
  | Share of cells that read as labels (text, date, year run, or formatted unlike the cell below) | 0.40 |
  | Some column switches from a label to a value below the header | 0.30 |
  | ... scaled by the share of columns that do | 0.15 |
  | Share of cells formatted unlike the cell below | 0.30 |
  | Share of columns where a filled-down formula group starts right below | 0.30 |
  | Header labels are distinct | 0.10 |

  Plain text labels over numbers pass on their own. Formatting lets all-text tables and numeric headers pass, and formula columns raise the score. The score is stored as the table's `confidence`. Header cells that a formula references individually are treated as input values, not headers.

  `sheetir build --tables model` (or `build_ir(..., table_scorer="model")`) uses classifiers trained on StatSheets instead, for both the header row and the header rows above it; the confidence is then the model's probability. They are more accurate on statistical tables (see [Table detection benchmark](benchmarks.md#table-detection-benchmark)) but were trained without formulas, so they miss some business layouts the hand weights handle: styled all-text tables, formula columns as evidence, and a form field (`Customer | ACME`) directly above a header. The scorer used is recorded in `meta.table_scorer`.
- **Header rows**: the header is compared with the first row below it that holds values, so a units row (`$m | $m`) or a section heading may sit in between. When several label rows stand over the values, the lowest one is the header; a blank row may part it from the values when its labels all differ (`Q1 | Q2 | Q3 | Q4`, a blank row, then the figures), while a row that repeats one label is a line of units. Up to ten rows directly above the header row are joined into field headers (`2024 / Q1`) when they hold two or more labels that are merged across columns, merged down, written once and left blank to their right, each the first line of the label right under it (`Amount` over `in Dispute`), or fill most columns (series metadata such as unit and frequency). They are looked for again once blocks side by side are joined: one merged year over each block is a group label over the whole table, though over one block alone it could be a title. A merged label covers the columns it was merged over and no more. A single title, or a blank row, ends the header. A label ending in `=` or `:` with one value after it (`IRR =` | 23.5%) names that value and starts no header.
- **Stub column**: a column to the left with an empty header cell over text labels (row names in statistical tables) joins the table, also across one empty spacer column.
- **Period numbers**: a row of whole numbers counting up from 0 or 1 in at least four adjacent cells (`0 | 1 | 2 | ... | 10`, the years of a projection) over a column of line items heads a table, although formulas read those numbers (`=IF(C23>$C$6,0,1)`) and the first rows may fill only year 0. Its body is every row with a line item, past up to three blank rows, down to the last one with values under the periods; a row with values but no line item ends it. A table whose header has an empty corner over the line items is named after the title right above it (`cap_budg_ws_growth_rates`).
- **Side by side**: detected tables at most one column apart, with headers within one row of each other and nearly the same body rows, are one table split by spacer columns and are merged. A detected table that then lies inside another one, under a row holding no text, is the lower part of a block whose body broke off, and is dropped.
- **Columns across a spacer**: headed columns one empty spacer column away join the table when they hold cells on at least half of its rows and end where it ends: a column on its own (a header run needs two cells side by side), or a block too sparse to be found (a year with one quarter reported). Tables are widened to the left first: across a spacer, a column of row labels belongs to the values on its right.
- **Body**: the body runs down while rows have content. Up to three rows that are empty across the table's value columns (blank rows, or section headings in the stub column) are skipped when the row after them continues the same label/value pattern per column; they are recorded as gaps (not rows with missing formulas). A new header after them, or four such rows, ends the table. A trailing row with a "Total" label, or an aggregate over the column above, becomes the **total row**, also after a blank row, and also when one or two stray rows follow it (a check figure, a lone note): those rows are left out of the table. The first all-text, unique column becomes the **key column**; failing that, the first column when it holds text labels on at least half the rows, nearly all of them different (the line items of a statement, where a blank line or a second `Others` is normal). Cells are then named after their row's label (`statement["Gross profit"]._2024_q1`), a repeated label with a number added.
- **Fields**: a column whose cells are mostly formulas is `derived`, and its majority R1C1 key is the column's pattern. Cells that break the pattern are reported as issues (see [what is not reported](#detected-issues)).
- **Roles** come from the dependency graph:

| Role | Rule |
|---|---|
| `input` | Constant that a formula references |
| `derived` | Formula that another formula references |
| `output` | Formula that nothing references |
| `label` | Text that nothing references |
| `orphan` | Non-text constant that nothing references |

### 5. Read relations from formulas (L2)

Table boundaries and names are guesses; a lookup formula is a fact. `=VLOOKUP(B2, Materials!$A$2:$C$4, 3, FALSE)`
says that `B2` is matched against `Materials!A2:A4` and that the answer comes from `Materials!C2:C4`. The formula
parser records every function call with its arguments (nested calls included), and `relations.py` turns the
following calls into relations:

| Function | Value | Matched against | Returns | Match mode |
|---|---|---|---|---|
| `VLOOKUP` / `HLOOKUP` | 1st argument | First column / row of the table | Column / row given by the index | `exact` only with `FALSE`/`0`; omitted means `approximate` |
| `XLOOKUP` | 1st | 2nd | 3rd | `exact` by default; `approximate` (`-1`/`1`), `wildcard` (`2`) |
| `INDEX(…, MATCH(…))` | `MATCH` 1st | `MATCH` 2nd | `INDEX` array (or its column) | From `MATCH`; recorded once as `INDEX/MATCH` |
| `MATCH` / `XMATCH` alone, `LOOKUP` | 1st | 2nd | `LOOKUP` 3rd, otherwise none | `MATCH` defaults to `approximate`, `XMATCH` to `exact` |
| `SUMIF(S)`, `COUNTIF(S)`, `AVERAGEIF(S)`, `MAXIFS`, `MINIFS` | Criterion | Criteria range (one relation per pair) | Aggregated range | `equal` when the criterion is a plain cell, else `condition` |

Each relation is then placed on the detected tables. The table holding the lookup value is the **from** side, and the
table holding the key range is the **to** side, with field names where a range is exactly one column. This is the
equivalent of a foreign key. A range computed at run time (`INDIRECT`, `OFFSET`) is recorded with no key range.

An approximate lookup over a mostly-text key range is reported as `approximate_lookup`, because it silently returns
wrong rows unless the keys are sorted. Approximate lookups over numbers (bracket tables) are legitimate and are not
reported.

### 6. Name things (L3)

- **Parameters**: inputs outside tables. Each is named from the label to its left (or above) or from a defined name, and labels like `Copper price (TWD/kg)` are split into a name (`copper_price`) and a unit (`TWD/kg`). Data validation rules become the parameter's domain. A two-column *label | value* block whose values are referenced one by one is treated as a parameter list.
- **Table cells**: `table["row key"].field`, and `table.total.field` for total rows.
- **Other formulas**: `outputs.<label>` or `calc.<label>`.

Names are deterministic slugs. A later stage will let an LLM propose better names; only names change, never structure.

## Detected issues

Each issue is explained in plain language in the app (`sheetir/explain.py`, English and Traditional Chinese), shown in
an excerpt of the sheet, and comes with a recommended fix where one is safe (`sheetir/fixes.py`).

| Kind | Severity | Meaning |
|---|---|---|
| `inconsistent_formula` | high | A cell's formula differs from its column's pattern |
| `hardcoded_in_formula_column` | high | A constant where the column otherwise computes a formula |
| `row_mismatch` | high | A formula reads a cell from another row, while the rest of its column reads its own row |
| `col_mismatch` | high | The same across a row: a formula reads a cell from another column, while the formulas of its row written like it read their own column (`G61 = …*F38` where `F61` and `H61` read `F38` and `H38`) |
| `range_omits_adjacent` | high | A total (`SUM`, `AVERAGE`, `MIN`, `MAX`, `COUNT`, `PRODUCT`, `SUBTOTAL`) whose range stops short of the values right next to it: `I34 = SUM(I9:I33)` while `I8` holds the same formula as `I9:I31`. See below |
| `broken_ref` | high | Formula contains `#REF!` |
| `external_link` | high | Reference to another workbook |
| `unknown_sheet` | high | Reference to a sheet that does not exist |
| `parse_error` | high | Formula could not be tokenized |
| `data_table` | high | What-if data table (unsupported) |
| `cycle` | high | Cell is part of a circular reference |
| `missing_formula` | medium | Empty cell inside a derived column |
| `hardcoded_constant` | medium | Business constant inside a formula; one issue per group |
| `approximate_lookup` | medium | `VLOOKUP`/`MATCH`/… without exact match over text keys; one issue per group |
| `dynamic_ref` | medium | `INDIRECT` / `OFFSET`: dependencies cannot be known statically |
| `volatile` | low | `NOW`, `TODAY`, `RAND`, … |
| `unresolved_ref` / `unresolved_name` | medium | Structured reference or name that could not be resolved |
| `array_formula` | low | Array (CSE) formula |
| `orphan` | low | Constant that no formula uses |

**Breaks of a column's pattern** (`inconsistent_formula`, `hardcoded_in_formula_column`, `missing_formula`) are
reported only where the column has a pattern (its most common formula is a majority) and the cell is not one of the
lines a table normally holds besides its items: a formula that is the same across its row (at least two other cells
of the row hold it: a subtotal line of a statement with one column per period); a formula that adds up the rows above
it in its own column; an empty cell on a row where the column's formula would have nothing to read (a spacer line, a
year's total on a line with no figures that year); a constant that the column's first formula reads (the opening
figure of a running balance, a rate written at the top of its column); and text (a sub-heading, a note). The total
row and the rows after it are no rows of the column.

**Totals that stop short** (`range_omits_adjacent`) are Excel's *formula omits adjacent cells*, without the false
alarms that rule is known for. Only a formula that is one call of the function counts (`=-SUM(B12:B15)+SUM(B53:B55)`
picks its cells), over ranges in line with it (a running total `=SUM($B$2:B5)` is not). A value next to the range is
left out when it is like the values the range holds (the same formula as one of them, or a typed-in number among
typed-in numbers), and is not a header, a year above other numbers, or a value another formula deals with: one that
adds it to the total, or the total of the next block along the same line. Before a column's range, any formula reading
the value excuses it; before a row's range nothing is looked at (a row's volume and price precede its days), nor are
cells between two ranges of the call. The fix widens the range over the run of such values (`SUM(I8:I33)`).
On the [Enron Errors Corpus](https://spreadsheets.sai.tugraz.at/?p=343) (36 documented errors in 29 workbooks) it finds
7 of the 15 range errors at the documented cells; the earlier rules found 2. Over the corpus's 57 workbooks (faulty
and corrected) it raises 43 issues, 38 of them at documented errors; on Damodaran's valuation models and the industry
tables, none.

## Self-checks

Every build verifies its own output and stores the results in `checks`:

| Check | Level | Passes when |
|---|---|---|
| `formula_coverage` | error | Every formula cell belongs to exactly one group |
| `group_translation` | error | openpyxl's `Translator`, an independent implementation, re-derives every group member from the group's anchor formula, and the result matches the original text |
| `acyclic` | error | No circular references |
| `references_resolved` | warning | All names and structured references resolve |
| `cached_values_present` | warning | Every formula cell has a value cached by Excel. Files written by openpyxl, including the sample, have none; save the file in Excel to get them |

## Parse status

Every build ends with an independent check (`sheetir/verify.py`, which imports nothing else from SheetIR): the
workbook is re-read with plain openpyxl and compared with the database. The report and a status are stored in `meta`
(`parse_status`, `verification`) and shown by `sheetir build`, in the web UI's status badge and *Verification report*:

| Status | Meaning |
|---|---|
| `verified` | Contents, rebuild, references and formula groups all match, and every formula can be traced |
| `partial` | All checks match, but some formulas cannot be traced fully (`INDIRECT`/`OFFSET`, links to other workbooks, unresolved names, `#REF!`) |
| `check_failed` | A check found a difference: the result may be wrong |
| `unverified` | Not checked: built by an older SheetIR, or the check itself could not run |
| `failed` | The file could not be parsed (web UI only; the upload is kept with `error.json`) |

The report also lists the parts of the file SheetIR does not model (macros, pivot tables, charts, external links,
comments, images, slicers), read from the package's part names.

`.csv`/`.tsv`, `.xls` and `.ods` files (recognized from their bytes, not their names) are converted to an `.xlsx`
first (`sheetir/convert.py`), and the parse and its check both read that conversion. Each leaves a warning in
`meta.load_warnings`: `from_csv` (one sheet of values; encoding and delimiter detected; numbers, dates, percentages and
booleans typed, ids with leading zeros kept as text), `from_xls` plus `formulas_dropped` (xlrd reads values, cached
results, merges, formatting and names, but not formulas), `from_ods` (formulas translated from OpenFormula to Excel
syntax, with their cached results).

Files that cannot be read raise `WorkbookError` with a `kind`: `legacy_xls` (`loader.load` given an .xls directly),
`encrypted` (password protected), `not_a_workbook`, `corrupt`. A workbook whose formatting part is unreadable is read
again without it (warning `styles_dropped` in `meta.load_warnings`): cells and formulas are kept. In the web UI a
failed upload stays in the list with the reason, what to do, its technical details and *Re-parse* / *Remove*;
uploading any other type is refused with a message naming the type. Any other error while parsing is
recorded as `parse_failed` with the original kept, so it can be re-parsed once SheetIR is fixed.

## Known limitations

- Table detection uses hand-set weights by default. The learned scorer (`--tables model`) was trained only on
  statistical tables from public agencies, without formulas; it has not been evaluated on business workbooks. The
  table-extent rules (stub columns, gaps, side-by-side merging) were tuned on StatSheets itself. Transposed tables
  (headers down the first column) are not detected as tables (their formulas still group by row), and two tables side
  by side with no blank column between them are read as one. Wrong tables can be corrected by hand (see the
  [user guide](user-guide.md#fixing-tables)).
- `INDIRECT`/`OFFSET` dependencies are flagged but not resolved. Where their arguments are constants, the Issues page
  suggests a plain reference to replace them with.
- Relations are read only from the functions listed above. Joins written as `SUMPRODUCT((A=B)*…)`, `FILTER` or array
  arithmetic are not recognized, nor is the array form of `LOOKUP`. Relations do not yet feed back into table
  detection (for example to choose the key column).
- 3D references (`Sheet1:Sheet3!A1`) are reported as unresolved names. Defined names that hold constants or formulas,
  rather than ranges, are not resolved.
- A `.xls` file is read with xlrd, which cannot read formulas: its formulas are lost. Convert it to `.xlsx` first
  (Excel, or LibreOffice: `soffice --headless --convert-to xlsx file.xls`).
- The rules were tuned on the sample, StatSheets and the Enron corpora. On large real workbooks the low-severity
  findings can be many (unused values, deliberate circular references); filter the Issues page by severity.
