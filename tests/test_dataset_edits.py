"""Corrections of a dataset's values (sheetir.dataset_edits, web/history_api.py): proposed, approved by a person, then
the next version of the dataset, which the project's chat answers from."""

import pytest

import sheetir.web.app
from sheetir import dataset_edits as E
from tests.test_dataset import _AgentLLM, _files, _stream, _upload_dataset, client  # noqa: F401


def test_addresses_read_like_cells():
    assert E.parse("part01/L0005.csv!B12") == ("part01/L0005.csv", 2, 12)
    assert E.address("X4/part01/L0001.csv", 28, 3) == "X4/part01/L0001.csv!AB3" and E.col_index("AB") == 28
    for bad in ("part01/L0005.csv", "L0005.csv!12", "L0005.csv!b0"):
        with pytest.raises(E.EditError):
            E.parse(bad)


def _project_with_dataset(client):
    p = client.post("/api/projects", json={"name": "x4"}).json()["id"]
    wid = _upload_dataset(client, _files(), project=p).json()["id"]
    return p, wid


def test_a_correction_is_checked_before_it_is_recorded(client):
    p, wid = _project_with_dataset(client)
    for edits, words in [({"X4/part01/L0002.csv!B9": "1"}, "has 6 rows"), ({"X4/part01/L0002.csv!Z1": "1"}, "columns"),
                         ({"X4/part01/L0002.csv!B1": "abc"}, "not a number"), ({"X4/part01/L0099.csv!B1": "1"}, "no file")]:
        r = client.post(f"/api/projects/{p}/corrections", json={"workbook": wid, "edits": edits, "reason": "test"})
        assert r.status_code == 400 and words in r.text, r.text
    assert client.post(f"/api/projects/{p}/corrections", json={"workbook": wid, "edits": {"X4/part01/L0002.csv!B1": "1"},
                                                              "reason": " "}).status_code == 400  # a reason is needed


def test_an_approved_correction_is_the_next_version_and_the_chat_answers_from_it(client, monkeypatch, tmp_path):
    p, wid = _project_with_dataset(client)
    addr = "X4/part01/L0002.csv!B3"  # layer 2, third row, column 2 (time): 2200 in the files
    rec = client.post(f"/api/projects/{p}/corrections",
                      json={"workbook": wid, "edits": {addr: "83000"}, "reason": "time typed wrong", "by": "lim"}).json()
    assert rec["status"] == "pending" and rec["changes"] == {addr: "83000"} and rec["params"]["old"] == {addr: "2200"}
    sql = "SELECT c02 FROM measurements WHERE part = 1 AND layer = 2 ORDER BY c02 DESC LIMIT 1"

    def ask(answer, workbook):
        llm = _AgentLLM({"thought": "", "tool": "run_sql", "args": {"sql": sql}},
                        {"thought": "", "tool": "final_answer", "args": {"answer": answer, "result_ids": ["r1"]}})
        monkeypatch.setattr(sheetir.web.app, "get_llm", lambda: llm)
        return _stream(client, p, {"message": "largest time in layer 2 of part 1?", "lang": "en", "workbook": workbook})

    assert ask("2500", wid)["results"][0]["rows"] == [[2500.0]]  # pending: nothing changed yet
    done = client.post(f"/api/projects/{p}/history/{rec['ref']}/approve", json={"by": "lim"}).json()
    new = done["applied_as"]
    assert done["status"] == "approved" and new and new != wid
    entries = {e["id"]: e for e in client.get("/api/workbooks").json()}
    assert entries[new]["name"] == entries[wid]["name"] and entries[new]["version"] == 2
    assert new in client.get("/api/projects").json()[[x["id"] for x in client.get("/api/projects").json()].index(p)]["workbooks"]
    after = ask("83000", new)  # the app shows the new version once a correction is approved (onNewVersion)
    assert after["results"][0]["rows"] == [[83000.0]] and after["workbook"] == new
    old_rows = client.get(f"/api/workbooks/{wid}/rows", params={"file": "X4/part01/L0002.csv", "cols": "c02"}).json()
    new_rows = client.get(f"/api/workbooks/{new}/rows", params={"file": "X4/part01/L0002.csv", "cols": "c02"}).json()
    assert old_rows["rows"][2]["values"] == [2200.0] and new_rows["rows"][2]["values"] == [83000.0]  # v1 is kept
    d = client.get(f"/api/projects/{p}/history/{rec['ref']}/diff").json()
    assert [(c["cell"], c["a"], c["b"]) for c in d["inputs"]] == [(addr, "2200", "83000")] and d["cells"] == []
    v = client.get(f"/api/projects/{p}/versions/{new}").json()
    assert v["version"] == 2 and v["made_by"][0]["ref"] == rec["ref"] and v["diff"]["n_inputs"] == 1


def test_the_new_version_keeps_the_column_names(client):
    from sheetir import dictionary
    p, wid = _project_with_dataset(client)
    folder = sheetir.web.app.data_dir() / wid
    dictionary.apply(folder, [{"index": 2, "label": "Build time", "unit": "us", "definition": "time", "page": 3}], "spec.pdf")
    rec = client.post(f"/api/projects/{p}/corrections", json={"workbook": wid, "reason": "fix",
                      "edits": {"X4/part01/L0001.csv!B1": "999"}}).json()
    new = client.post(f"/api/projects/{p}/history/{rec['ref']}/approve", json={}).json()["applied_as"]
    s = client.get(f"/api/workbooks/{new}/summary").json()
    col = next(c for c in s["columns"] if c["index"] == 2)
    assert col["name"] == "c02_build_time" and col["label"] == "Build time" and col["unit"] == "us"
    assert client.post(f"/api/projects/{p}/corrections", json={"workbook": wid, "reason": "late",
                       "edits": {"X4/part01/L0001.csv!B1": "1"}}).json()["status"] == "pending"
    stale = client.get(f"/api/projects/{p}/history").json()["records"][0]["ref"]
    r = client.post(f"/api/projects/{p}/history/{stale}/approve", json={})
    assert r.status_code == 409 and "older version" in r.text  # as for a workbook: propose it on the newest


def test_a_file_with_a_header_row_is_corrected_on_the_right_line(tmp_path):
    from sheetir import dataset
    src = tmp_path / "src" / "sensors"
    src.mkdir(parents=True)
    (src / "a.csv").write_text("time,flow\r\n0,1\r\n\r\n1,2\r\n2,3\r\n")
    folder = tmp_path / "data" / dataset.import_folder(tmp_path / "data", src)["id"]
    assert E.check(folder, {"sensors/a.csv!B2": "9"}) == {"sensors/a.csv!B2": ("2", "9")}  # blank line skipped
    res = E.new_version(tmp_path / "data", folder, {"sensors/a.csv!B2": "9"})
    text = (tmp_path / "data" / res["id"] / "raw" / "sensors" / "a.csv").read_bytes()
    assert text == b"time,flow\r\n0,1\r\n\r\n1,9\r\n2,3\r\n"  # only that value, line endings kept
