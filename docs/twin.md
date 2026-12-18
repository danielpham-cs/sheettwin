# Python twin, what-if and history

[← README](../README.md)

The **twin** is the workbook's formulas translated into Python, so SheetTwin can recompute the workbook with changed
inputs without Excel and without touching the file. Before anything relies on it, the translation is checked twice:
**V1** against the values Excel saved in the file, **V2** against an independent engine (pycel) on random inputs. On
top of it run what-if scenarios, sensitivity and goal seek; every analysis and every change to the data is kept in the
project's history, and changes to the data are proposed first and applied only once a person approves them.

![The history tree: versions of the file, analyses on branches, an approved correction that became version 2 and one waiting for approval](images/history.png)

## Python twin and verification (V1 / V2)

`sheetir twin` turns the workbook's formulas into Python and checks the translation before anything relies on it.

```bash
uv run sheetir twin samples/quotation.xlsx -o model.py     # a workbook (parsed first) or a SheetIR database
```

```
Python twin of samples/quotation.sheetir.db: PARTLY_VERIFIED (0.4s)
  translated  11/13 formula groups, 106/108 cells
    kept as Excel saved them: 1 cells, TODAY: its result changes on every recalculation or cannot be traced
    kept as Excel saved them: 1 cells, INDIRECT: its result changes on every recalculation or cannot be traced
  V1          NO_BASELINE: the file has no values saved by Excel ...
  V2          PASSED: 1166/1166 comparisons agree with pycel over 10 random scenarios plus the file's own inputs
  groups      2 untranslated, 11 v2_passed
```

**Translation** (`sheetir/transpile.py`). Each formula group is translated once: the anchor's formula is parsed into an
expression tree (Excel's operator precedence, `-2^2` = 4), references stay relative to the host cell as in R1C1, and
the tree becomes one Python function that runs at every member's position:

```python
def g7(m, row, col):
    # Quote!J2:J22 (21 cells)  =(RC[-1]-RC[-2])/RC[-1]
    return xl.div(xl.sub(m.c('Quote', row, col - 1), m.c('Quote', row, col - 2)), m.c('Quote', row, col - 1))
```

The functions run on `sheetir/xl.py`, which implements Excel's value rules (blank, text, logical, error values and
how they propagate, coercion, cross-type comparison, implicit intersection, array arithmetic inside `SUMPRODUCT`, `+`
and `-` that cancel to exactly 0, `ROUND` on the 15 significant digits Excel shows) and about 100 worksheet functions:
arithmetic and aggregates, `IF`/`IFERROR`/`AND`/`OR`, lookups (`VLOOKUP`, `HLOOKUP`, `MATCH`, `INDEX`, `LOOKUP`,
`CHOOSE`), conditional aggregates (`SUMIF(S)`, `COUNTIF(S)`, `AVERAGEIF(S)`, `SUMPRODUCT`), text, dates (`DATE`,
`WEEKDAY`, `EDATE`, `WORKDAY`, …) and finance (`PMT`, `IPMT`, `PPMT`, `NPV`, `IRR`, `XNPV`, `XIRR`, …).

