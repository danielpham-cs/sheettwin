# Reference: command line, HTTP API, storage

[← README](../README.md)

## Command line

| Command | Description |
|---|---|
| `sheetir sample [OUT]` | Write the sample workbook (default `samples/quotation.xlsx`) |
| `sheetir build XLSX [-o DB] [--tables hand\|model]` | Parse a workbook; prints counts, checks and issues. `--tables model` recognizes header rows with the trained classifiers. Exits with code 1 if an error-level check fails |
| `sheetir trace DB CELL [--depth N]` | Print the precedent tree of a cell, e.g. `Quote!J13` |
| `sheetir sql DB QUERY` | Run SQL against an IR database |
| `sheetir twin DB\|XLSX [-o model.py] [--xlsx] [--scenarios N] [--seed] [--max-cells N] [--no-v2]` | Translate the formulas to Python and verify them (V1 against Excel's saved values, V2 against pycel); results go into the database, `-o` writes the twin as a module. Exits with code 1 if a check fails |
| `sheetir serve [--host] [--port] [--data]` | Start the web UI |
| `sheetir mcp [--data] [--http] [--host] [--port]` | Serve the parsed workbooks to MCP clients (see below) |

`python -m sheetir ...` works as well, and is the way to run it where Windows application control blocks the
`sheetir.exe` launcher that `pip` / `uv` create.

## MCP server

`sheetir mcp` gives any [Model Context Protocol](https://modelcontextprotocol.io) client (Claude Desktop, Claude
Code, an IDE agent) tools over the workbooks in a data directory that `sheetir serve` has already parsed
(`sheetir/mcp_server.py`): the clean tables, the audit's issues, cell traces and the twin's what-if. The chat
agent's sandbox and its proposals are not served. It needs the `mcp` package, which SheetTwin itself does not depend on:
`pip install mcp`.

```bash
python -m sheetir mcp --data data                      # stdio: the client starts the server
python -m sheetir mcp --data data --http --port 8770   # streamable HTTP at http://127.0.0.1:8770/mcp
```

For a client that takes a JSON configuration:

```json
{"mcpServers": {"sheettwin": {"command": "python", "args": ["-m", "sheetir", "mcp", "--data", "C:/path/to/data"]}}}
```

| Tool | Returns |
|---|---|
| `list_workbooks` | The parsed workbooks with their ids |
| `workbook_overview(workbook)` | Sheets, tables, counts, parse and twin status, issues by severity and kind |
| `list_issues(workbook, severity?, kind?, limit?)` | The audit's issues, each with its cell, formula and name |
| `trace_cell(cell, workbook, depth?)` | A cell's formula and, level by level, the cells it is calculated from |
| `search_tables(query, workbook)`, `describe_table(table, workbook)` | The catalog of clean tables |
| `run_sql(sql, workbook)` | One guarded, read-only `SELECT` over the clean tables |
| `model_cells(workbook, query?)` | Labelled inputs and key outputs of the twin |
| `what_if(changes, workbook, outputs?)`, `sensitivity(target, workbook, …)`, `goal_seek(target, goal, changing, workbook)` | Computed by the Python twin, each result with how far it can be trusted |

`workbook` is an id or a file name (with or without its extension); it may be left out when the directory holds one
workbook. Everything is read-only: databases are opened read-only, what-if runs in memory and is not recorded in a
project's history, and there is no tool that proposes or applies a change. With users separated, point `--data` at one
user's folder (`data/users/<e-mail>`). The HTTP transport has no sign-in of its own: keep it on `127.0.0.1` or behind
a gateway.

## HTTP API

Every path is relative to the server (`http://127.0.0.1:8765`). `{id}` is a workbook result id (12 hex digits),
`{pid}` a project id (`default` or 12 hex digits).

### Workbooks

| Method | Path | Returns |
|---|---|---|
| `GET` | `/api/workbooks` | Every result with its source record (name, aliases, SHA-256, size, file modified, first/last upload, upload count), how it was parsed, and its version among results of the same file name; most recently uploaded first |
| `POST` | `/api/workbooks` | Upload (`multipart/form-data`: `file`, optional `last_modified` in ms) and parse. Returns `duplicate: true` when the same bytes were uploaded before (the result is reused, re-parsed only if its IR schema is outdated), and `learned: {"tables_from": id}` when table corrections were carried over from an earlier version |
| `GET` | `/api/workbooks/{id}/user-tables` | The user's table corrections, per sheet; `inherited_from` names the version they were carried over from |
| `PUT` | `/api/workbooks/{id}/user-tables/{sheet}` | `{"tables": [{"range", "header_rows", "total", "name"?}]}`: use these tables on the sheet, re-parse and verify. Refused with `bad_range`, `too_small` or `overlap` |
| `DELETE` | `/api/workbooks/{id}/user-tables/{sheet}` | Back to automatic detection on the sheet, re-parse |
| `GET` | `/api/workbooks/{id}/diff?against=` | Cells added, removed or changed from another result (e.g. the previous version) to this one |
| `POST` | `/api/workbooks/sample` | Generate and parse the sample workbook |
| `GET` | `/api/workbooks/{id}/summary` | Metadata, counts, per-sheet stats, checks, issue counts, whether the IR schema is outdated |
| `GET` | `/api/workbooks/{id}/sheet?name=` | Cells, issues, tables (with fields) and parameters of one sheet |
| `GET` | `/api/workbooks/{id}/layout` | Compact per-sheet maps (cell role, table, issue severity) for the minimaps |
| `GET` | `/api/workbooks/{id}/db` | The SheetIR database file |
| `POST` | `/api/workbooks/{id}/rebuild` | Parse the stored copy again with the current SheetIR |
| `DELETE` | `/api/workbooks/{id}` | Remove the stored copy and its database |
| `GET` | `/api/workbooks/{id}/cell?id=&depth=` | One cell with its group, issues, precedents and dependents |
| `GET` | `/api/workbooks/{id}/issues` | All issues |
| `GET` | `/api/workbooks/{id}/model` | Tables, fields, parameters, outputs, groups, relations |
| `POST` | `/api/workbooks/{id}/sql` | `{"query": "..."}` → columns and rows (max 500) |
| `POST` | `/api/workbooks/{id}/chat` | `{"message": "...", "lang": "zh" \| "en"}` → `{"reply": markdown, "cells": [...], "source": "llm" \| "agent" \| "rules"}`. From the model also `model`, `route` (`structure`, `data` or `issues`), `sql`, `grounded` and `ungrounded` (numbers that could not be checked); after a model failure, `fallback` with the reason. `lang` is the UI language, used when the question's own language cannot be told |
| `GET` | `/api/llm` | `{"enabled": bool, "model": name}`: whether the chat uses a language model |
| `GET` | `/api/workbooks/{id}/graph?cell=&up=&down=` | Block-level dependency graph; with `cell`, that cell's neighbourhood |
| `GET` | `/api/workbooks/{id}/charts` | Role/issue/sheet statistics and the rows of every table (constants, or cached values for formulas) |
| `POST` | `/api/workbooks/{id}/twin` | `{"scenarios"?, "seed"?, "v2"?}`: translate to Python and run V1 / V2; returns the result below and writes `twin.py` for the exports |
| `GET` | `/api/workbooks/{id}/twin` | The last twin check: coverage, V1, V2, per-group results (`group_results`) and mismatches, or `{"status": "not_run"}` |
| `GET` | `/api/workbooks/{id}/exports?lang=` | Converted files: name, label, format, size |
| `GET` | `/api/workbooks/{id}/exports/{name}?lang=&inline=` | Download one file (`ir.db`, `model.json`, `cells.csv`, `issues.csv`, `formula_groups.csv`, `audit_report.html`, `audit_report.md`, `twin.py` after a twin check, or the original workbook). Reports are written in `lang` (`zh` by default, or `en`); `inline=true` opens a report in the browser instead of downloading it |
| `GET` | `/api/workbooks/{id}/cell-names?ids=` | What some cells are, in words (parameter label, table row and field), for showing cell ids with names; at most 200 |
| `POST` | `/api/workbooks/{id}/sql/check` | Compile a query without running it (`EXPLAIN`), for the editor's as-you-type error marks |
| `GET` | `/api/workbooks/{id}/graph/outputs`, `/graph/upstream` | Output cells, and the grouped trace upstream of one, for the graph's *Trace from output* mode |
| `GET` | `/api/workbooks/{id}/catalog` | The catalog the query agent works from: build statistics and every card (columns, units, sample rows, relations, sources). Built on first request when missing |
| `POST` | `/api/workbooks/{id}/catalog/rebuild` | Build the catalog again |
| `POST` | `/api/workbooks/{id}/chat/stream` | As `/chat`, as server-sent events: `step` for each agent step as it finishes, then `final` (or `error`) |
| `GET` | `/api/me` | The signed-in user when users are separated (`SHEETIR_USER_HEADER`), else `null` |

### Issues and fixes

| Method | Path | Returns |
|---|---|---|
| `GET` | `/api/workbooks/{id}/issue-page?offset=&limit=&severity=` | One page of issues with their plain-language explanation and sheet excerpt, and counts by severity for the whole workbook |
| `GET` | `/api/workbooks/{id}/resolve` | Every issue with a recommended fix (cells to change and their new contents) and an explanation in each UI language, and the ignored issues |
| `GET` | `/api/workbooks/{id}/fixes` | For each formula SheetIR cannot follow fully: what it does today and, where possible, a replacement |
| `POST` | `/api/workbooks/{id}/fixes/apply` | Write the suggested formulas of `cells` into a copy of the workbook and parse it as the next version |
| `POST` | `/api/workbooks/{id}/preview` | What some edits would change, computed by the twin before anything is written: each edited cell and every formula cell whose value changes, before and after |
| `POST` | `/api/workbooks/{id}/edits` | Write the user's contents into a copy of the workbook and parse it as the next version (recorded in the project's history as an `edit`) |
| `POST` | `/api/workbooks/{id}/ignored`, `/ignored/remove` | Mark an issue as intended (no longer reported, in this version and the ones after it), or report it again |

