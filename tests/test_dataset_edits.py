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


def test_an_older_version_comes_back_and_is_the_newest_again(client, monkeypatch):
    """Like a workbook's revert: proposed, approved, and the files are the older version's again, so that version is
    reused (no third copy) and the chat answers from it."""
    p, wid = _project_with_dataset(client)
    addr = "X4/part01/L0002.csv!B3"
    rec = client.post(f"/api/projects/{p}/corrections", json={"workbook": wid, "edits": {addr: "83000"}, "reason": "x"}).json()
    v2 = client.post(f"/api/projects/{p}/history/{rec['ref']}/approve", json={}).json()["applied_as"]
    back = client.post(f"/api/projects/{p}/corrections/revert", json={"workbook": v2, "to": wid, "reason": "it was right"})
    assert back.status_code == 200, back.text
    back = back.json()
    assert back["kind"] == "revert" and back["changes"] == {addr: "2200"} and back["params"]["old"] == {addr: "83000"}
    done = client.post(f"/api/projects/{p}/history/{back['ref']}/approve", json={}).json()
    assert done["status"] == "approved" and done["applied_as"] == wid  # the very same files: v1 is reused
    latest = next(e for e in client.get("/api/workbooks").json() if e["name"] == "X4")
    assert latest["id"] == wid  # most recently made first: v1 is the newest again
    rows = client.get(f"/api/workbooks/{wid}/rows", params={"file": "X4/part01/L0002.csv", "cols": "c02"}).json()
    assert rows["rows"][2]["values"] == [2200.0]
    same = client.post(f"/api/projects/{p}/corrections/revert", json={"workbook": wid, "to": wid, "reason": "x"})
    assert same.status_code == 400


def test_a_missing_value_is_written_as_the_files_write_it(tmp_path):
    from sheetir import dataset
    src = tmp_path / "src" / "p"
    src.mkdir(parents=True)
    (src / "L0001.csv").write_text("1,NaN\n2,3\n")
    folder = tmp_path / "data" / dataset.import_folder(tmp_path / "data", src)["id"]
    assert E.check(folder, {"p/L0001.csv!B2": "NaN"}) == {"p/L0001.csv!B2": ("3", "NaN")}
    with pytest.raises(E.EditError):
        E.check(folder, {"p/L0001.csv!B2": "abc"})


# ---- the chat's agent proposes a correction; a person approves it --------------------------------------------------

def test_the_agent_finds_the_value_and_proposes_the_change(client, monkeypatch):
    p, wid = _project_with_dataset(client)
    llm = _AgentLLM(
        {"thought": "", "tool": "find_values",
         "args": {"file": "X4/part01/L0002.csv", "line": 3, "columns": ["c02"]}},
        {"thought": "", "tool": "propose_value_change",
         "args": {"changes": [{"file": "X4/part01/L0002.csv", "line": 3, "column": "c02", "value": 83000}],
                  "reason": "the time was recorded wrong"}},
        {"thought": "", "tool": "final_answer",
         "args": {"answer": "已提出 C1：L0002.csv 第 3 行 c02 由 2200 改為 83000，請到歷史與修正核准。",
                  "result_ids": ["v1", "C1"]}})
    monkeypatch.setattr(sheetir.web.app, "get_llm", lambda: llm)
    r = _stream(client, p, {"message": "L0002.csv 第 3 行的 c02 應該是 83000，幫我改", "lang": "zh", "workbook": wid})
    assert "find_values" in llm.systems[0] and "propose_value_change" in llm.systems[0]
    assert r["records"] == ["C1"] and r["grounded"], r
    found = r["steps"][0]["result"]
    assert found["rows"] == [["X4/part01/L0002.csv", 3, 1, 2, 2200.0]]
    rec = client.get(f"/api/projects/{p}/history/C1").json()
    assert (rec["status"], rec["source"], rec["kind"]) == ("pending", "agent", "correction")
    assert rec["changes"] == {"X4/part01/L0002.csv!B3": "83000"} and rec["params"]["old"] == {"X4/part01/L0002.csv!B3": "2200"}
    assert rec["params"]["reason"] == "the time was recorded wrong"
    # nothing changed until a person approves it
    rows = client.get(f"/api/workbooks/{wid}/rows", params={"file": "X4/part01/L0002.csv", "cols": "c02"}).json()
    assert rows["rows"][2]["values"] == [2200.0]
    assert client.post(f"/api/projects/{p}/history/C1/approve", json={}).json()["status"] == "approved"


