"""Conversations kept on the server (sheetir.web.chats), and follow-up questions read against them."""

import json
import unicodedata

import pytest
from fastapi.testclient import TestClient

import sheetir.web.app
from sheetir.web.app import app
from sheetir.web.chats import KEPT_ROWS, ChatError, Chats, clean_title, cut, slim


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SHEETIR_DATA", str(tmp_path))
    return TestClient(app)


def _events(client, pid, body):
    with client.stream("POST", f"/api/projects/{pid}/chat/stream", json=body) as res:
        text = "".join(res.iter_text())
    return [(b.split("\n", 1)[0].removeprefix("event: "), json.loads(b.split("data: ", 1)[1]))
            for b in text.strip().split("\n\n")]


def _ask(client, pid, body):
    events = _events(client, pid, body)
    finals = [data for kind, data in events if kind == "final"]
    assert finals, events
    return finals[0]


# ---- storage --------------------------------------------------------------------------------------------------------

def test_a_conversation_keeps_its_turns_in_order(tmp_path):
    store = Chats(tmp_path)
    assert store.threads() == []
    t = store.create()
    assert (t["title"], t["count"]) == ("", 0)
    turn = store.add_turn(t["id"], "  What is the   total? ", {"reply": "1,225,190", "cells": ["Invoice!F9"],
                                                                "source": "rules", "workbook": "abc"})
    assert (turn["user"]["content"], turn["assistant"]["content"], turn["assistant"]["cells"]) == (
        "  What is the   total? ", "1,225,190", ["Invoice!F9"])
    assert turn["assistant"]["meta"] == {"source": "rules", "workbook": "abc"} and turn["assistant"]["workbook"] == "abc"
    store.add_turn(t["id"], "And the discount?", {"reply": "12.5%", "cells": []})
    got = store.get(t["id"])
    assert got["title"] == "What is the total?" and got["count"] == 4  # named after its first question
    assert [m["role"] for m in got["messages"]] == ["user", "assistant", "user", "assistant"]
    assert store.turns(t["id"], 1) == [("And the discount?", "12.5%", [])]
    other = store.create("Margins")
    assert [x["id"] for x in store.threads()] == [other["id"], t["id"]]  # the one written to last first
    assert store.rename(t["id"], "  Totals  ")["title"] == "Totals"
    store.delete(other["id"])
    assert [x["id"] for x in store.threads()] == [t["id"]]
    with pytest.raises(ChatError) as e:
        store.get(other["id"])
    assert e.value.status == 404
    with pytest.raises(ChatError):
        store.get("../etc")


def test_a_conversation_is_named_from_its_first_question_and_told_apart(tmp_path):
    store = Chats(tmp_path)
    reply = {"reply": "No issues", "cells": []}
    sample = [{"id": "w1", "name": "quotation_sample.xlsx", "version": 1}]
    first, second, third = store.create()["id"], store.create()["id"], store.create()["id"]
    store.add_turn(first, "What issues are there?", reply, files=sample)
    store.add_turn(second, "What issues are there?", reply, files=sample)
    store.add_turn(third, "What issues are there?", reply, files=sample)
    titles = [store.get(t)["title"] for t in (first, second, third)]
    assert titles[0] == "What issues are there?" and titles[1] == "What issues are there? · quotation_sample"
    assert titles[2].startswith("What issues are there? · quotation_sample · ") and len(set(titles)) == 3
    assert cut("How much did each product line cost us in materials and labour last quarter?") == \
        "How much did each product line cost us in…"  # after a word
    zh = cut("這份報價單裡每一項產品的材料成本和人工成本加起來各是多少，跟上一季比起來怎麼樣")  # 39 characters, 78 columns
    width = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in zh)
    assert zh.endswith("…") and zh.startswith("這份報價單") and 44 <= width <= 48  # as wide as an English title
    assert clean_title(' “Quote margin check.” \n') == "Quote margin check" and clean_title("「報價毛利」。") == "報價毛利"