### Projects, conversations and context

| Method | Path | Returns |
|---|---|---|
| `GET` / `POST` | `/api/projects` | Every project with its workbook ids (`default` first, holding every workbook no other project holds); create one |
| `PATCH` / `DELETE` | `/api/projects/{pid}` | Rename; remove (its files stay stored, in `default` when no other project holds them) |
| `POST` / `DELETE` | `/api/projects/{pid}/workbooks[/{wid}]` | Add a stored workbook (all its versions) to a project, or move it there (`move_from`); take it out |
| `POST` | `/api/projects/{pid}/chat/stream` | A question over the whole project (server-sent events). With `thread`, it is read against that conversation's last turns and kept in it |
| `GET` / `POST` | `/api/projects/{pid}/chats` | The project's conversations, the one written to last first; start one |
| `GET` / `PATCH` / `DELETE` | `/api/projects/{pid}/chats/{tid}` | One conversation with its messages; rename; delete |
| `GET` | `/api/projects/{pid}/knowledge` | The project's instructions and documents (without their text) |
| `PUT` | `/api/projects/{pid}/instructions` | Save the instructions |
| `POST` | `/api/projects/{pid}/memory` | `{term, meaning}`: remember a term the chat offered, by adding it to the instructions under *Terms learned from chat* |
| `POST` | `/api/projects/{pid}/docs` | Add a `.md`, `.txt`, `.docx` or `.pdf` document; its text is extracted now |
| `GET` / `DELETE` | `/api/projects/{pid}/docs/{doc_id}[/text]` | The text the model reads; remove the document |

