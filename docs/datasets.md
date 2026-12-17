# Datasets: folders of measurement files

Some data is not a workbook: the NIST AMMT "Overhang Part X4" release is a folder per part, a CSV file per layer
(250 per part), each row a measured point with 40 numeric columns and no header row. Parsed as workbooks, every file
became a workbook of its own, with no table found and one "unused constant" issue per cell. A **dataset**
(`sheetir/dataset.py`) reads the whole folder with DuckDB into one table instead:

```
measurements(part, layer, source_file, c01 … c40)     part: the number in the folder name (part01 -> 1)
                                                      layer: the number in the file name (L0125.csv -> 125)
```

`NaN` (or an empty field) is NULL. Part 1 (250 files, 1.19M rows) imports in about 5 seconds. The dataset is stored
like a workbook (`data/<id>/`, with `data.duckdb` and a `catalog.json` of one card), so the project catalog and the
query agent use it unchanged; its card warns the agent about columns empty for whole layers (no XCT values in layers
1–18) and columns where 0 stands for "nothing measured" (melt pool sizes at the start of a track).

- **Upload**: choosing a folder of CSV files in the upload dialog asks whether to import it as one dataset (files go up
  in batches with their paths: `POST /api/datasets`, `/{upload}/files`, `/{upload}/finish`). A CSV uploaded as a
  workbook that has no table, no formula and almost only numbers comes back with `suggest_dataset: true`, and the
  dialog offers to import it as a dataset instead. On the server: `sheetir dataset FOLDER --project ID`.
- **Column dictionary** (`sheetir/dictionary.py`): the columns are named from a table in the project's documents —
  numbered rows under a header with a unit column, such as the X4 description's Tables 1–3 ("11 Melt pool length mm
  Major axis of fitted ellipse, threshold 80"). The dataset view shows what was read, with the page of each row; the
  user edits and applies it, and the columns become `c11_melt_pool_length_t80` with their unit and definition on the
  card. Columns with the same name get what tells them apart in their definitions (`_t80`, `_t100`, `_t120` for the
  three thresholds; `_powder_leda_3x3` for an LWI view, light and filter), so a query cannot take one for another.
  The language model reads the table when the rules miss columns. `POST /workbooks/{id}/dictionary/suggest`,
  `PUT` / `DELETE /workbooks/{id}/dictionary`.
- **In the UI** a dataset opens on its overview (rows, parts, columns, the warnings, the dictionary) instead of the
  sheet structure; structure, SQL, analysis and twin views say they do not apply (the API answers 409
  `not_applicable`), and chat questions about it always go to the query agent.
- **What the agent is told**: every column of a dataset (name, unit, definition, value range) and its warnings are in
  the agent's system prompt, with rules for measurement data: never combine columns that measure the same quantity
  in different ways (use the one asked for, or the first, and say which), leave out 0 where it means nothing was
  measured, and answer "per layer" with one value per layer, a summary and a line chart. A question that asks per
  layer (or part) and gets an answer from no query grouped that way goes back to the model once.
- **Data browser**: the dataset view has three tabs, *Overview*, *Browse rows* and *Columns*. *Browse rows* lists the
  files (rows, share of zeros) and shows a file's rows with their line in the file, by groups of columns
  (`sheetir/dataset_rows.py` groups them by what tells them apart: melt pool at threshold 80, LWI powder view, …).
  A row that does not meet the filters stays, struck through. The rows that meet them download as CSV.
  `GET /api/workbooks/{id}/files`, `GET /api/workbooks/{id}/rows` and `rows.csv` (`file`, `part`, `layer_min`,
  `layer_max`, `layers=7,9`, `f=column:op:number` with op `eq ne gt ge lt le`, `cols`, `offset`, `limit`); a filter
  is a column, a comparison and a number, checked against the table's columns, never SQL.
- **Sources you can open**: an answer's source for a dataset is the rows its query read
  (`sheetir/agent/provenance.py`: the layers, part or file it kept and its comparisons of a column with a number),
  for example *part01 · layer 7 · c11_melt_pool_length_t80 > 0*. Clicking it opens those rows in the browser. A
  condition it cannot show (an OR, two columns compared) is left out, and the browser says so.
- **Corrections and versions**: a value is corrected as a workbook's cells are (see
  [What-if, history and corrections](twin.md#what-if-history-and-corrections)): click it in *Browse rows*, give the new number
  and a reason, and a pending correction is recorded (`C14`), addressed like a cell: `part01/L0005.csv!B12` is file
  `part01/L0005.csv`, column 2, data row 12 (`sheetir/dataset_edits.py`). Approving it in the Twin view's *History &
  corrections* (the only tab a dataset has there) copies the files with the value changed into a new dataset under
  the same name: the next version (`v2`), with the column names applied again. The files are never changed in place
  and older versions are kept; the project's chat answers from the newest version. Comparing versions lists the values
  that differ. Bringing back an older version is a correction too (every value that differs gets the older one);
  approved, the files are the older version's again, so that version is reused and becomes the newest.
- **The AI proposes corrections**: in the chat about a dataset (and only there) the agent has two more tools
  (`sheetir/agent/dataset_tools.py`): `find_values` finds the rows a person means (by file, layer, line or a
  condition such as *build time = 83000 in layer 5*, at most 20) and `propose_value_change` records a pending
  correction with the person's reason, marked *AI* in the history. Nothing changes until a person approves it there.
  Files may be named in full (`part01/L0005.csv`) or by their own name (`L0005`) when that is one file.
- **Analysis**: the *Analysis* button opens the dataset's data quality (`sheetir/dataset_report.py`, fixed rules, no
  AI, so the same data always gives the same result; cached in `quality.json`): what to look at (columns empty on
  some layers, zeros that mean *not measured*, negative values in a column that is otherwise never negative, constant
  columns, missing or short layers, and the columns with a few values far from the usual range: beyond 3 IQR of the
  quartiles, in under 1 % of rows), each with example lines that open in *Browse rows*; a column's average per layer
  (zeros left out where they mean *not measured*), rows per layer, which layers have values for each group of
  columns, a comparison by a column with 2 to 8 values (such as the commanded laser power) and every column's
  quality. `GET /api/workbooks/{wid}/quality`, `/trend?column=`, `/compare?by=&column=`, `/coverage`.
- **Data quality report**: *Exports* offers it for a dataset, as a web page (printable as PDF) and as Markdown, in
  the UI's language: the same findings and tables, the dataset's versions and its corrections
  (`data_quality_report.html`, `data_quality_report.md`). A workbook's exports are unchanged.
- **How it was computed**: every agent answer about a dataset shows, read from its SQL by SheetIR rather than written by the model
  (`sheetir/agent/method.py`), the columns used (in words, with unit and definition), the rows kept and the grouping.
  The number check only proves that the answer's figures came from a query; this shows whether it was the right one.

Back to the [README](../README.md).
