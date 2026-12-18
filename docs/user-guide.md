# Using the app

[← README](../README.md)

Open `http://127.0.0.1:8765/app/` (see [setup](setup.md) to start the server). The rail on the left holds, from top
to bottom: **Add**, **Files**, **Chat**, **Structure**, **SQL**, **Analysis** and **Twin**, then the theme (light or
dark) and the language (English or Traditional Chinese, 中 / EN; chat replies follow it). The bar at the top shows the
project and the file on screen, with its version (`v1/2`), and switches between them.

## Adding data

**Add** opens the upload dialog: drop one or more `.xlsx`, `.xlsm`, `.xls`, `.ods`, `.csv` or `.tsv` files, or load
the sample workbook. Each file is parsed and checked at once; a notice says whether the parse was verified.

- The same bytes uploaded again open the existing result instead of adding another.
- A file with the same name and different content becomes the next **version** of that workbook (`v2/2`). Fixes and
  corrections made in SheetTwin also become new versions. Older versions stay, and any two can be compared.
- The original file is never modified: SheetTwin works on a copy.

**Projects** group workbooks (the project menu in the top bar: create, rename, move files between projects). The chat
of a project answers from all its files. The *default* project holds every file no other project holds.

**Files** lists what SheetTwin made from the workbook, with preview and download: the original, the SheetIR database
(`ir.db`, for any SQLite tool), `model.json`, CSVs of cells, issues and formula groups, the
[audit report](#audit-report) as HTML and Markdown, and `twin.py` after a twin check. *Source file* shows where the
result came from (name, version, SHA-256, upload times, the SheetIR version that parsed it) and compares it with
another version: the cells added, removed or changed.

## Chat

Ask about the workbook in plain language: what it does, its tables and parameters, its data (*which products use
CU?*, *total steel use?*, *chart margin by product*), how a number is calculated, its issues, what happens if an
input changes, or what a fix would change (*try the fix and tell me what changes*). A message that is only a cell id
such as `Quote!J13` gets a card with its formula, group, issues and calculation chain.

With a [language model](chat.md) configured, an agent answers: it looks at cells and formulas, queries the tables,
reads the audit and tries changes in a sandbox. A reply shows the model, whether every number in it was checked
against what the agent read, its sources (sheets, ranges and cells), the steps it took with the tool each one used,
what it tried in the sandbox (the cells typed into, before and after), and a chart when asked. Asked to fix
something, it records a proposal for you to approve under **History & corrections**; it cannot change the data
itself. Cell ids in a reply are links. Without a model, built-in rules answer, and a reply from the rules after a model failure says so.

Conversations are kept per project on the server, listed beside the chat with a search box. **Context** opens the
project's instructions and documents for the model (terms, units, business rules). When a question defines a term
(*GM means gross margin*), the chat offers to remember it; **Remember** adds it to the instructions
([details](chat.md#projects-conversations-and-context)).

## Sheet structure

A spreadsheet-like grid of each sheet, in three modes. *Structure* tints every detected table (header rows, body,
total row, key column) and outlines it, and marks parameters and outputs outside tables. *Roles* colors cells as
input, computed, output or unused. *Excel* shows the workbook's own fonts, fills, borders and column widths. Issue
cells are outlined, and *Show formulas* shows formulas instead of values.

Clicking a cell shows where it sits (*table quote → row "Cover plate" → field margin*), its formula and R1C1 pattern,
its value, the calculation group it belongs to, its issues (explained) and every cell it is calculated from, with
links to the dependency graph and the chat. Clicking a table shows its header, body, key and fields. **Fix tables**
corrects the detected tables by hand (see [below](#fixing-tables)). Large sheets are drawn in a window of 400 rows ×
52 columns that moves to the cell you open.

## SQL

SQL against the workbook's SheetIR database, with example queries and the tables and columns of the schema (click to
insert); errors are marked as you type. Only `SELECT` / `WITH` is accepted and the database is opened read-only; up
to 500 rows, downloadable as CSV. Cell ids in the result open the cell in the sheet structure. The schema is in the
[reference](reference.md#schema).

## Analysis

Three tabs:

- **Issues**: every open issue, most severe first, filterable by severity, 50 per page. Each is explained in plain
  language and shown in an excerpt of the sheet, with the cell that breaks the pattern next to cells that follow it.
  **Resolve** offers a recommended fix (the column's formula, a constant moved into an input cell, an exact-match
  argument, a widened range…), which you can edit before applying; SheetTwin previews what it would change, writes
  it into a copy and saves it as the next version, re-verified. An issue that is intended can be ignored, with a
  note; it stays ignored in later versions until reported again. The list of issue kinds is in
  [how it works](how-it-works.md#detected-issues).
- **Charts**: cell roles and issue severity (donuts), issue kinds, cells and formulas per sheet; and for a detected
  table, a numeric column per row or summed by a text column. Formula columns have values only if the file was last
  saved by Excel (or the twin has computed them).
- **Dependency graph**: *Overview* draws one node per formula group, data column or parameter, so a filled-down
  column is a single node; hovering a node highlights its calculation chain, and nodes with issues get a badge.
  *Trace from output* starts from a result and walks up to its inputs; *Cell trace* shows one cell's precedents (3
  levels up) and dependents (2 down). Filter by worksheet. Very large graphs are cut to the nodes closest to what
  you look at, with a notice.

## Twin & history

Recomputes the workbook with its Python twin: **Verify V1/V2** (how much was translated and whether it matches Excel
and an independent engine), **What-if**, **Sensitivity**, **Goal seek**, and **History & corrections**, a git-style
tree of the file's versions, the analyses made on them and the corrections waiting for approval (the rail's badge
counts them). See [twin.md](twin.md).

## Sample workbook

`sheetir sample` writes a synthetic quotation workbook (4 sheets, 20 products) with deliberately planted problems:

| Cell | Planted problem | Detected as |
|---|---|---|
| `Quote!I13` | Overhead factor 1.12 instead of 1.15 | `inconsistent_formula` |
| `Quote!G17` | Labor cost typed as `3250` in a formula column | `hardcoded_in_formula_column` |
| `Quote!I*` | Overhead `1.15` hard-coded in 19 formulas | `hardcoded_constant` |
| `Inputs!B9` | Value that no formula uses | `orphan` |
| `Report!B1` | `=TODAY()` | `volatile` |
| `Report!B6` | `=INDIRECT(...)` | `dynamic_ref` |

As a side effect, SheetIR also flags `Quote!E17` as an orphan: because `G17` was typed over, that row's labor hours no longer affect anything.

## The older structure browser

`/legacy` is the first UI, the single file `sheetir/web/static/index.html`; it needs no Node build:

| Tab | Contents |
|---|---|
| **Overview** | What was found, in plain sentences; key counts (tables, parameters, results, calculations, lookups, issues); each parsing step with its numbers and self-checks; a minimap of every sheet showing its tables, inputs, results and issues; the issues that need attention, explained; how to query the result |
| **Sheets** | Spreadsheet-like grid in two modes. *Structure* tints each detected table (header rows, body, total row, key column) and outlines it, and marks parameters and results outside tables; *Roles* colors cells as input, derived, result or unused. Issue cells are outlined, a *formulas* switch shows formulas instead of values, and the tables on the sheet are listed above the grid. Clicking a table shows its header, body, key and fields; clicking a cell shows where it sits (*table quote → row "Cover plate" → field margin*), its formula and pattern, its calculation group, its issues (explained), and its precedents and dependents. Every reference is clickable, including other sheets |
| **Tables & names** | Tables with their fields (*Show on sheet*), parameters (value, unit, allowed values), results outside tables, lookups between tables, and calculation groups |
| **Issues** | All issues with a plain-language explanation, filterable by severity; click to jump to the cell |
| **SQL** | Ad-hoc SQL against the IR, with preset queries. Only `SELECT`/`WITH` is accepted, and the database is opened read-only |

The header also offers **Download .db** (the SheetIR database, for any SQLite tool) and **Re-parse** (parse the
stored copy again after upgrading SheetIR; a banner suggests it when a database was built with an older IR schema).
The address bar keeps the current view (`#wb=…&view=sheet&sheet=Quote&cell=Quote!J13`), so links and reloads land on
the same cell. Loading the sample again reuses the same entry; the ✕ beside a workbook removes the stored copy and
its database (never the original file).

## Fixing tables

Table detection is a guess, so the user can correct it. In the web UI's sheet structure view, **Fix tables** turns the
grid into an editor: drag across cells to select a range, add it as a table, set its header row count and whether its
last row is a total, rename or remove tables, and save. Saving re-parses and re-verifies the workbook; that sheet then
uses exactly the user's tables (`source = "user"`, shown as *Edited*) on every later parse, while other sheets keep
automatic detection. *Back to automatic detection* drops the correction. A new version of the same file (same file name)
starts with the corrections of the latest version that has some, so they are not drawn again (the upload's reply says
`learned: {"tables_from": id}`); when they no longer fit the new file (a sheet is gone), it is parsed with automatic
detection instead.

Corrections are stored per result in `data/<id>/overrides.json` (`{"sheets": {"Sheet": [{"range": "A5:M40",
"header_rows": 1, "total": false, "name": "…"}]}}`) and recorded in `meta.user_tables`. The API validates them (a real
range, at least one body row, no overlaps). From Python, pass the same structure to `build_ir(..., user_tables=...)`.

## Audit report

`sheetir/report.py` writes an audit report from the IR with fixed queries; no language model is involved, so the same
database always gives the same report. It contains:

1. **Summary**: issues by severity, what to fix first, parse status, workbook size (sheets, cells, formulas, groups,
   tables, parameters), and a note when the file holds no values calculated by Excel.
2. **Findings**, by severity and then by kind: a plain-language explanation of the kind, and for each finding its cell,
   semantic location, formula and technical detail.
3. **Parse verification and coverage**: the independent re-read checks, formulas that cannot be traced fully, parts of
   the file SheetIR does not model, and the self-checks.
4. **About this report**: how it was produced and what rule-based checks cannot prove.

It comes as a self-contained HTML page (no external resources, with print styles, so the browser can save it as PDF)
and as Markdown with the same content, in Traditional Chinese or English. In the app it is under **Files** (轉換檔案); over
HTTP it is `/api/workbooks/{id}/exports/audit_report.html` or `.md` with `?lang=zh|en`. The technical detail column is
the raw output of SheetIR's rules (English, R1C1 notation).