The twin's what-if, history and correction endpoints are listed in [twin.md](twin.md#what-if-history-and-corrections).

## Storage format

### Which file produced which result

The web server keeps everything in its data folder (`--data`, default `./data`; with users separated, each user has
the same layout under `data/users/<user>/`):

```
data/
├── <id>/                    one parsed file: <id> = first 12 hex digits of its SHA-256
│   ├── <name>.xlsx          copy of the upload (the user's file is never touched)
│   ├── ir.db                the SheetIR database
│   ├── source.json          provenance (see below)
│   ├── data.duckdb, catalog.json   clean tables and catalog cards for the query agent
│   ├── twin.py              the Python twin, after a twin check
│   ├── overrides.json       the user's table corrections, if any
│   ├── ignored.json         issues marked as intended, if any
│   └── error.json           why parsing failed, if it did
└── projects/<pid>/
    ├── project.json         name and workbook ids (one workbook can be in several projects); the AI instructions
    ├── history.db           analyses, corrections and edits (append-only)
    ├── chats.db             conversations
    └── docs/<doc id>/       documents given to the model as context, with their extracted text
```

The same file content always maps to the same result, and uploading it again opens that result instead of adding
another. A correction or an edit made in SheetTwin is written into a copy of the workbook, which is stored as a new
result: the earlier version stays.

