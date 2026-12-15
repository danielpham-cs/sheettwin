"""Measurement datasets (sheetir.dataset): a folder of headerless numeric CSV files imported as one DuckDB table."""

import io
import json

import pytest
from fastapi.testclient import TestClient

import sheetir.web.app
from sheetir import dataset
from sheetir.catalog.project import ProjectCatalog
from sheetir.catalog.store import CatalogHandle
from sheetir.web.app import app


def _layer(part: int, layer: int, rows: int = 6) -> str:
    """Five columns: part, time, a size that is 0 on each file's first row, a value missing in layer 1, power."""
    out = []
    for i in range(rows):
        size = 0 if i == 0 else 0.1 * (i + layer)
        late = "NaN" if layer == 1 else f"{200 + i}"
        out.append(f"{part},{1000 * layer + 100 * i},{size:g},{late},{195 - i}")
    return "\n".join(out) + "\n"


def _files(parts=(1, 2), layers=(1, 2, 3)) -> dict[str, str]:
    return {f"X4/part{p:02d}/L{l:04d}.csv": _layer(p, l) for p in parts for l in layers}


@pytest.fixture
def folder(tmp_path):
    for rel, text in _files().items():
        p = tmp_path / "src" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return tmp_path / "src" / "X4"


def test_a_folder_becomes_one_table_with_part_and_layer(tmp_path, folder):
    res = dataset.import_folder(tmp_path / "data", folder)
    assert not res["duplicate"] and res["stats"]["rows"] == 36 and res["stats"]["parts"] == 2
    h = CatalogHandle.open(tmp_path / "data" / res["id"])
    assert h is not None and [c.sql_name for c in h.cards] == ["measurements"]
    con = h.connect()
    assert con.execute("SELECT part, layer, COUNT(*), COUNT(c04) FROM measurements GROUP BY 1, 2 ORDER BY 1, 2"
                       ).fetchall()[:3] == [(1, 1, 6, 0), (1, 2, 6, 6), (1, 3, 6, 6)]
    assert con.execute("SELECT source_file FROM measurements LIMIT 1").fetchone()[0] == "X4/part01/L0001.csv"
    card = h.cards[0]
    assert [c.name for c in card.columns][:5] == ["part", "layer", "source_file", "c01", "c02"]
    assert any(w.startswith("c04 is empty (NULL) in layer 1") for w in card.warnings), card.warnings
    assert any(w.startswith("c03 is exactly 0") for w in card.warnings), card.warnings
    assert {s["sheet"]: s["value"] for s in card.sources} == {"part01": "1", "part02": "2"}


def test_the_same_files_give_the_same_dataset(tmp_path, folder):
    a = dataset.import_folder(tmp_path / "data", folder)
    b = dataset.import_folder(tmp_path / "data", folder)
    assert a["id"] == b["id"] and b["duplicate"]
    assert not list((tmp_path / "data" / dataset.STAGING).iterdir())  # nothing left behind


def test_files_of_different_shapes_are_refused(tmp_path, folder):
    (folder / "part01" / "L0009.csv").write_text("1,2,3\n")
    with pytest.raises(dataset.DatasetError) as e:
        dataset.import_folder(tmp_path / "data", folder)
    assert e.value.kind == "mixed_shapes"
    assert [p.name for p in (tmp_path / "data").iterdir() if p.name != dataset.STAGING] == []


def test_text_in_a_number_column_is_refused(tmp_path, folder):
    (folder / "part01" / "L0002.csv").write_text("1,2,3,4,5\n1,2,x,4,5\n")
    with pytest.raises(dataset.DatasetError) as e:
        dataset.import_folder(tmp_path / "data", folder)
    assert e.value.kind == "not_numeric"


def test_paths_cannot_leave_the_dataset_folder(tmp_path):
    for bad in ("../x.csv", "a/../../x.csv", "C:/x.csv", ""):
        with pytest.raises(dataset.DatasetError):
            dataset.add_file(tmp_path, bad, b"1\n")


# ---- web ----------------------------------------------------------------------------------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SHEETIR_DATA", str(tmp_path / "data"))
    return TestClient(app)


def _upload_dataset(client, files: dict[str, str], name="X4", project=None, batch=4) -> dict:
    up = client.post("/api/datasets").json()["upload"]
    items = list(files.items())
    for i in range(0, len(items), batch):
        chunk = items[i:i + batch]
        r = client.post(f"/api/datasets/{up}/files", data={"paths": [p for p, _ in chunk]},
                        files=[("files", (p.rsplit("/", 1)[-1], io.BytesIO(t.encode()), "text/csv")) for p, t in chunk])
        assert r.status_code == 200, r.text
    return client.post(f"/api/datasets/{up}/finish", json={"name": name, "project": project})


