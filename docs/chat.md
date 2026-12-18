# Chat and the agent

[← README](../README.md)

The chat answers questions about a workbook in plain language. A language model is
optional. Without one, or when it fails, built-in rules answer (`sheetir/web/chat.py`): the summary, issues,
parameters, tables, outputs, checks, or a card for a cell. With one, an agent answers, working in an environment
SheetTwin builds from the workbook:

```mermaid
flowchart LR
    Q["Question"] --> C{"Only cell ids?"}
    C -- yes --> CARD["Cell card<br/>(rules)"]
    C -- no --> AG["Agent<br/>one tool call per step"]
    AG <--> T1["Tables<br/>search_catalog · describe_table · run_sql · make_chart"]
    AG <--> T2["Workbook<br/>workbook_map · find_cells · read_range · trace_cell · list_issues"]
    AG <--> T3["Twin<br/>sandbox_edit · what_if · sensitivity · goal_seek"]
    AG --> P["propose_correction<br/>(pending until a person approves)"]
    AG --> CHK["Checks: every number found in a tool result,<br/>reply in the question's language"]
    AG -. "could not finish a question<br/>about structure or issues" .-> IR["Grounded Q&A over the IR<br/>(one shot)"]
```

SheetIR, not the model, decides what an answer may rest on: data comes from read-only tools that SheetIR runs, and
every number in an answer is checked against what they returned. With no model configured, or with a local one, no
data leaves the machine.