def test_the_model_names_a_conversation_but_never_over_the_users_name(tmp_path):
    store = Chats(tmp_path)
    t = store.create()["id"]
    store.add_turn(t, "What issues are there?", {"reply": "None", "cells": []})
    assert store.needs_name(t) and store.name(t, "“Issues in the quote.”") == "Issues in the quote"
    assert store.get(t)["titled"] == "model" and not store.needs_name(t)
    store.rename(t, "Mine")
    assert store.name(t, "Something else") is None and store.get(t)["title"] == "Mine"
    assert store.create("Named by the user")["titled"] == "user"


def test_a_stored_reply_keeps_what_the_chat_shows_but_not_the_rows():
    meta = {"source": "agent", "chart": {"type": "bar", "data": [{"x": 1}]},
            "results": [{"result_id": "r1", "sql": "SELECT 1", "row_count": 500, "rows": [[i] for i in range(500)]}],
            "steps": [{"n": 1, "tool": "run_sql", "args": {"sql": "SELECT 1"}, "thought": "count", "seconds": 0.1,
                       "result": {"row_count": 500, "sql": "SELECT 1", "rows": [[1]] * 500, "columns": ["n"]}}]}
    s = slim(meta)
    assert len(s["results"][0]["rows"]) == KEPT_ROWS and s["results"][0]["row_count"] == 500
    assert s["steps"][0]["result"] == {"row_count": 500, "sql": "SELECT 1"} and s["steps"][0]["args"] == meta["steps"][0]["args"]
    assert s["chart"] == meta["chart"] and len(meta["results"][0]["rows"]) == 500  # the reply itself is untouched


def test_a_conversation_from_the_browser_is_brought_over(tmp_path):
    kept = [{"id": "x1", "role": "user", "content": "Tổng tiền?"},
            {"id": "x2", "role": "assistant", "content": "1,225,190", "cells": ["Invoice!F9", 3], "workbook": "abc",
             "meta": {"source": "agent", "results": [{"rows": [[1]] * 50}]}},
            {"role": "system", "content": "not a chat message"}, "junk",
            {"id": "x3", "role": "assistant", "content": "Error: timeout", "error": True}]
    t = Chats(tmp_path).create(messages=kept)
    got = Chats(tmp_path).get(t["id"])
    assert t["title"] == "Tổng tiền?" and [m["content"] for m in got["messages"]] == ["Tổng tiền?", "1,225,190", "Error: timeout"]
    assert got["messages"][1]["cells"] == ["Invoice!F9"] and len(got["messages"][1]["meta"]["results"][0]["rows"]) == KEPT_ROWS
    assert got["messages"][2]["error"] is True
    assert Chats(tmp_path).turns(t["id"], 5) == [("Tổng tiền?", "1,225,190", ["Invoice!F9"])]  # the error is left out


# ---- API ------------------------------------------------------------------------------------------------------------

def test_conversations_over_the_api(client):
    p = client.post("/api/projects", json={"name": "q"}).json()["id"]
    t = client.post(f"/api/projects/{p}/chats", json={}).json()
    assert client.get(f"/api/projects/{p}/chats").json()["threads"] == [t]
    assert client.patch(f"/api/projects/{p}/chats/{t['id']}", json={"title": "Totals"}).json()["title"] == "Totals"
    assert client.get(f"/api/projects/{p}/chats/{t['id']}").json()["messages"] == []
    assert client.get(f"/api/projects/{p}/chats/0123456789ab").status_code == 404
    assert client.get("/api/projects/0123456789ab/chats").status_code == 404
    assert client.delete(f"/api/projects/{p}/chats/{t['id']}").json() == {"deleted": t["id"]}
    assert client.get(f"/api/projects/{p}/chats").json()["threads"] == []
    # a deleted project takes its conversations with it
    client.post(f"/api/projects/{p}/chats", json={"title": "kept until the project goes"})
    assert client.delete(f"/api/projects/{p}").status_code == 200
    assert client.get(f"/api/projects/{p}/chats").status_code == 404