A group is **not translated** when it uses a function outside that list, a volatile or untraceable function (`NOW`,
`TODAY`, `RAND`, `INDIRECT`, `OFFSET`, `CELL`), a link to another workbook, a structured reference, an array formula or
data table, or a defined name that is not a plain cell or range. Its cells keep the values Excel saved ("keep
baseline"); the reason is recorded, and nothing downstream of it is claimed as verified under new inputs.

**V1, against Excel** (L1 parity). The twin is run on the workbook's own inputs and compared with the values Excel saved
in the file, twice: *isolated*, where each formula cell is computed from Excel's saved values of the cells it reads (a
mismatch points at that cell's group), and *end to end*, where the whole workbook is computed from its constants alone
(what answers and scenarios use). Numbers must agree within 1e-9 relative, text exactly, errors by code. V1 needs a
file last saved by Excel; one written by another program has no saved values (`no_baseline`), and V2 is then the only
check.

A version SheetTwin writes itself (an applied fix, an approved correction, a typed edit) keeps Excel's saved values
only where they still hold: the saved results of every formula that reads an edited cell, directly or through other
formulas or ranges, are removed from the file (`fixes.stale_after`), and Excel recomputes them when it opens it. V1
then compares the formulas that still have a saved value, and its summary says how many have none. Without this, the
new formulas would be compared with results of the old inputs and the check would fail on a correct twin.

**V2, against an independent engine** (L2 differential testing). The twin and [pycel](https://github.com/dgorissen/pycel)
compute the same cells on the file's own inputs and on random scenarios (`--scenarios`, default 10; `--seed`). Each
scenario changes 30% of the inputs (up to 50): within the cell's data-validation rule when it has one, a lookup key
from the keys its lookup table actually holds, otherwise a number between half and one and a half times the observed
value (whole numbers stay whole). V2 compares every output and cells spread over every group (`--max-cells`, default
400) and stops after two minutes. Three ways pycel differs from Excel are counted as agreeing, because V1 shows the twin
follows Excel there: numbers turned into text (pycel writes 17 digits, Excel 15), `+`/`-` that cancel to 0 (pycel keeps
the 1e-9 noise), and `ROUND` at a .5 boundary (pycel rounds the binary value). Cells pycel is known to get wrong are
skipped: those reading a sheet named with a number, or a defined name several sheets define.

**Results** are kept in the SheetIR database: `twin_groups` (status per group: `verified`, `v1_passed`, `v2_passed`,
`failed`, `untranslated`, `unchecked`; the reason; the Python), `twin_mismatches` (cell, expected, got, and the
scenario's inputs) and the summary in `meta` under `twin`. `-o model.py` (or `twin.py` in the web UI's exports) writes
the twin as one Python module that needs only `sheetir.xl`:

```python
import model
values = model.compute({("Inputs", 3, 2): 300.0})   # copper price 300: every formula cell recomputed
values[("Quote", 2, 10)]                             # Quote!J2, the margin of Motor housing A (copper)
```

**Measured on real workbooks.** On the 325 workbooks with formulas (up to 20,000 each) in the cleaned Enron corpus
(`SheetJS/enron_xls`, `nuix/`, last saved by Excel), converted to `.xlsx` with LibreOffice (of their 222,825 numeric
formula results, all but one still equal what Excel saved in the original `.xls`), with `bench/eval_twin.py
--scenarios 3`:

| | Cells | Result |
|---|---|---|
| Formula cells | 275,603 | 267,315 translated (97.0%) |
| V1 isolated | 267,262 compared | 267,261 match Excel |
| V1 end to end | 267,262 compared | 267,262 match Excel |
| V2 | 183,404 comparisons | 183,404 agree with pycel |

What is not translated, in cells: two functions of a Hyperion add-in (4,358), links to other workbooks (2,082),
defined names whose workbook-level definition is unreadable (1,229), and `NOW` / `CELL` / `TODAY` (619). The one V1
isolated mismatch differs from Excel by 5e-9 on a sum of large amounts: the file stores the values it reads with 15
significant digits, and end to end (computed rather than read) the twin matches Excel exactly.

## What-if, history and corrections

The twin computes the workbook with some values changed, without touching the stored file (`sheetir/whatif.py`):

- **Scenario**: set any constant cells (`{"Inputs!B1": 3, "Calc!B3": "12%"}`, values as typed in Excel); the result
  lists each change (old -> new), every formula cell whose value changed (base, value, delta) and the key outputs.
  The base is the twin's own result with no change, so a difference comes from the change alone. A formula cell
  cannot be set: change what it reads, or propose a correction.
- **Sensitivity**: each input the target reads (labelled inputs first, up to 30) moved ±10 % on its own (`step`), and
  how far the target swings, largest first (a tornado chart's data), with elasticities.
- **Goal seek**: the value of one input that makes a target equal a goal, as Excel's Goal Seek: secant steps from the
  current value, then bisection in a bracket when those do not converge (step functions such as `COUNTIF`).

Every computed cell carries how far it can be trusted: `verified`, `v1_passed` / `v2_passed`, `unchecked` (no twin
check yet), `failed`, `depends_on_failed`, or `not_recomputed` — the cell is, or reads, a formula the twin could not
translate, which keeps Excel's saved value and so does not follow the change. Sensitivity and goal seek refuse a
`not_recomputed` target. On a workbook of 41,597 formulas a scenario takes 0.5 s, a sensitivity of 30 inputs 1 s.

**History.** Each analysis is a record in the project's `history.db` (`data/projects/<id>/history.db`), cited as
`S12` (analyses) or `C13` (corrections): which version of the file it used (workbook id and full SHA-256), every
changed cell counted from the stored workbook, its parent record, what came out, a fingerprint of every computed value,
who made it (the signed-in user, or the `by` name the client sends when users are not separated), from where (`user`,
`agent`, `api`), the SheetIR version and the twin's check status. Records and their events (`replayed`, `exported`,
`reapplied`, reviews) can only be added: triggers refuse any update or delete. Scenarios form a tree: continuing one
(`parent`) adds changes to its own, `reset` drops some. Going back is choosing a record — it holds all its changes, so
it can be replayed (`same` says whether today's twin gives every value it recorded), compared with another (on the same
version both are computed again and every differing cell is listed), exported as a copy of the workbook with its values
typed in (Excel recalculates when it opens it), or reapplied to a newer version of the file (each changed cell is
checked first: still a value, same label).

**Corrections.** Changing the data itself is proposed first — usually by the chat's model when the user asks for a
change ("the rate should be 3 %, fix it"), or through the API (`edits`, as typed in Excel: values or formulas, with a
reason; or taken from a scenario) — and shows the old and new contents and what it would do to the key outputs. The
user confirms it (approve), and only then are the edits written into a copy of the workbook, which is stored as the
file's next version (the earlier one stays). The model has a tool to propose but none to approve. A proposal made on a version that is no longer the newest is refused at approval.
Bringing back an older version is a correction too (`revert`): every cell that differs gets the older contents, and once
approved it becomes the newest version. The proposer can withdraw a proposal; a rejection needs a reason.
A change made directly in the Issues page (typed contents, or applied fixes) is recorded too, as an `edit`: already
applied, with who made it, the old and new contents and the version it became. Versions made before edits were recorded
have no record, but every version can still be compared with the one before it.

The history is stored with the project, in the data directory of the user (`SHEETIR_USER_HEADER`): with users
separated, only that user sees it (sharing a project between users is not built yet); without separation, everyone who
uses the server shares it and names who they are.

In the UI, the **Twin** view (分身, in the left rail; a badge counts the corrections waiting for approval) has five tabs:
**Verify** (run the V1 / V2 check, translation coverage, mismatches, per-group results, download `twin.py`),
**What-if** (type new values next to the inputs, try them, save them as a scenario, or continue one from the history),
**Sensitivity** (a tornado of how far a result swings), **Goal seek**, and **History & corrections** (every record with
its changes, results and timeline; recompute, export, compare two, continue, apply to the current version; approve,
reject or withdraw a correction; download a correction's corrected file and compare it with the version before it; and
the file's versions: each opens how it came about — the records that made it — and what changed from the version before,
with a proposal to go back to it). Actions that do not apply to a record are shown disabled, with the reason. The history is
shown as a git-style tree by default (a list view remains): the file's versions form the main line, analyses grow on
branches from the version they were computed on (continued ones on the same branch), and corrections, reverts and
direct edits branch off and merge back into the version they became once applied — pending ones stay open, rejected
and withdrawn ones are greyed out. Selecting a node shows it beside the tree; ticking two versions (or two analyses)
compares them. Who acts is the
signed-in account, or the name typed at the top of the view (kept in the browser). A chat answer that made a record
shows a link to it.

In the chat, questions such as "what if the rate were 3 %?" and requests to change the data are routed to the query
agent with five more tools — `model_cells` (inputs and key outputs with their cells), `what_if`, `sensitivity`,
`goal_seek`, which run on the twin and record each analysis in the history (source `agent`, the question as its note),
and `propose_correction`, which records a pending correction (`C13`) for the user to approve. The answer cites the record
(`S12`) like a query result, so its numbers are checked the same way, and the reply lists the records it made
(`records`).

The agent can also try a change without recording anything: `sandbox_edit` types values or formulas into a scratch
copy and recomputes it with the twin (`Engine.preview`), in memory. That is how it checks a fix before proposing
it, or answers "what would change if this were fixed?" ([chat](chat.md#the-workbook-environment)).

| Method | Path | |
|---|---|---|
| `POST` | `/api/projects/{pid}/scenarios` | `{workbook, changes, parent?, reset?, outputs?, note?, save?, by?}`; `save: false` computes without recording |
| `POST` | `/api/projects/{pid}/sensitivity` | `{workbook, target, inputs?, step?, parent?, note?, save?, by?}` |
| `POST` | `/api/projects/{pid}/goal-seek` | `{workbook, target, goal, changing, low?, high?, parent?, note?, save?, by?}`; the record's changes include the value found |
| `GET` | `/api/projects/{pid}/model-cells?workbook=&q=` | Inputs a scenario can change and result cells to analyze (key outputs first), with values and trust statuses; `q` searches every cell |
| `GET` | `/api/projects/{pid}/history?workbook=&kind=&status=` | Every record, newest first, with its status and events (`pending`, `approved`, … for corrections) |
| `GET` | `/api/projects/{pid}/history/{ref}` | One record with its full result |
| `GET` | `/api/projects/{pid}/history/compare?a=&b=` | Two analyses side by side |
| `POST` | `/api/projects/{pid}/history/{ref}/replay` | Compute again: `same`, and today's result |
| `POST` | `/api/projects/{pid}/history/{ref}/reapply` | `{to, force?}`: the same changes on another version of the file |
| `GET` | `/api/projects/{pid}/history/{ref}/export` | A copy of the workbook (`.xlsx`) with the record's values typed in |
| `GET` | `/api/projects/{pid}/history/{ref}/diff` | An applied change: the cells whose contents changed and the results that differ, version before against version after |
| `GET` | `/api/projects/{pid}/versions/{wid}` | One version: the records that made it (`made_by`) and what changed from the previous version (`diff`) |
| `GET` | `/api/projects/{pid}/versions/{wid}/diff?against=` | Any two versions of a file compared (the older as `a`) |
| `POST` | `/api/projects/{pid}/corrections` | `{workbook, edits \| from_scenario, reason, by?}`: a pending proposal |
| `POST` | `/api/projects/{pid}/corrections/revert` | `{workbook, to, reason, by?}`: propose bringing an older version back |
| `POST` | `/api/projects/{pid}/history/{ref}/approve` \| `reject` \| `withdraw` | `{by?, note?}`; approving stores the next version (`applied_as`); rejecting needs a note; only the proposer withdraws |

## Known limitations

- The twin does not know about hidden rows (`SUBTOTAL` counts them) or nested `SUBTOTAL` cells, and leaves
  untranslated every function outside `sheetir.xl.FUNCTIONS`; V1 catches a workbook where the first two matter. V2
  was measured only on workbooks of up to 20,000 formulas. pycel 1.0b30 is patched where it falls short (defined names
  with openpyxl 3.1, `ast.Str` removed in Python 3.14, `INDIRECT` / `OFFSET`; see `twin._pycel`).
- The twin is not vectorized with NumPy: one function per formula group, run cell by cell.
- What-if results are as good as the twin: cells marked `not_recomputed` keep Excel's saved values. A change that
  reaches a formula only through `INDIRECT` / `OFFSET` is not seen at all (SheetIR cannot trace those references), so
  the scenario then warns in general terms only.
- Exports and corrections need an `.xlsx` / `.xlsm` source. The `by` name is not checked against anything when users
  are not separated, and a project's history cannot yet be shared between separated users. The direct edit endpoint
  (`POST /api/workbooks/{id}/edits`, used by the Issues page) makes a new version without a proposal; it is recorded
  in the history as an `edit`.