def test_upload_lists_the_dataset_and_its_summary(client):
    res = _upload_dataset(client, _files())
    assert res.status_code == 200, res.text
    wid = res.json()["id"]
    entry = next(w for w in client.get("/api/workbooks").json() if w["id"] == wid)
    assert entry["kind"] == "dataset" and entry["status"] == "dataset" and entry["rows"] == 36
    s = client.get(f"/api/workbooks/{wid}/summary").json()
    assert s["kind"] == "dataset" and s["stats"]["layers"] == 3 and s["columns"][3]["empty_layers"] == "1"
    assert [p["folder"] for p in s["parts"]] == ["part01", "part02"]
    assert {"kind": "empty_layers", "columns": "c04", "layers": "1"} in s["notes"]
    assert {"kind": "constant", "columns": "c01", "value": 1.0} not in s["notes"]  # 1 and 2: two parts


def test_workbook_pages_say_not_applicable_for_a_dataset(client):
    wid = _upload_dataset(client, _files()).json()["id"]
    for url in (f"/api/workbooks/{wid}/sheet?name=x", f"/api/workbooks/{wid}/issues", f"/api/workbooks/{wid}/graph"):
        r = client.get(url)
        assert r.status_code == 409 and r.json()["detail"]["kind"] == "not_applicable", (url, r.text)


def test_a_dataset_can_be_deleted(client):
    wid = _upload_dataset(client, _files()).json()["id"]
    assert client.delete(f"/api/workbooks/{wid}").status_code == 200
    assert [w for w in client.get("/api/workbooks").json() if w["id"] == wid] == []


def test_a_bad_upload_says_why(client):
    files = _files()
    files["X4/part01/L0009.csv"] = "1,2\n"
    r = _upload_dataset(client, files)
    assert r.status_code == 400 and r.json()["detail"]["kind"] == "mixed_shapes"


def test_a_headerless_numeric_csv_upload_suggests_a_dataset(client):
    numbers = client.post("/api/workbooks", files={"file": ("L0001.csv", _layer(1, 1, rows=60).encode(), "text/csv")})
    table = client.post("/api/workbooks", files={"file": ("t.csv", b"name,qty\na,1\nb,2\n", "text/csv")})
    assert numbers.json()["suggest_dataset"] is True
    assert table.json()["suggest_dataset"] is False


class _AgentLLM:
    model = "scripted-agent"

    def __init__(self, *actions):
        self.actions, self.systems = list(actions), []

    def json(self, system, user, schema, name="answer"):
        if name == "route":
            raise AssertionError("a dataset question is never routed")
        raise AssertionError(name)

    def chat_json(self, messages, schema, **kw):
        self.systems.append(messages[0]["content"])
        return schema(**self.actions.pop(0))


def _stream(client, pid, body):
    with client.stream("POST", f"/api/projects/{pid}/chat/stream", json=body) as res:
        text = "".join(res.iter_text())
    last = text.strip().split("\n\n")[-1]
    assert last.startswith("event: final"), text
    return json.loads(last.split("data: ", 1)[1])


def test_project_chat_about_a_dataset_goes_to_the_agent(client, monkeypatch):
    p = client.post("/api/projects", json={"name": "x4"}).json()["id"]
    wid = _upload_dataset(client, _files(), project=p).json()["id"]
    llm = _AgentLLM({"thought": "q", "tool": "run_sql",
                     "args": {"sql": "SELECT AVG(c05) AS power FROM measurements WHERE part = 2 AND layer = 3"}},
                    {"thought": "done", "tool": "final_answer", "args": {"answer": "192.5 W", "result_ids": ["r1"]}})
    monkeypatch.setattr(sheetir.web.app, "get_llm", lambda: llm)
    r = _stream(client, p, {"message": "average power, part 2 layer 3?", "lang": "en", "workbook": wid})
    assert r["source"] == "agent" and r["grounded"] and r["workbook"] == wid, r
    assert r["results"][0]["rows"] == [[192.5]]
    assert [x["sheet"] for x in r["provenance"]] == ["part02"]  # the source narrowed to the part asked about


def test_a_dataset_beside_a_workbook_is_queried_by_the_project_agent(client, monkeypatch):
    p = client.post("/api/projects", json={"name": "mixed"}).json()["id"]
    client.post(f"/api/workbooks/sample?project={p}")
    wid = _upload_dataset(client, _files(), name="X4", project=p).json()["id"]
    llm = _AgentLLM({"thought": "q", "tool": "run_sql", "args": {"sql": "SELECT COUNT(*) AS n FROM x4__measurements"}},
                    {"thought": "done", "tool": "final_answer", "args": {"answer": "36 rows", "result_ids": ["r1"]}})
    monkeypatch.setattr(sheetir.web.app, "get_llm", lambda: llm)
    r = _stream(client, p, {"message": "how many rows?", "lang": "en", "workbook": wid})
    assert r["source"] == "agent" and r["results"][0]["rows"] == [[36]], r


def test_dataset_chat_without_a_model_says_one_is_needed(client):
    p = client.post("/api/projects", json={"name": "x4"}).json()["id"]
    wid = _upload_dataset(client, _files(), project=p).json()["id"]
    r = _stream(client, p, {"message": "average power?", "lang": "zh", "workbook": wid})
    assert r["source"] == "rules" and "語言模型" in r["reply"]