def test_a_question_and_its_answer_are_kept_in_the_conversation(client):
    p = client.post("/api/projects", json={"name": "q"}).json()["id"]
    wid = client.post(f"/api/workbooks/sample?project={p}").json()["id"]
    t = client.post(f"/api/projects/{p}/chats", json={}).json()["id"]
    r = _ask(client, p, {"message": "What issues are there?", "lang": "en", "workbook": wid, "thread": t})
    assert r["thread"] == t and r["turn"]["user"]["content"] == "What issues are there?"
    assert r["turn"]["assistant"]["content"] == r["reply"] and "asked_as" not in r  # no model: read as asked
    assert r["turn"]["assistant"]["files"] == [{"id": wid, "name": "quotation_sample.xlsx", "version": 1}]
    assert r["turn"]["assistant"]["at"] == r["turn"]["user"]["at"]
    got = client.get(f"/api/projects/{p}/chats/{t}").json()
    assert got["title"] == "What issues are there?" and got["messages"] == [r["turn"]["user"], r["turn"]["assistant"]]
    # without a thread nothing is kept, as before
    assert "turn" not in _ask(client, p, {"message": "Quote!J13", "lang": "en", "workbook": wid})
    assert client.get(f"/api/projects/{p}/chats/{t}").json()["count"] == 2
    unknown = client.post(f"/api/projects/{p}/chat/stream", json={"message": "?", "lang": "en", "thread": "0123456789ab"})
    assert unknown.status_code == 404  # refused before the stream starts


def test_a_failed_answer_is_not_kept(client, monkeypatch):
    p = client.post("/api/projects", json={"name": "q"}).json()["id"]
    client.post(f"/api/workbooks/sample?project={p}")
    t = client.post(f"/api/projects/{p}/chats", json={}).json()["id"]

    def broken(*a, **k):
        raise RuntimeError("model unreachable")
    monkeypatch.setattr(sheetir.web.app, "_project_chat", broken)
    kind, data = _events(client, p, {"message": "Totals?", "lang": "en", "thread": t})[-1]
    assert kind == "error" and "model unreachable" in data["error"]
    assert client.get(f"/api/projects/{p}/chats/{t}").json()["count"] == 0


# ---- follow-up questions ---------------------------------------------------------------------------------------------

class _FollowUpLLM:
    """Routes every question to the agent, rewrites a follow-up as `rewrite`, names a conversation `title`, and plays
    the agent's actions."""
    model = "scripted"

    def __init__(self, rewrite, *actions, title="“Product count in the quote.”"):
        self.rewrite, self.actions, self.title, self.asked, self.agent_questions = rewrite, list(actions), title, [], []

    def json(self, system, user, schema, name="answer"):
        self.asked.append((name, user))
        if name == "standalone":
            return {"question": self.rewrite}
        if name == "route":
            return {"route": "data"}
        if name == "title":
            return {"title": self.title}
        raise AssertionError(name)

    def calls(self, name):
        return [u for n, u in self.asked if n == name]

    def chat_json(self, messages, schema, **kw):
        self.agent_questions.append(messages[1]["content"])
        return schema(**self.actions.pop(0))