def test_the_agent_finds_a_value_by_a_condition_and_bad_changes_are_refused(client, monkeypatch):
    p, wid = _project_with_dataset(client)
    llm = _AgentLLM(
        {"thought": "", "tool": "find_values", "args": {"layer": 2, "part": 1, "filters": ["c02:eq:2200"],
                                                         "columns": ["c02"]}},
        {"thought": "", "tool": "propose_value_change",
         "args": {"changes": [{"file": "X4/part01/L0002.csv", "line": 99, "column": "c02", "value": 1}], "reason": "x"}},
        {"thought": "", "tool": "propose_value_change",
         "args": {"changes": [{"file": "X4/part01/L0002.csv", "line": 3, "column": "nope", "value": 1}], "reason": "x"}},
        {"thought": "", "tool": "propose_value_change",
         "args": {"changes": [{"file": "X4/part01/L0002.csv", "line": 3, "column": "c02", "value": 1}], "reason": " "}},
        {"thought": "", "tool": "final_answer", "args": {"answer": "沒有提出修正。", "result_ids": []}})
    monkeypatch.setattr(sheetir.web.app, "get_llm", lambda: llm)
    r = _stream(client, p, {"message": "第 2 層 c02 是 2200 的那筆在哪？", "lang": "zh", "workbook": wid})
    steps = r["steps"]
    assert steps[0]["result"]["rows"] == [["X4/part01/L0002.csv", 3, 1, 2, 2200.0]]
    assert "has 6 rows" in steps[1]["result"]["error"] and "no column" in steps[2]["result"]["error"]
    assert "reason" in steps[3]["result"]["error"] and r["records"] == []
    assert client.get(f"/api/projects/{p}/history").json()["records"] == []


def test_the_agent_may_name_a_file_by_its_own_name(client, monkeypatch):
    p, wid = _project_with_dataset(client)
    llm = _AgentLLM(
        {"thought": "", "tool": "find_values", "args": {"file": "L0002", "part": 1, "line": 3, "columns": ["c02"]}},
        {"thought": "", "tool": "propose_value_change",
         "args": {"changes": [{"file": "part01/l0002", "line": 3, "column": "c02", "value": 83000}], "reason": "wrong"}},
        {"thought": "", "tool": "find_values", "args": {"file": "L0099", "line": 1}},
        {"thought": "", "tool": "find_values", "args": {"file": "L0002.csv", "line": 1}},
        {"thought": "", "tool": "final_answer", "args": {"answer": "C1", "result_ids": ["C1"]}})
    monkeypatch.setattr(sheetir.web.app, "get_llm", lambda: llm)
    r = _stream(client, p, {"message": "L0002 第 3 行 c02 改成 83000", "lang": "zh", "workbook": wid})
    assert r["steps"][0]["result"]["rows"] == [["X4/part01/L0002.csv", 3, 1, 2, 2200.0]]
    assert client.get(f"/api/projects/{p}/history/C1").json()["changes"] == {"X4/part01/L0002.csv!B3": "83000"}
    assert "no file 'L0099'" in r["steps"][2]["result"]["error"]
    assert "more than one file" in r["steps"][3]["result"]["error"]


def test_a_workbook_gets_no_dataset_tools(tmp_path):
    from sheetir.agent.loop import answer
    from sheetir.build import build_ir
    from sheetir.catalog.store import build_catalog
    from sheetir.sample import make_quotation
    from tests.test_agent import ScriptedAgent

    make_quotation(tmp_path / "q.xlsx")
    build_ir(tmp_path / "q.xlsx", tmp_path / "ir.db", verify=False)
    h = build_catalog(tmp_path / "ir.db", tmp_path)

    class Recording(ScriptedAgent):
        def chat_json(self, messages, schema, **kw):
            self.system = messages[0]["content"]
            return super().chat_json(messages, schema, **kw)

    llm = Recording({"thought": "", "tool": "find_values", "args": {"line": 1}},
                    {"thought": "", "tool": "final_answer", "args": {"answer": "ok", "result_ids": []}})
    r = answer("change something", h, llm)
    assert "find_values" not in llm.system and "error" in r.steps[0].result
