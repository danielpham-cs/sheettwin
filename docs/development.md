# Development

[← README](../README.md)

## Project layout

```
SheetTwin/
├── pyproject.toml
├── Dockerfile, docker-compose.yml   one image: UI built by Node, served by `sheetir serve`
├── .env.example       language model settings for the chat; copy to .env (git-ignored)
├── bench/
│   ├── eval_statsheets.py     table detection scored against the StatSheets benchmark
│   ├── train_table_model.py   train the header classifiers, with cross-validation
│   ├── verify_parse.py        independent parse check on a set of workbooks, with a tamper control
│   ├── eval_qa.py             grounded Q&A scored on the sample with the configured model
│   ├── eval_twin.py           Python twin on a folder of workbooks: coverage, V1, V2
│   ├── m0_runtime.py          is the configured model server usable (speed, structured output, concurrency)?
│   └── stress_upload.py       upload and page timings on large synthetic files (Linux)
├── deploy/intel-cloud/        the hackathon VM: Docker Compose with vLLM, behind the sign-in gateway
├── docs/              this documentation, the agent design and plan, evaluation and stress-test results, images/
├── sheetir/
│   ├── refs.py        A1 parsing, R1C1 relativization, cell ids
│   ├── loader.py      L0: read formulas, cached values, tables, names, validation
│   ├── formatting.py  the workbook's own look (fonts, fills, borders, widths, freeze) for the Sheets view's Excel mode
│   ├── convert.py     .csv / .xls / .ods -> .xlsx before parsing
│   ├── formula.py     L1: tokenize, resolve references, R1C1 templates, literals, calls
│   ├── groups.py      L2: group identical R1C1 formulas
│   ├── structure.py   L2/L3: tables, fields, roles, anomalies, labels
│   ├── tablemodel.py  header features, hand-weighted and learned scorers (trees evaluated in plain Python)
│   ├── models/        trained header classifiers (JSON), used with --tables model
│   ├── relations.py   L2: relations from lookups and conditional aggregates
│   ├── build.py       pipeline, name resolver, issues, self-checks
│   ├── verify.py      independent re-read of the workbook, compared with the IR (imports nothing else from SheetIR)
│   ├── store.py       SQLite schema, writer, trace query
│   ├── report.py      audit report as HTML or Markdown (deterministic)
│   ├── explain.py     issues in plain language (English, Traditional Chinese), from fixed rules
│   ├── issue_view.py  the excerpt of the sheet shown around each issue
│   ├── fixes.py       a recommended fix for each issue, applied to a copy of the workbook
│   ├── transpile.py   formula groups -> Python functions; the twin's constants, baselines and order; model.py
│   ├── xl.py          the twin's runtime: Excel value rules, operators, worksheet functions, the Model
│   ├── twin.py        V1 (against Excel's saved values) and V2 (against pycel), results kept in the database
│   ├── whatif.py      scenarios, sensitivity and goal seek on the twin, with a trust status per cell
│   ├── history.py     a project's append-only history of analyses and corrections (history.db)
│   ├── llm.py         language model gateway: OpenAI-compatible endpoint, JSON-schema answers, .env settings
│   ├── sketch.py      compact text sketch of a parsed workbook for the model
│   ├── understand.py  grounded Q&A (routing, enforced query, number and language checks); table suggestions
│   ├── sample.py      synthetic quotation workbook with planted errors
│   ├── config.py      settings: config/settings.yaml, environment overrides, offline guard
│   ├── recalc.py      values for formulas Excel stored no result for
│   ├── detect/        TableSpec from the IR; language-model fallback for unsure tables (region encoding, validation)
│   ├── clean/         headers, identifiers, types, units, total/subtotal/note rows -> one clean table
│   ├── catalog/       DuckDB store, families, relations, cards, search index, CatalogHandle
│   ├── agent/         the agent: protocol, SQL guard, tools and hints, workbook environment (cells, traces, issues,
│   │                  sandbox), what-if tools, prompts, loop, provenance
│   ├── cli.py         sample | build | trace | sql | twin | serve
│   └── web/
│       ├── app.py             FastAPI backend
│       ├── chat.py            rule-based chat answers (no model, or model failed; cell cards)
│       ├── provenance.py      which upload produced which result: versions, aliases, diffs
│       ├── projects.py        projects: named groups of workbooks (project.json)
│       ├── knowledge.py       a project's instructions and documents, given to the model as context
│       ├── memory.py          terms the user defines in chat, offered to be remembered in the instructions
│       ├── chats.py           a project's conversations (chats.db): threads, kept turns, the turns a follow-up is read against
│       ├── users.py           per-user data folders behind a sign-in gateway (SHEETIR_USER_HEADER)
│       ├── basepath.py        serve the UI under any proxy prefix without rebuilding it
│       ├── history_api.py     what-if, history and corrections endpoints
│       ├── graph.py           dependency graphs for drawing (overview, cell trace)
│       ├── charts.py          statistics and table rows for the charts view
│       └── static/
│           ├── index.html     structure browser (/legacy)
│           └── app/           app build output (git-ignored)
├── frontend/          landing page + app source (Next.js); `npm run build` copies it into static/app
├── config/settings.yaml   all settings (design §10)
├── eval/              generator (base_data, perturb, questions, make), metrics, run_eval, baselines (B0, B1), datasets
└── tests/
    ├── test_refs.py   reference parsing and R1C1 round trips
    ├── test_build.py  end-to-end build on the sample, Excel Tables, cycles
    ├── test_formatting.py  formatting kept for the Excel look: fonts, theme colors with tint, borders, empty cells, layout
    ├── test_tables.py  table layouts: year/styled headers, multi-row headers, stub columns, sections, titles
    ├── test_relations.py  lookups, INDEX/MATCH, XLOOKUP, SUMIFS, match modes, table links
    ├── test_tablemodel.py  tree-model evaluator, scorer selection
    ├── test_verify.py  independent parse check and its tamper control
    ├── test_robustness.py  unreadable files and failed uploads
    ├── test_understand.py  grounded Q&A with a scripted model: routing, enforced query, number and language checks
    ├── test_report.py  audit report: content, formats, languages, HTML escaping, downloads
    ├── test_chats.py  conversations kept on the server, brought over from the browser, follow-ups read against them
    ├── test_web.py  web API (summary, sheet, layout, download, re-parse, delete), chat with and without a model, dependency graphs, chart data, catalog, agent route, streaming
    ├── test_config.py, test_llm.py  settings and the offline guard; the model client (structured output, retries, thinking, log, concurrency)
    ├── test_clean.py  identifiers, units, typing, header levels, subtotals, sections, totals check, merges, AutoFilter and named-range tables
    ├── test_catalog.py  periods, families in one unit, join keys, search, versioning, computed formula values
    ├── test_agent.py  SQL guard, tools and hints, charts, the loop's checks, provenance
    ├── test_recalc.py, test_eval.py  formula evaluator against Excel's stored results; generator and scoring
    ├── test_twin.py  Python twin: Excel value rules, translation, V1 pass / mismatch / no baseline, V2 with pycel and a planted bug, module, CLI, API
    ├── test_whatif.py  scenarios, trust statuses, sensitivity, goal seek, compare; append-only history and reviews; API (continue, replay, export, reapply, corrections, revert); agent tools (what-if, proposing a correction the user approves)
    ├── test_convert.py  .csv, .xls and .ods converted, parsed and checked like any other workbook
    ├── test_issue_clarity.py, test_issue_view.py, test_fixes.py  issues people can act on: no false alarms on plain data, one issue per cause, the excerpt shown in place, fixes previewed and applied
    ├── test_range_omissions.py  totals whose range stops short of the values next to it
    ├── test_projects.py, test_knowledge.py, test_users.py, test_basepath.py  projects, project context for the model, per-user data, serving under a proxy prefix
    ├── test_memory.py       terms learned from chat (detection rules, saving to the instructions)
    └── conftest.py  turns the language model off in every test
```

