# Setup and troubleshooting

[← README](../README.md)

Three ways to run SheetTwin: Docker (just to use it), from source with uv (to work on it), or from source without a
global uv (Windows). All of them serve the app at `http://127.0.0.1:8765`.

## With Docker (just to use it)

Requirements: [Docker](https://docs.docker.com/get-docker/) (Docker Desktop on Windows and macOS). No Python, Node or
uv needed.

```bash
docker compose up --build    # http://localhost:8765 (first build takes a few minutes)
```

After pulling new code, run the same command again to rebuild. Uploads and SheetIR databases live in the Docker volume
`sheettwin-data`, so they survive rebuilds (`docker compose down -v` deletes them). To enable the LLM features, put
`OPENAI_BASE_URL=...` and `SHEETIR_LLM_MODEL=...` (see [Chat and the language model](chat.md)) in a
`.env` file next to `docker-compose.yml`; it is read when the container starts and never copied into the image. A
server on the host is `http://host.docker.internal:<port>/v1` from inside the container.

## From source (to work on it)

Requirements: [uv](https://docs.astral.sh/uv/) (it installs Python 3.11+ and all dependencies) and
[Node.js](https://nodejs.org/) 20+ for the chat UI.

```bash
uv sync                      # create .venv and install dependencies

# build the chat UI once (and again after changing frontend/)
cd frontend
npm install
npm run build                # writes sheetir/web/static/app (git-ignored)
cd ..

# optional: answer chat questions with a language model (see docs/chat.md)
cp .env.example .env         # then edit it: endpoint, key, model

uv run sheetir serve         # http://127.0.0.1:8765
```

`uv run` installs any dependency added since the last sync (from `uv.lock`) before starting, so after a pull there is
no separate `uv sync` step. Run `sheetir serve` from the repository root: `.env` and the default `data/` folder are
found relative to the current directory.

### Without a global uv (Windows, PowerShell)

If uv is not installed (or you would rather not install it system-wide), put it inside the project's virtual
environment. Everything then lives in `.venv` and `frontend/node_modules`, and deleting those two folders removes it all.

```powershell
cd sheettwin
python -m venv .venv                           # Python 3.11+
.\.venv\Scripts\python -m pip install uv       # uv inside .venv only
.\.venv\Scripts\uv sync --inexact              # the exact versions in uv.lock, plus the dev tools

cd frontend; npm install; npm run build; cd ..

copy .env.example .env                         # optional: language model for the chat

.\.venv\Scripts\python -m sheetir serve        # http://127.0.0.1:8765
```

Install from `uv.lock` rather than with a plain `pip install -e .`: pip takes the newest release of every dependency,
which can differ from what the team tested (see the Smart App Control note below for one that breaks).

Use `python -m sheetir ...` to run any command; it is the same as `sheetir ...`. After activating the environment
(`.\.venv\Scripts\activate`), `python -m sheetir serve` is enough.

The one-command start, like `uv run sheetir serve` above (installs any new dependency from `uv.lock`, then starts):

```powershell
.\.venv\Scripts\uv run python -m sheetir serve   # or `uv run python -m sheetir serve` with a global uv
```

> **Windows Smart App Control.** Windows 11 with Smart App Control on blocks unsigned programs it has no reputation
> for, with *"An Application Control policy has blocked this file"* (應用程式控制原則已封鎖此檔案). Two places hit it:
> the `sheetir.exe` launcher that uv writes into `.venv\Scripts` (so `sheetir serve` and `uv run sheetir serve` fail
> while `python -m sheetir serve` works), and some freshly released wheels (DuckDB 2.0.1's `_duckdb.pyd` was blocked;
> 2.0.0, the version in `uv.lock`, loads). Run commands through `python -m sheetir`, and install from `uv.lock`.
> Turning Smart App Control off is a one-way switch on most Windows 11 builds, so it is not needed or recommended.

### After pulling new code

| What changed | Run |
|---|---|
| Python dependencies (`pyproject.toml`, `uv.lock`) | `uv sync` (or `.\.venv\Scripts\uv sync --inexact`); `uv run` does it by itself |
| Anything under `frontend/` | `cd frontend; npm install; npm run build` |
| Anything at all | restart `sheetir serve` |

The built UI in `sheetir/web/static/app` is not in git, so a pull alone does not update what `/` and `/app/` show.

## Pages

| URL | Page |
|---|---|
| `http://127.0.0.1:8765/` | Landing page: what SheetTwin does, with screenshots (for demos and reviewers) |
| `http://127.0.0.1:8765/app/` | The app: chat, sheet structure, SQL, issues, charts, dependency graph, twin and history (see the [user guide](user-guide.md)) |
| `http://127.0.0.1:8765/legacy` | The older structure browser: one HTML page with grid, issues, model and SQL |

The built app is not committed, so after cloning you need the `npm run build` step. Without it, `/`
shows the structure browser instead. Without Node, skip the `frontend` step and use the structure browser.

In the app, either drop in a workbook (**Add**) or load the sample workbook.

`sheetir serve` options:

| Option | Default | Meaning |
|---|---|---|
| `--host` | `127.0.0.1` | Use `0.0.0.0` to share with colleagues on the LAN |
| `--port` | `8765` | |
| `--data` | `data` (or `SHEETIR_DATA`) | Where uploads, databases, projects and their history are stored |

Neither page loads anything from a CDN or makes external requests, so both work offline.

## Several users on one server

By default everyone who opens the server shares one data folder. Behind a gateway that signs people in and passes who
they are in a request header, set `SHEETIR_USER_HEADER` to that header's name: each user then works in
`data/users/<user>/` and never sees anyone else's workbooks, projects, chats or history (`GET /api/me` says who you
are). Only turn this on where the header can come from the gateway alone, and bind the app to `127.0.0.1` so it cannot
be reached around the gateway. See `sheetir/web/users.py`.

The hackathon deployment (Intel Cloud VM, vLLM serving the model on two Arc GPUs, Docker Compose) is described in
[`deploy/intel-cloud/README.md`](../deploy/intel-cloud/README.md).

## Without the UI

```bash
uv run sheetir sample samples/quotation.xlsx            # generate the sample workbook
uv run sheetir build  samples/quotation.xlsx -o out/q.db
uv run sheetir trace  out/q.db "Quote!J13" --depth 2
uv run sheetir sql    out/q.db "SELECT cell_id, kind, detail FROM issues"
uv run sheetir twin   samples/quotation.xlsx -o model.py  # Python twin with V1 / V2 verification
```

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `[Errno 10048] error while attempting to bind on address ('127.0.0.1', 8765)` | Another `sheetir serve` is already running. Use it, stop it (Ctrl+C in its terminal), or start this one with `--port 8766` |
| `An Application Control policy has blocked this file` | Windows Smart App Control: see the note under [Without a global uv](#without-a-global-uv-windows-powershell). Use `python -m sheetir` |
| `ModuleNotFoundError` (e.g. `xlrd`, `duckdb`, `pycel`) after a pull | A dependency was added: `uv sync`. Without the dev tools, the tests fail to start with *"starlette.testclient module requires the httpx2 package"* |
| The UI looks old after a pull | Rebuild it: `cd frontend; npm run build`, then restart `sheetir serve` |
| A workbook parsed by an older SheetIR shows no summary, and **Files** (轉換檔案) says `500 Internal Server Error` | Its database predates a table the current code reads (e.g. `relations`), and the summary request fails before the UI can offer **Re-parse** (重新解析). Upload the same file again (identical bytes are re-parsed when their IR schema is old), or `POST /api/workbooks/<id>/rebuild` |
| Chat says the AI could not answer and the built-in rules replied | The model endpoint failed; hover the notice for the reason. With Ollama, `OPENAI_BASE_URL` must end in `/v1` (`http://<host>:11434/v1`) |
| Chat answers `500` only under `npm run dev` | The dev proxy cut a slow model reply. `next.config.ts` raises its limit to 5 minutes; `sheetir serve` on :8765 has no such limit |