| File | Contents |
|---|---|
| `ir.db` | The SheetIR database; `meta` records the source SHA-256, SheetIR version, IR schema, header scorer and build time |
| `source.json` | Provenance: `name`, `aliases` (other names the same bytes were uploaded under), `sha256`, `size`, `file_modified` (the file's modified time on the uploader's machine, sent by the browser), `first_uploaded`, `last_uploaded`, `uploads` |

Results with the same file name (case-insensitive) are versions of one workbook, numbered by first upload. Downloaded
files carry the result id in their name (`quotation.0e2581ad6369.sheetir.db`), so a database on disk still says which
upload it came from; its `meta.sha256` gives the full hash of the source file. Results stored before `source.json`
existed get a record rebuilt from `ir.db` (with the build time as upload time and no file-modified time).

### Location

| Used from | Location |
|---|---|
| CLI | Path given with `-o`, default `<workbook>.sheetir.db` next to the workbook |
| Web UI | `data/<id>/ir.db` (see above) |

From the CLI, each build **replaces** the previous database at that path. In the web UI every distinct file content
is its own result, so versions are kept. `data/`, `out/` and `*.sheetir.db` are git-ignored.

### Schema

One SQLite file per workbook. Every table is keyed by a canonical cell id such as `Quote!J13` or `'My Sheet'!A1`.