## Testing

```bash
uv run pytest
```

441 tests (December 2026). Besides the data pipeline and agent (see the layout above), they cover reference parsing, R1C1 round trips, grouping, table and parameter detection (including year and formatted headers, multi-row headers, stub columns, spacer columns and sections inside tables), semantic addresses, detection of every planted problem, tracing across sheets and defined names, Excel Tables with structured references, cycle detection, relations from lookups and conditional aggregates, the tree-model evaluator, the web API (summary, sheet, layout, download, re-parse, delete, read-only SQL), provenance (duplicate uploads, aliases, versions, diffs, download names), the independent parse check and its tamper control, conversion of .csv (dialects, encodings), .xls and .ods (formulas, results, styles, names), unreadable files (password, not a workbook, damaged package, broken formatting) and failed uploads, user table corrections (applied on re-parse, validated, reset, carried over to a new version), terms learned from chat, chat answers, dependency graphs and chart data, the grounded Q&A with a scripted model (routing, the enforced query, the issue list, the number check, the reply language), chat with and without a model and its fallback, the audit report (content, both formats and languages, HTML escaping, downloads), and the Python twin (Excel value rules, translation, V1 and V2 including a planted translation bug, the exported module, CLI and API). The tests never call a real language model: `tests/conftest.py` turns it off even when `.env` configures one, and `bench/eval_qa.py` is the check against a real model. The chat UI itself is not covered by automated tests yet.

