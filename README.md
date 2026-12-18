# SheetTwin

**SheetTwin is an AI agent for Excel workbooks that runs on your own machine. It finds the mistakes hiding in a
business spreadsheet, explains how every number is calculated, tries a fix before anyone changes anything, and
answers questions with numbers that are checked, without ever changing the original file.**

![One question about a published income statement, "Is the 2009 net sales total right?", answered two ways. A chatbot on its own sees numbers only, adds in its head and cannot test a fix. The agent in SheetTwin finds cell BO9, traces its formula =SUM(BK9:BN9)-1, tries the fix in a sandbox (83,730 becomes 83,731) and answers with every number matched to a cell; a change to the file is only proposed, for a person to approve](docs/images/agent-environment.png)

A language model alone cannot be trusted with a workbook. Pasted in as text, the workbook shows its values but not
its formulas, the model cannot recalculate it, and it will state a number it never read. So SheetTwin does not hand
the model the file. It gives a local model a **working environment** built from the workbook:

- the workbook as Excel has it: every cell, its formula, and the cells it is calculated from;
- its tables, cleaned, to query in SQL;
- an audit of its mistakes, found by rules, with the edit that fixes each one where there is one;
- a Python twin of its formulas, verified against Excel, to recalculate with;
- a sandbox to type a change into and see every cell that follows, with nothing saved.