def _sales_xlsx(qty: int = 5) -> bytes:
    import io

    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sales"
    ws.append(["Product", "Qty", "Price", "Amount"])
    for i, (p, q, pr) in enumerate([("Heat sink 40", qty, 12), ("Shield can", 3, 8), ("Gear housing", 7, 20)], start=2):
        ws.append([p, q, pr, f"=B{i}*C{i}"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_an_answer_keeps_the_file_versions_it_rests_on(client, monkeypatch):
    """The project's agent answers from several files: the answer names each version, which stays as it was when a
    newer version of a file is uploaded later (the chat then says the answer is from an older one)."""
    p = client.post("/api/projects", json={"name": "both"}).json()["id"]
    quote = client.post(f"/api/workbooks/sample?project={p}").json()["id"]
    up = lambda data: client.post("/api/workbooks", files={"file": ("sales.xlsx", data)}, data={"project": p}).json()["id"]  # noqa: E731
    sales = up(_sales_xlsx())
    table = client.get(f"/api/workbooks/{sales}/catalog").json()["cards"][0]["sql_name"]
    sql = (f'SELECT (SELECT COUNT(*) FROM quotation_sample__t_quote__t1) AS quotes, '
           f'(SELECT SUM(qty) FROM "sales__{table}") AS sold')
    llm = _FollowUpLLM("", {"thought": "both", "tool": "run_sql", "args": {"sql": sql}},
                       {"thought": "done", "tool": "final_answer", "args": {"answer": "Quotes and sales, side by side.",
                                                                            "result_ids": ["r1"]}})
    monkeypatch.setattr(sheetir.web.app, "get_llm", lambda: llm)
    t = client.post(f"/api/projects/{p}/chats", json={}).json()["id"]
    r = _ask(client, p, {"message": "Quote lines and units sold?", "lang": "en", "workbook": quote, "thread": t})
    assert r["source"] == "agent"
    assert sorted((f["name"], f["version"]) for f in r["turn"]["assistant"]["files"]) == [
        ("quotation_sample.xlsx", 1), ("sales.xlsx", 1)]
    newer = up(_sales_xlsx(qty=6))
    assert next(w for w in client.get("/api/workbooks").json() if w["id"] == newer)["version"] == 2
    kept = client.get(f"/api/projects/{p}/chats/{t}").json()["messages"][1]["files"]
    assert {f["id"]: f["version"] for f in kept} == {quote: 1, sales: 1}


def test_a_follow_up_is_read_against_the_conversation(client, monkeypatch):
    p = client.post("/api/projects", json={"name": "q"}).json()["id"]
    wid = client.post(f"/api/workbooks/sample?project={p}").json()["id"]
    table = client.get(f"/api/workbooks/{wid}/catalog").json()["cards"][0]["sql_name"]
    t = client.post(f"/api/projects/{p}/chats", json={}).json()["id"]
    count = {"thought": "count", "tool": "run_sql", "args": {"sql": f'SELECT COUNT(*) AS n FROM "{table}"'}}
    done = {"thought": "done", "tool": "final_answer", "args": {"answer": "The quote lists its products.", "result_ids": ["r1"]}}
    llm = _FollowUpLLM("How many products are in the quote whose unit cost is above 1000?", count, done, count, done)
    monkeypatch.setattr(sheetir.web.app, "get_llm", lambda: llm)

    events = _events(client, p, {"message": "How many products are in the quote?", "lang": "en", "workbook": wid,
                                  "thread": t})
    first = next(d for k, d in events if k == "final")
    assert first["source"] == "agent" and "asked_as" not in first
    assert "standalone" not in [n for n, _ in llm.asked]  # the first question of a conversation stands on its own
    # once the answer is out, the model names the conversation: an event after the answer, and kept
    assert [k for k, _ in events][-2:] == ["final", "title"] and events[-1][1] == {"thread": t, "title": "Product count in the quote"}
    assert "Question: How many products are in the quote?" in llm.calls("title")[0]
    assert client.get(f"/api/projects/{p}/chats/{t}").json()["titled"] == "model"

    second = _ask(client, p, {"message": "And how many of them cost more than 1000?", "lang": "en", "workbook": wid,
                              "thread": t})
    (prompt,) = llm.calls("standalone")
    assert "User: How many products are in the quote?" in prompt
    assert "SheetTwin: The quote lists its products." in prompt
    assert prompt.rstrip().endswith("Follow-up: And how many of them cost more than 1000?")
    assert second["asked_as"] == llm.rewrite and llm.rewrite in llm.agent_questions[-1]  # the agent got the whole question
    kept = client.get(f"/api/projects/{p}/chats/{t}").json()["messages"]
    assert kept[2]["content"] == "And how many of them cost more than 1000?"  # kept as the user asked it
    assert kept[3]["meta"]["asked_as"] == llm.rewrite and all("rows" not in s["result"] for s in kept[3]["meta"]["steps"])

    # a message that is only cell ids is not rewritten: the cell card answers it
    cells = _ask(client, p, {"message": "Quote!J13", "lang": "en", "workbook": wid, "thread": t})
    assert cells["source"] == "rules" and "asked_as" not in cells and len(llm.calls("standalone")) == 1
    assert len(llm.calls("title")) == 1  # named once: later answers keep the name