## Working on the chat UI

Run the backend and the Next.js dev server side by side. The dev server reloads on every change and
proxies `/api` to the backend:

```bash
uv run sheetir serve         # terminal 1: backend on :8765
cd frontend && npm run dev   # terminal 2: open http://localhost:3000
```

Set `SHEETIR_API` if the backend is not on `http://127.0.0.1:8765`. When you are done, run
`npm run build` so `sheetir serve` picks up the changes.

## Screenshots

Two sets of screenshots are committed, each with a script that re-shoots it. Both need the app built and a backend on
an empty data folder, and use an installed Edge or Chrome.

**README** (`docs/images/*.png`, English, light theme): the script loads the sample, runs the twin check and records a
short history (analyses, an approved correction, a pending one) through the API, then shoots the Issues page, the
dependency graph, the sheet structure, the chat, what-if, sensitivity and the history tree. With a language model
configured the chat shot asks it a question; without one it uses the built-in rules.

```bash
uv run sheetir serve --data <empty folder>
cd frontend && npm run readme-screenshots
```

**Landing page** (`frontend/public/screenshots/{zh,en}/`):

```bash
uv run sheetir serve --data <empty folder>
cd frontend && npm run screenshots
npm run build                        # include the new screenshots
```

## Text and languages

The app is bilingual (Traditional Chinese and English). UI strings live in `frontend/src/lib/i18n.tsx`, the landing
page's copy in `frontend/src/lib/landing-i18n.ts`, the built-in chat replies in `MSG` in `sheetir/web/chat.py`, and
the issue explanations in `sheetir/explain.py`.

## Status against the proposal

| SheetTwin artifact | Status |
|---|---|
| A1 Verified Python model | **Partial.** Formula groups translated to Python and verified (V1 against Excel's saved values, V2 against pycel on random scenarios); used by the what-if engine, its chat tools and the Twin view. Not vectorized with NumPy (one function per group, run cell by cell) |
| A2 Plain-language specification | Not started |
| A3 Interactive twin web app | **Done.** Structure, issues with fixes, the Twin view (V1 / V2, what-if, sensitivity, goal seek), the project's history (compare, recompute, export, continue, reapply) and corrections to approve or reject, with a revert to any older version |
| A4 Grounded Q&A analyst | **Partial.** Data questions answered by a query agent over a catalog of clean tables, with guarded SQL, checked numbers, sources and charts; structure and issue questions from the IR; what-if questions through the twin's tools. Evaluated on synthetic workbooks only |
| A5 Audit report | **Partial.** Rule-based findings in a downloadable report (HTML printable to PDF, Markdown; Chinese and English). No Excel or Word format, and no written summary of the business impact |

Next steps: names for groups, fields and parameters proposed by the language model (only names change, never
structure; `understand.suggest_tables` is written but not offered in the UI yet); sharing a project's history between
separated users; content-addressed storage across workbooks and encryption at rest; evaluation on real files.