The model decides what to look at and what to try. SheetTwin runs each step, checks every number in the answer
against what the tools returned, and records a change to the data only as a proposal that a person approves
([the agent and its environment](#the-agent-and-its-environment)).

Everything runs on your own machine, and with a local model no data leaves it. Our reference setup serves a 35B
open-weight model on two Intel Arc Pro B70 cards, next to the app ([details](#running-on-intel-arc-pro-b70)). The
audit, the twin and the what-if work without any language model.

## Why

Spreadsheets drive quotes, budgets and decisions, yet nobody checks them the way code is checked:

- **Formulas break silently.** One cell in a filled-down column differs from the rest, and the total is wrong.
- **Numbers overwrite formulas.** A computed value typed in as a constant stops following its inputs.
- **Constants hide in formulas.** A markup of `1.15` is hard-coded in 19 formulas instead of one input cell.
- **Nobody knows how it works.** After a handover, how the final number is calculated is anyone's guess.

## The agent and its environment

One agent works in a loop: at each step the model picks one tool, SheetTwin runs it and returns the result, and the
model goes on from there until it can answer (`sheetir/agent/`).

![A question, "Is the 2009 net sales total right?", goes to one agent that works one step at a time: it picks a tool, SheetTwin runs it, it reads the result, until it can answer. Around it are its 15 tools in five groups: Look, Query, Audit (rules only, no AI), Try (nothing is saved) and Propose (a person approves it). Every number is traced to a tool result before the answer goes out with its sources. The model is Qwen3.6-35B-A3B, running locally on two Intel Arc Pro B70 cards](docs/images/agent-loop.png)

| The agent can | Tools | What SheetTwin does |
|---|---|---|
| **See where things are** | `workbook_map` | Lists the sheets with their used range, what each says outside its tables, the tables on them with their headings and first rows, how the sheets use each other (lookups, formulas reading another sheet) and the issues counted |
| **Find a cell from words** | `find_cells` | Searches labels and cell names; a cell inside a table is found by its row's label and its column's heading |
| **Read cells** | `read_range` | Returns each cell of a range with its value and, for a formula cell, its formula |
| **Follow a calculation** | `trace_cell` | Walks the cells a cell is calculated from, or the cells calculated from it, level by level |
| **Query the data** | `search_catalog`, `describe_table`, `run_sql`, `make_chart` | Runs guarded, read-only SQL on the workbook's clean tables |
| **Review the audit** | `list_issues` | Returns what the rules found, the likeliest mistakes explained, each with the cell's contents and the edit that fixes it |
| **Try a change** | `sandbox_edit` | Types values or formulas into a scratch copy and recomputes it with the verified twin: every cell that changes, before and after. Nothing is saved |
| **Ask what-if** | `model_cells`, `what_if`, `sensitivity`, `goal_seek` | Recomputes the twin with inputs changed, ranks the inputs that move a result, finds the input that reaches a target |
| **Change the data** | `propose_correction` | Records a pending proposal with the old and new contents. Only a person can approve it |

**What a run looks like.** One of our test questions, on a published income statement, with the model named above:

```text
Question      Is the 2009 net total sales total calculated correctly? If not, try the fix and tell me what changes.

find_cells    finds the cell from the row's label and the column's heading: 'Consolidated IS'!BO9 = 83,730
trace_cell    its own formula is =SUM(BK9:BN9)-1, which reads the four quarters
sandbox_edit  types =SUM(BK9:BN9) into a scratch copy: BO9 goes from 83,730 to 83,731, no other cell changes
final_answer  the total subtracts 1 from the sum of its quarters; as a plain sum it is 83,731
```

The file is as it was. Asked to fix it instead, the agent records a proposal, which becomes a new version of the
file only when a person approves it.

**What keeps the answers honest:**

- **Numbers are checked.** Every number in an answer must appear in a tool result (a query, cells that were read,
  an issue, a what-if or sandbox run), in the question, or in the project's documents. Plain arithmetic on such
  numbers is done again by SheetTwin and accepted only if it adds up. An answer that fails goes back to the model
  once; if it fails again, it is shown with the unmatched numbers listed.
- **Mistakes come from rules.** The audit involves no language model, so the same file always gives the same
  findings. The model words them, and it is given the fix as exact cell contents so it does not retype formulas.
- **The model cannot change the data.** The sandbox lives in memory. A proposal waits in the history, and there is
  no tool to approve one.
- **SQL is guarded.** One `SELECT`, the catalog's tables only, on a read-only connection with a timeout.
- **It says when it could not finish.** After 10 steps without an answer it says so and shows the last result
  instead of guessing.

The environment is on by default; `agent.environment: false` in `config/settings.yaml` gives the agent the tables
and the what-if tools only. More: [chat and the agent](docs/chat.md#the-workbook-environment).

## What is on screen

Everything the agent works with is also on screen, for a person to check. All screenshots use the sample workbook
that comes with SheetTwin (a quotation with planted mistakes).

### 1. The errors, explained in plain language

Inconsistent formulas, typed-over values, totals that stop short of the data, broken references and 15 more kinds.
Each issue is shown in place, next to the cells it should match, with a fix you can preview and apply as a new
version.

![Issues page: Quote!G17 holds a typed-in 3,250 where its column calculates hours × labor rate, and Quote!I13 uses markup 1.12 where the other 19 rows use 1.15](docs/images/issues.png)

### 2. How the workbook is built

Tables, parameters and outputs are detected, and every cell gets a name: `Quote!J13` is
`quote["Cover plate"].margin`. Click any cell to see its formula and everything it is calculated from.

![Sheet structure: the quote table tinted, and cell J13 selected with its formula, calculation group and the 21 cells it depends on](docs/images/structure.png)

### 3. The data flow

A filled-down column is one node, so even a large workbook stays readable. Nodes with issues are flagged.

![Dependency graph of the sample: parameters and data columns on the left flow through formula groups to the outputs on the right](docs/images/graph.png)

### 4. The chat, with checked numbers

Ask in plain language. The reply comes with the steps the agent took, the sheets and cells it read, what it tried in
the sandbox, and a mark saying whether every number was checked.

![Chat: asked which products have a margin below 18%, it lists four in a table and draws the margin of every product as a bar chart, marked "every number checked against the data"](docs/images/chat.png)

### 5. The workbook recomputed as a verified Python twin

The formulas are translated into Python and checked against Excel's saved values (V1) and an independent engine on
random inputs (V2). Then try a scenario: what if copper costs 20% more? Each result says how far it can be trusted.

![What-if: copper price changed from 285 to 340, and the key outputs before and after, each with how far it can be trusted](docs/images/whatif.png)

Sensitivity ranks the inputs by how far each one moves a result, and goal seek finds the input value that reaches a
target.

![Sensitivity: a tornado chart of the inputs that move the total margin most, freight per unit first](docs/images/sensitivity.png)

### 6. A history you can trust

Every analysis and every change is recorded. Changes to the data are proposed first, and become a new version of the
file only when a person approves them.

![History tree: version 1 and 2 of the file on the main line, analyses on branches, an approved correction that became version 2 and one waiting for approval](docs/images/history.png)

## How it works

![The journey of one workbook, left to right. Your Excel file, which is never changed, is read into four layers (cells, formulas, structure, names) kept in one small database file. From that, rules find the mistakes, every formula becomes Python checked against what Excel saved, and the tables are tidied up to query. The agent uses all of it to look, query, try and propose, with every number checked, and the result comes on screen for a person to check. Everything before the agent is plain code that works without any AI model. A fifth step, Learn, keeps what the person decides (issues dismissed, terms defined, tables corrected, fixes approved), and an arrow leads back to the file: next time there are fewer false alarms, the terms and tables are known, and the fixes are ready to apply again](docs/images/how-it-works.png)

1. **Read (parse).** SheetIR reads the workbook into a layered model stored in one SQLite file: every cell, every
   formula in a position-independent form, formula groups, tables, parameters, relations from lookups, and a name for
   every cell. This step is deterministic Python, and an independent re-read checks it.
2. **Check (audit).** Rules over that model find the issues and explain them; no language model is involved, so the
   same file always gives the same findings.
3. **Recalculate (the twin).** Each formula group becomes one Python function. Before anything relies on the twin, it
   is compared with the values Excel saved (V1) and with pycel on random inputs (V2).
4. **Ask.** A language model, if configured, works as the agent: it chooses the tools and words the answer. SheetTwin
   runs every tool read-only, decides what an answer may rest on, and checks every number in the reply.
5. **Learn.** SheetTwin keeps what the reviewer decides, and the next review starts from it. An issue marked as
   intended is no longer reported, in this version of the file and the ones after it. A term defined in chat (*GM
   means gross margin*) is added to the project's instructions once the user confirms it, and every later question
   is given it. Tables corrected by hand are used on every later parse and carried over to the next version of the
   file. An approved correction can be applied again to a newer version. These are stored decisions: no model is
   retrained.

Beside steps 2 and 3, the workbook's tables are written out as clean tables with typed columns and units (the catalog,
in DuckDB). These are what the agent queries in SQL.

Details: [how SheetIR reads a workbook](docs/how-it-works.md) · [Python twin and history](docs/twin.md) ·
[chat and the agent](docs/chat.md)

## The AI stack

SheetTwin is neuro-symbolic by design. Code does what must be exact (reading formulas, finding errors,
recalculating), and the language model does what needs language (understanding the question, choosing a tool,
explaining the result). The model never works on the raw file: it works inside a model of the workbook that has
already been checked.

| Layer | What SheetTwin uses |
|---|---|
| **Agent and tool use** | One agent in a tool-use loop (`sheetir/agent/`): each step is one JSON action, validated against a schema and sent back with the error when it does not fit. 15 tools: `workbook_map`, `find_cells`, `read_range`, `trace_cell`, `list_issues`, `sandbox_edit`, `search_catalog`, `describe_table`, `run_sql`, `make_chart`, `model_cells`, `what_if`, `sensitivity`, `goal_seek`, `propose_correction` |
| **Environment** | The model acts on a parsed and checked model of the workbook, not on the file: cells and formulas, the dependency graph, the audit's issues with their fixes, and a sandbox that recomputes edits with the verified twin in memory ([above](#the-agent-and-its-environment)) |
| **Grounding** | Every number in the reply must appear in a tool result, or be plain arithmetic on such numbers that SheetTwin does again. A reply that fails is rewritten once, then marked with the numbers that could not be checked. Answers list the sheets, ranges and cells they read |
| **Guardrails** | SQL is parsed before it runs (one `SELECT`, catalog tables only, no file functions) on a read-only DuckDB connection with no external access and a timeout. A model endpoint outside the machine and the local network is refused by default |
| **Semantic layer and context engineering** | The model is not given the file. It gets a catalog of clean tables with typed columns, units, relations and a card per table, hints inside tool results (the values a column really holds, a join that multiplies rows), the project's instructions and documents, and terms from the conversation that the user confirmed |
| **Retrieval** | BM25 over the table cards and over passages of the project's documents, with local embeddings as an option |
| **LLM-assisted table reading** | Regions the layout rules are unsure of are sent to the model as text; its answer is validated and kept only if it holds |
| **Human in the loop** | The model can try a change in the sandbox and propose it, but has no tool to approve one. A person approves it, and only then does it become a new version of the file |
| **Model and serving** | Open weights: Qwen3.6-35B-A3B (mixture-of-experts) in FP8, served by vLLM for Intel XPU with tensor parallelism across two Arc Pro B70 cards ([below](#running-on-intel-arc-pro-b70)). Any OpenAI-compatible endpoint works (vLLM, llama.cpp, Ollama) |
| **MCP** | `sheetir mcp` serves the tables, the audit, cell traces and the twin's what-if to any Model Context Protocol client, read-only ([reference](docs/reference.md#mcp-server)) |
| **Classic ML** | Optional LightGBM classifiers trained on StatSheets recognize header rows (`--tables model`; hand-set weights are the default) |
| **Evaluation** | The same model (`gpt-5.4-mini`) and 180 questions on generated workbooks, on three systems: workbook pasted into the prompt 38.3%, agent on raw sheets 73.3%, full pipeline 100%. With a local model (`qwen3:30b-a3b`, sample workbook), enforcing the checks takes grounded Q&A from 23/28 to 28/28 ([benchmarks](docs/benchmarks.md)) |

What the language model is **not** used for: finding the errors and recalculating the workbook. Those are rules and
verified code, so the same file always gives the same findings.

## Results

![Questions answered right out of 180 on 30 messy generated workbooks, with the same model: 38.3% with the workbook pasted into the prompt, 73.3% for an agent with SQL on the raw sheets, 100% for the agent in SheetTwin. Beside the bars: 267,261 of 267,262 formula cells recalculated exactly as Excel did on 325 real workbooks, and 86 tokens per second from a local model on two Intel Arc Pro B70 cards](docs/images/results.png)

| Measured on | Result |
|---|---|
| **325 real workbooks** with formulas (Enron corpus, 275,603 formula cells) | 97.0% of formula cells translated to Python; of the 267,262 compared with Excel, 267,261 match cell by cell; all 183,404 V2 comparisons agree |
| **Enron Errors Corpus** (36 documented errors in 29 workbooks) | Totals that stop short: 7 of the 15 range errors found at the documented cells (earlier rules: 2); of the 43 such issues raised, 38 are at documented errors |
| **180 questions** on 30 generated messy workbooks | 100% correct, against 38.3% for pasting the workbook into the prompt and 73.3% for the same agent on raw sheets |
| **StatSheets** table detection (294 tables) | F1 78.0% at IoU ≥ 0.8 |
| **Local model on 2× Intel Arc Pro B70** | 86 tokens/s decoding; a typical answer from the agent in 6 to 8 s |

More, with how each was measured: [benchmarks](docs/benchmarks.md).

## Running on Intel Arc Pro B70

Built for the 2026 ASUS UGen AI League hackathon, this setup keeps everything on one machine: the app and the
language model run side by side on a workstation with two Intel Arc Pro B70 cards (32 GB each), and the chat never
calls an outside AI service.

![One workstation holds everything: the browser where you ask, SheetTwin on the CPU (it reads the file, finds the mistakes, recalculates and runs the agent) and the AI model, Qwen3.6-35B-A3B served by vLLM for Intel XPU. At 37.5 GB the model is too big for one card, so it is split across two Arc Pro B70 cards of 32 GB each. No outside AI service is used and nothing leaves the machine: 86 tokens per second, a typical answer in 6 to 8 s, and it works offline](docs/images/intel-arc.png)

- **The model needs both cards.** Qwen3.6-35B-A3B in FP8 (open weights, mixture-of-experts) is 37.5 GB, more than one
  32 GB card holds, so vLLM splits it across the two with tensor parallelism (`--tensor-parallel-size 2`).
- **The serving stack was chosen by measurement.** We asked the same three questions about a sample workbook on four
  backends on this machine; moving from eager execution to vLLM's XPU graph took decoding from 3.5 to 86 tokens per
  second, about 25 times faster:

  | Backend | Cards | Decode | Each of the three answers |
  |---|---|---|---|
  | vLLM 0.26 FP8, eager | 2 | 3.5 tok/s | 78–115 s |
  | llama.cpp SYCL, GGUF Q5_K_M | 1 | 91 tok/s | 4.8–8.9 s |
  | **vLLM 0.33 FP8 + XPU graph (what we run)** | 2 | 86 tok/s | **2.3–6.2 s** |
  | vLLM AWQ int4 | – | fails: MoE kernel error on XPU | – |

- **A typical answer from the agent takes 6 to 8 s.** The table above is from November 2026, with the chat as it was
  then. Today the agent takes a median of three steps per question, each one a call to the model. Over the 432
  questions of three question sets (the 180 generated ones and two sets about published workbooks, run on 18
  December 2026), the median answer took 6.3, 6.4 and 7.8 s per set, and 156 of the 179 questions of the largest
  published set were answered in under 10 s.
- **A model this size is enough, because the model is not asked to do the hard part.** Table structure, formulas and
  recalculation are worked out by code before the model is called; the model chooses a tool, writes one query and
  words the answer (see [How it works](#how-it-works)). Only the language model uses the GPUs.
- **It works offline.** The weights are loaded from the local cache with `HF_HUB_OFFLINE=1`, the model server listens
  on `127.0.0.1` only, and the vLLM image is pinned by digest.
- **One card is enough for a smaller setup:** llama.cpp with SYCL and the Q5_K_M GGUF runs on a single card, about
  2–3 s slower per answer.

```bash
cd deploy/intel-cloud && docker compose up -d --build   # vLLM on both cards, then the app
```

The Compose file, the measurements and the single-card fallback are in
[deploy/intel-cloud](deploy/intel-cloud/README.md).

## Quick start

**With Docker** (nothing else to install):

```bash
docker compose up --build        # then open http://localhost:8765/app/
```

**From source** (needs [uv](https://docs.astral.sh/uv/) and [Node.js](https://nodejs.org/) 20+):

```bash
uv sync
cd frontend && npm install && npm run build && cd ..
uv run sheetir serve             # then open http://127.0.0.1:8765/app/
```

In the app, click **Add** and drop in an Excel file, or load the sample workbook.

On Windows without a global uv, or with Smart App Control on, see [setup](docs/setup.md): run commands as
`python -m sheetir ...`. Common problems are in its [troubleshooting](docs/setup.md#troubleshooting) table.

**Optional: a language model for the agent.** Copy `.env.example` to `.env` and point it at any OpenAI-compatible
endpoint (Ollama, vLLM, llama.cpp, or a cloud API):

```bash
OPENAI_BASE_URL=http://127.0.0.1:11434/v1    # e.g. Ollama on this machine
SHEETIR_LLM_MODEL=qwen3:30b-a3b
```

An endpoint outside this machine and the local network is refused unless `SHEETIR_ALLOW_REMOTE_LLM=1`. Without a
model, the chat answers with built-in rules. See [chat](docs/chat.md).

**Without the UI:**

```bash
uv run sheetir sample samples/quotation.xlsx               # write the sample workbook
uv run sheetir build  samples/quotation.xlsx -o out/q.db   # parse it: counts, checks, issues
uv run sheetir twin   samples/quotation.xlsx -o model.py   # Python twin with V1 / V2
```

## Documentation

| Page | What is in it |
|---|---|
| [Using the app](docs/user-guide.md) | A tour of every view: adding data, chat, structure, SQL, issues, charts, graph, twin |
| [Setup](docs/setup.md) | Docker, from source, Windows notes, several users on one server, troubleshooting |
| [Intel Arc deployment](deploy/intel-cloud/README.md) | Docker Compose with vLLM on two Arc Pro B70 cards, measured backends, single-card fallback |
| [How it works](docs/how-it-works.md) | The four layers, table and relation detection, every issue kind, self-checks |
| [Python twin](docs/twin.md) | Translation, V1 / V2, what-if, sensitivity, goal seek, history, corrections |
| [Chat and the agent](docs/chat.md) | Model setup, the agent's workbook environment and sandbox, grounded answers, the catalog, projects and context |
| [Datasets](docs/datasets.md) | Folders of measurement CSV files: import, column names from a document, browsing rows, corrections, analysis and quality report |
| [Reference](docs/reference.md) | Command line, HTTP API, storage layout, database schema, example SQL |
| [Benchmarks](docs/benchmarks.md) | Every measured result, with how it was measured |
| [Development](docs/development.md) | Project layout, tests, working on the UI, screenshots |

## Status

A working prototype. It covers parsing, auditing, the verified twin, what-if with history and reviewed corrections,
and the agent with its workbook environment. Not done yet:

- **A benchmark of the workbook environment.** The cell, trace, issue and sandbox tools are covered by tests and by
  scripted questions on real workbooks, but have no measured benchmark yet.
- **More evaluation on real files.** The data agent was measured on generated workbooks only, and the grounded Q&A
  on the sample only.
- **Plain-language specification** of the whole workbook, and names for groups and fields proposed by the language
  model (names are slugs from the labels today).
- **Sharing a project between users** when each user has their own data.

Known limitations are listed at the end of [how it works](docs/how-it-works.md#known-limitations),
[twin](docs/twin.md#known-limitations) and [chat](docs/chat.md#known-limitations).

## Team

SheetTwin is built by **Information Is Ready**, IIR Lab, National Cheng Kung University.