| Table | One row per | Key columns |
|---|---|---|
| `meta` | Build attribute | `source`, `sha256`, `sheetir_version`, `sheets` (ordered JSON list), `built_at` |
| `cells` | Non-empty cell | `cell_id`, `sheet`, `row`, `col`, `vtype`, `role`, `value`, `cached`, `formula`, `r1c1`, `group_id`, `table_id`, `semantic`, `number_format` |
| `formula_groups` | Formula group | `group_id`, `axis`, `anchor`, `last`, `n_cells`, `r1c1`, `template` (tokens + relative refs, JSON) |
| `edges` | Reference in a formula | `src_kind` (`cell`/`range`), `src_id`, `dst_cell`, `via` (`direct`, `name:<NAME>`, `structured`) |
| `ranges` | Distinct multi-cell range | `range_id` (e.g. `Quote!J2:J21`), bounds |
| `range_cells` | Non-empty cell inside a range | `range_id`, `cell_id` |
| `literals` | Numeric literal in a formula | `cell_id`, `value`, `function` (enclosing call) |
| `tables` | Detected or declared table | `name`, `kind` (`data`/`parameter_list`), `source` (`detected`/`listobject`), header/data/total rows, `header_top` (first group-header row), `key_col`, `confidence` |
| `fields` | Table column | `name`, `header`, `unit`, `kind` (`data`/`derived`), `r1c1` (column pattern) |
| `params` | Parameter | `cell_id`, `label`, `name`, `unit`, `domain` (JSON) |
| `relations` | Lookup or aggregate criterion in a formula | `cell_id`, `group_id`, `function`, `kind` (`lookup`/`aggregate`), `match`, `value`, `value_cell`, `key_range`, `return_range`, `from_table`, `from_field`, `to_table`, `key_field`, `return_field` |
| `names` | Defined name | `name`, `scope`, `refers_to` |
| `issues` | Finding | `cell_id`, `group_id`, `kind`, `severity`, `detail` |
| `checks` | Self-check | `name`, `passed`, `severity`, `detail` |
| `ignored_issues` | Issue marked as intended | as `issues`, plus `note`, `ignored_at` |
| `merges`, `filters` | Merged range, AutoFilter range | `sheet`, `ref` (A1) |
| `styles`, `cell_styles`, `sheet_layout` | The workbook's own look, for the *Excel* view | style spec (JSON), cell → style, column widths and freeze panes |
| `twin_groups`, `twin_mismatches` | Twin check result per formula group; cell that disagreed | see [twin.md](twin.md) |

View **`deps(src_cell, dst_cell, via)`** combines cell edges and range edges into cell-level dependencies, with ranges expanded through `range_cells`. Tracing uses a recursive CTE over this view (`store.TRACE_SQL`).

View **`table_links`** groups `relations` that land in a detected table into table-level links: `from_table.from_field` → `to_table.key_field`, returning `return_field`, with the function, match mode and number of cells.

Note: `value`, `cached`, `template` and `domain` are stored as JSON text, so dates come back as strings. Use `json_extract` or casts when filtering numerically.

## Example queries

```sql
-- Hard-coded constants, ignoring structural arguments
SELECT value, COUNT(*) AS n_cells, MIN(cell_id) AS example
FROM literals
WHERE value NOT IN (0, 1, 100) AND (function IS NULL OR function NOT IN ('VLOOKUP','INDEX','MATCH','ROUND'))
GROUP BY value ORDER BY n_cells DESC;

-- Full calculation chain of one cell
WITH RECURSIVE trace(cell_id, depth) AS (
  SELECT 'Quote!J2', 0
  UNION SELECT d.src_cell, t.depth + 1 FROM deps d JOIN trace t ON d.dst_cell = t.cell_id
)
SELECT t.cell_id, MIN(depth) AS depth, c.semantic, c.formula
FROM trace t LEFT JOIN cells c USING(cell_id)
GROUP BY t.cell_id ORDER BY depth;

-- Which parameters feed the most formulas directly
SELECT p.name, COUNT(DISTINCT d.dst_cell) AS direct_dependents
FROM params p JOIN deps d ON d.src_cell = p.cell_id
GROUP BY p.name ORDER BY direct_dependents DESC;

-- How tables join: foreign-key-like links read from lookup formulas
SELECT from_table, from_field, to_table, key_field, return_field, function, match, n_cells
FROM table_links ORDER BY n_cells DESC;

-- Columns used as lookup keys, with how many formulas depend on them
SELECT key_range, COUNT(*) AS lookups, GROUP_CONCAT(DISTINCT function) AS functions
FROM relations WHERE kind = 'lookup' GROUP BY key_range ORDER BY lookups DESC;

-- The semantic model of a table
SELECT f.name, f.kind, f.unit, f.r1c1
FROM fields f JOIN tables t USING(table_id) WHERE t.name = 'quote' ORDER BY f.col;
```