The agent's tools over the workbook itself (the second and third rows above) are its **workbook environment**
([below](#the-workbook-environment)). `agent.environment: false` in `config/settings.yaml` turns it off: the agent
then has the tables and the what-if tools only, and questions about structure and issues go straight to the
grounded Q&A, as they did before the environment existed.

## Setting up a model

The chat answers with a language model through any endpoint that speaks the OpenAI Chat
Completions protocol with JSON-schema output. All calls go through `sheetir/llm.py`, so the model and runtime are
configuration: the `llm` block of `config/settings.yaml` (all settings are there; `SHEETIR_CONFIG` points at another
file), or these variables, which override it. Copy `.env.example` to `.env` (git-ignored) and set:

| Variable | Meaning | Default |
|---|---|---|
| `OPENAI_BASE_URL` | Endpoint, e.g. Ollama at `http://<host>:11434/v1`, vLLM or llama.cpp at `http://<host>:8000/v1`. Turns the model on | `http://127.0.0.1:8000/v1` (off) |
| `OPENAI_API_KEY` | Key for endpoints that need one. Also turns the model on | (none) |
| `SHEETIR_LLM_MODEL` | Model name as the endpoint knows it, e.g. `qwen3:30b-a3b` on Ollama | `qwen3.5-35b-a3b-int4` |
| `SHEETIR_ALLOW_REMOTE_LLM` | `1` allows an endpoint outside this machine and the local network, such as a cloud API | off |
| `SHEETIR_LOG_DIR` | Where `llm.jsonl` (every model call) is written | `.logs` |

Environment variables take precedence over `.env`. `GET /api/llm` shows whether the model is on, and if not, why.
`sheetir serve` prints the same at startup.

**Offline by default.** An endpoint that is neither this machine nor the local network is refused unless
`llm.allow_remote` (or `SHEETIR_ALLOW_REMOTE_LLM=1`) is set, since the workbook's contents would leave it.

**Thinking** is off for every call. How it is switched off depends on the server (`llm.thinking_param`):
`chat_template_kwargs` (vLLM, SGLang, llama.cpp with Qwen templates; the default for non-OpenAI endpoints), `think`
(Ollama), `none`. If the backend rejects structured output, the client puts the schema in the prompt instead, and every
JSON reply is validated and sent back with the error when it does not match.

**Checking a runtime (M0).** `uv run python bench/m0_runtime.py --md docs/m0-results.md` measures tokens per second,
checks that thinking is off and structured output works, runs `llm.max_concurrency` requests at once, and with
`--embedding` loads the local embedding model. Run it with the network unplugged.

**Ollama.** To serve another machine on the LAN, start Ollama with `OLLAMA_HOST=0.0.0.0`. Also raise its context
length (`OLLAMA_CONTEXT_LENGTH=32768`): its default is short, and a longer prompt is cut without an error, which shows
up only as poor answers. Each model call times out after 120 s, so the first question after the model is loaded may be
slow.

## Structure and issue questions (grounded Q&A)

These are answered by `sheetir/understand.py`.

**What the model sees.** A compact sketch of the parsed workbook (`sheetir/sketch.py`: sheets, tables with their
fields and a few sample rows, parameters, results, lookups, issues), the database schema, the question, and the rows
of the queries SheetIR runs for it. Never the file itself. With a cloud endpoint (allowed only with
`SHEETIR_ALLOW_REMOTE_LLM`) this content leaves the machine. Every call is also logged locally to `.logs/llm.jsonl`.

**How an answer is made.** SheetIR enforces each step; the prompt alone is not trusted to:

1. The model classifies the question: **structure** (what the workbook does, its tables, formulas, parameters),
   **data** (anything about table rows: which, how many, totals, the most or least) or **issues**.
2. **Data** questions must come with one SQL query; SheetIR runs it read-only (at most 60 rows) and asks the model
   once more if it wrote none, or if the query failed or found nothing. A data question is never answered from the
   sketch's sample rows; without a query the reply says it could not look it up. **Issues** questions get SheetIR's
   full issue list with counts by severity and kind. **Structure** questions are answered from the sketch.
3. The model writes the answer from that material, in the language of the question (decided by SheetIR, not the model).
4. SheetIR checks the answer:
   - **Language**: a reply in the wrong language is rewritten once.
   - **Numbers**: every number must appear in the material the answer was written from, to the precision shown
     (15% may stand for 0.15). Otherwise the answer is rewritten once; if numbers are still unchecked, a data answer
     is replaced by the query result as a table, and any other answer carries a note listing them.
   - **Cells**: cell ids are looked up in the database; only cells that exist become links in the reply.
   - If the workbook holds no results calculated by Excel and the query found none, the reply says so.

A message that is only cell ids gets the rule-based cell card, and any model failure falls back to the rules.

**Evaluation.** `bench/eval_qa.py` asks the configured model 14 questions about the sample workbook (table rows,
counts, totals, values, issues, structure; English and Chinese) and scores each reply against expected answers read
from the IR by SQL: every expected item named, no excluded item named, and the reply in the language of the question.

```bash
uv run python bench/eval_qa.py --repeat 2 -o qa.json
```

| `qwen3:30b-a3b` on Ollama, 14 questions × 2 runs | Passed | Median time per question |
|---|---|---|
| Model decides whether to query and which language to use | 23/28 | ≈7 s |
| SheetIR enforces the query, the language and the number check | 28/28 | ≈12 s |

The failures before were replies in English to Chinese questions (4) and a wrong item in a list (1). These figures
come from the synthetic sample only, not from real-world workbooks.

## The workbook environment

The catalog's tables are the workbook's data, cleaned. A workbook is more than that: a total row, a rate typed above
a table, a formula that differs from its column, a number twenty others are calculated from. The environment
(`sheetir/agent/workbook_tools.py`) is how the agent sees and handles those. Every tool reads the parsed workbook
(`ir.db`) read-only.

| Tool | Arguments | What it returns |
|---|---|---|
| `workbook_map` | `workbook?` | The sheets with their used range, cell and formula counts, what each sheet says outside its tables (titles, notes, labelled figures), the tables found on them (range, header and total row, column headings, first rows), how the sheets use each other (lookups by the range they look in, formulas that read another sheet), the issues counted, and the labelled inputs. Cut to fit 6,400 characters |
| `find_cells` | `query`, `sheet?`, `workbook?` | Cells whose text or name holds the words. A label comes with the cells to its right and below it; a cell inside a table is found by its row's label and its column's heading ("income tax expense 2023") |
| `read_range` | `range`, `workbook?` | Every cell of a range, row by row, as `A1=value` with `{=formula}` after a formula cell (at most 260 cells) |
| `trace_cell` | `cell`, `direction?`, `depth?`, `workbook?` | The cells a cell is calculated from (`precedents`), or the cells calculated from it (`dependents`), level by level, each with its value and formula |
| `list_issues` | `severity?`, `kind?`, `sheet?`, `cell?`, `workbook?` | What the audit found. The eight likeliest mistakes are explained, each with the cell's contents, its fix in words and, where there is one, the fix as edits (`fix_edits`: cell → new contents, from `sheetir/fixes.py`); the rest are counted by kind |
| `sandbox_edit` | `edits`, `reset?`, `workbook?` | Types values or formulas into a scratch copy and recomputes it: the edited cells (contents and value, before and after) and every other cell whose value changes |

**The sandbox** is the workbook's Python twin with the edits on top (`Engine.preview`), recomputed in memory. Edits
add up over the calls of one answer until `reset`. A formula the twin cannot compute is refused and leaves the
sandbox as it was. Cells that read an edited cell but that the twin cannot recompute keep Excel's saved values, and
the result says so. Nothing in the sandbox reaches the file, its database or the project's history: a change worth
keeping goes through `propose_correction`, which a person approves ([twin](twin.md#what-if-history-and-corrections)).

**How the tools are meant to be used** is in the agent's prompt, and where it matters it is enforced:

- *How is X calculated?* Find the cell (`find_cells`), then `trace_cell`, and explain from that cell's own formula,
  not from what its neighbours do: one cell can differ from its column.
- *What is wrong?* `list_issues`. The issues are the audit's, found by rules; the model words them.
- *Try the fix* stops at `sandbox_edit`. *Fix it* tries the change in the sandbox, then records it with
  `propose_correction`. A fix edits what the cell holds: when the issue comes with `fix_edits`, the agent passes
  exactly those.
- A value a tool returns is a result like a query's. It is kept under an id (`v1`, `x1`), cited by the answer, and
  checked: every number in the answer must appear in what the tools returned, in the question, or in the project's
  documents. Plain arithmetic on such numbers (the sum, difference, product or quotient of two of them, the sum of
  several written in a row, one as a percentage of another) is done again by SheetIR and accepted only when it
  adds up. Result ids the model writes into the answer are taken out, since the reader does not see them.

In the chat UI each step shows its tool and what it returned, the answer lists the cells it read as sources, and
the last sandbox run is shown under the answer: the cells typed into, before and after, and the first cells that
follow.

## Questions about the data (query agent)

Questions about the values in a workbook (*Tổng doanh thu quý 1 của CN Hà Nội?*, *which branches beat their
target?*, *chart revenue by month*) go to a query agent over a **catalog** of clean tables, built after every parse
(design: [`excel-agent-system-design.md`](excel-agent-system-design.md), plan and status:
[`implementation-plan.md`](implementation-plan.md)). What-if questions go to the same agent with the twin's tools
(see [twin.md](twin.md#what-if-history-and-corrections)).

**The catalog** (`sheetir/catalog`, built into the workbook's folder: `data.duckdb`, `catalog.json`):

1. **Table specs** from SheetIR's detection (Excel Tables, AutoFilters, named ranges, then the layout heuristics),
   refined: a second header row read as data and a total row above trailing notes are recognized. Tables the rules are
   unsure of, and blocks of cells no table covers, go to the language model (when configured) with the region encoded
   as text; its answer is validated and retried, and kept only if valid (else the table is marked low confidence).
2. **Clean tables** (`sheetir/clean`) in DuckDB: header levels flattened into SQL identifiers (unaccented: *Doanh thu
   (triệu đồng)* → `doanh_thu`), merged cells opened, subtotal, total, note and section rows removed (section labels
   become a `section` column), values typed from number formats and contents (Vietnamese and English number styles,
   percentages, day-first dates), units read from headers and formats (`trieu_vnd`, `nghin_vnd`, `percent`, …), and
   column sums checked against the total row. Formulas Excel stored no result for (files written by other programs)
   are computed by `sheetir/recalc.py`.
3. **Families**: same-shaped tables split over sheets (DT_T1 … DT_T12) become one view with `period` and
   `_source_sheet` columns; renamed columns are matched by position, and money columns in another unit (nghìn vs
   triệu) are converted to the unit most members use.
4. **Relations**: join keys from value containment, key-likeness and name similarity (abbreviations and synonyms:
   `ma_cn` ~ `ma_chi_nhanh` ~ `branch_id`), plus the workbook's own lookups.
5. **Cards** per table or family (title, description, columns with types and units, sample rows, time coverage,
   relations, sources), written by rules and rewritten by the model when one is configured, and a **search index**
   (BM25 on unaccented words, plus local embeddings when `embedding.model_path` holds a model).

**The agent** (`sheetir/agent`) takes one JSON action per step, at most 10 (`agent.max_steps`): `search_catalog`,
`describe_table`, `run_sql`, `make_chart`, the environment's and the twin's tools, and `final_answer`. SQL is checked
by sqlglot (one SELECT, catalog tables only, no file functions) and run on
a read-only DuckDB connection without external access, with a timeout. Tool results carry hints: the real values of a
column when a filter finds nothing, the right column names after an unknown one, units that differ, a join that
multiplies rows, OR mixed with AND without parentheses. Before an answer is returned, every number in it must appear in
a query result; otherwise it goes back to the model once, and then carries a note. The answer lists its
**sources** (sheets and ranges, only the months a query selected for a family) and, when asked, a **chart** (for a
dataset, also one of a grouped result the model did not chart; see [datasets](datasets.md)). In the
chat UI the steps appear as they happen (`POST /api/workbooks/{id}/chat/stream`, server-sent events).

`GET /api/workbooks/{id}/catalog` returns the catalog; `POST …/catalog/rebuild` builds it again.

### Evaluation

`eval/` generates synthetic messy workbooks with gold tables and answers, and scores systems on them (design §11):

```bash
uv run python -m eval.generator.make --out eval/datasets/synthetic_v1 --workbooks 30 --questions 6
uv run python -m eval.run_eval --dataset eval/datasets/synthetic_v1 --system b2 --out results/b2.json
uv run python -m eval.metrics compare results/b0.json results/b1.json results/b2.json
```

The generator writes a Vietnamese retail chain's branches, products, staff, targets and monthly revenue, with any of
10 perturbations (title rows, two-level merged headers, two tables on a sheet, regional subtotals and totals, notes,
one sheet per month, renamed columns, some months in thousands, hidden parts, number formats). Questions fall in 7
categories, the traps among them asked only where the workbook sets them. Systems: **B0** the workbook dumped into the
prompt, **B1** the same agent over raw sheets (no detection, cleaning, families, relations or cards), **B2** the full
pipeline. Results with `gpt-5.4-mini` are in [`eval-results.md`](eval-results.md).

## Projects, conversations and context

**Projects** group workbooks. The chat of a project answers data questions from the tables of all its workbooks (the
latest version of each), so it can compare and join them; structure and issue questions, and bare cell ids, are
answered about the workbook on screen.

**Conversations** are kept on the server, per project (`data/projects/<id>/chats.db`), so they follow the data folder
and, with users separated, the user. A follow-up question is first written out as a whole question from the
conversation's last turns (the reply says how it was read). A conversation is named from its first question, then by
the model after its first answer, and never again once the user renames it.

**Context** (the *Context* button above the chat list): instructions the user writes ("amounts are in millions of
VND", "GM means gross margin") and documents they add (`.md`, `.txt`, `.docx`, `.pdf`, up to 20 MB each) are given to
the model with every question in the project. Short documents go in whole; when they are too long together, the
passages most relevant to the question (BM25 over ~1,200-character chunks) are given instead, within a fixed budget.
Figures still come from the workbooks' data. See `sheetir/web/knowledge.py`.

Documents: PDF text is read with PDFium (`pypdfium2`; pypdf split kerned words such as "T able 5"), long documents are
cut page by page, and the passages given to the model carry their page, so answers cite it (Spec.pdf p.12) and the chat
links each page (`GET /api/projects/{pid}/docs/{doc}/file#page=N`). A question in another language than the documents
(Chinese about an English PDF) is first given its key terms in the documents' language by the model, for the search.

**Terms learned from chat**: the project chat notices terms the user defines in a question (*GM means gross margin*,
*GM là gross margin*, *GM 是指毛利率*; `sheetir/web/memory.py`) and offers to remember them (`memory` in the reply, a
*Remember* button in the UI). Only the user's confirmation (`POST /api/projects/{pid}/memory` with `{term, meaning}`)
keeps one: it is added to the project's instructions under *Terms learned from chat*, which every later question in
the project is given. Detection is by rules, so it adds no model call, and it is strict: a plain *is* / *là* / *是*
only counts after an acronym, questions never count, and a meaning must contain a word (*VAT là 5%* is a value). A
term the instructions already name is not offered.

## Known limitations

- The workbook environment has no benchmark yet. It is covered by unit tests (`tests/test_workbook_tools.py`) and
  by scripted questions on real workbooks. What the model does with the tools varies from run to run: it can stop
  before trying a fix it was asked to try, or take more steps than it needs.
- `find_cells` matches words (unaccented for Latin scripts, as written for Chinese). It does not understand
  synonyms: a question that names a row differently from the workbook finds nothing, and the agent then has to read
  the range.
- The sandbox is as good as the twin: a formula the twin cannot translate keeps Excel's saved value there, and the
  result is marked as not recomputed.
- The data pipeline and agent are evaluated on generated workbooks only (one company shape, Vietnamese). The
  language-model fallback for table detection has not been measured (the generated tables are all found by the rules).
- The grounded Q&A has been evaluated only on the sample workbook, with one model (`qwen3:30b-a3b`). Answers to data
  questions can be terse, and an answer takes several model calls (about 2–30 s depending on the server; see [`deploy/intel-cloud`](../deploy/intel-cloud/README.md) for measured times). The model
  sees only a few sample rows per table in the sketch and at most 60 rows per query.
- Questions about formula results cannot be answered from a file that was not last saved by Excel, since it holds no
  calculated values, unless `sheetir/recalc.py` can compute them; it covers common functions only.
- Wide tables stay wide (one column per month); turning them long is left until evaluation shows the need.
