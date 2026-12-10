import json

import pytest
from fastapi.testclient import TestClient

from sheetir.web import memory
from sheetir.web.app import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SHEETIR_DATA", str(tmp_path))
    return TestClient(app)


# ---- finding the terms a user defines ----------------------------------------------------------------------------

@pytest.mark.parametrize("message, term, meaning", [
    ("GM here means gross margin", "GM", "gross margin"),
    ("By the way, COGS stands for cost of goods sold.", "COGS", "cost of goods sold"),
    ("GM là gross margin nhé", "GM", "gross margin"),
    ("Trong file này GM ở đây là gross margin", "GM", "gross margin"),
    ("unit cost nghĩa là giá vốn trên mỗi sản phẩm", "unit cost", "giá vốn trên mỗi sản phẩm"),
    ("NRE là viết tắt của non-recurring engineering", "NRE", "non-recurring engineering"),
    ("GM 是指毛利率", "GM", "毛利率"),
    ("「良率」的意思是合格品比例", "良率", "合格品比例"),
])
def test_finds_a_term_the_user_defines(message, term, meaning):
    assert memory.find_terms(message) == [{"term": term, "meaning": meaning}]


@pytest.mark.parametrize("message", [
    "GM là gì?",                       # a question, not a definition
    "What does GM mean?",
    "giá là 650",                      # a value: plain "là" needs an acronym
    "VAT là 5%",                       # an acronym with a number: a value, not a meaning
    "The total is the sum of column J",
    "Which products use material CU?",
])
def test_ignores_questions_and_values(message):
    assert memory.find_terms(message) == []


def test_finds_several_terms_once_each():
    got = memory.find_terms("GM means gross margin. NRE stands for non-recurring engineering. GM means gross margin.")
    assert got == [{"term": "GM", "meaning": "gross margin"}, {"term": "NRE", "meaning": "non-recurring engineering"}]


def test_knows_terms_already_in_the_instructions():
    text = "Amounts are in TWD.\n\nTerms learned from chat:\n- GM: gross margin"
    assert memory.known(text, "gm") and not memory.known(text, "NRE")
    assert not memory.known("GMV is the order value", "GM")  # whole words only


def test_remember_adds_one_section_and_keeps_the_rest():
    once = memory.remember("Amounts are in TWD.", "GM", "gross margin")
    twice = memory.remember(once, "NRE", "non-recurring engineering")
    assert twice == ("Amounts are in TWD.\n\nTerms learned from chat:\n- GM: gross margin\n"
                     "- NRE: non-recurring engineering")
    assert memory.remember("", "GM", "gross margin") == "Terms learned from chat:\n- GM: gross margin"


# ---- in the project chat -----------------------------------------------------------------------------------------

def _stream(client, pid, body):
    with client.stream("POST", f"/api/projects/{pid}/chat/stream", json=body) as res:
        text = "".join(res.iter_text())
    return json.loads(text.strip().split("\n\n")[-1].split("data: ", 1)[1])


def test_the_chat_offers_to_remember_a_term_and_saves_it(client):
    pid = client.post("/api/projects", json={"name": "q"}).json()["id"]
    client.post(f"/api/workbooks/sample?project={pid}")
    r = _stream(client, pid, {"message": "GM here means gross margin. What issues are there?", "lang": "en"})
    assert r["memory"] == [{"term": "GM", "meaning": "gross margin"}]

    saved = client.post(f"/api/projects/{pid}/memory", json={"term": "GM", "meaning": "gross margin"}).json()
    assert saved["instructions"].endswith("- GM: gross margin")
    assert client.get(f"/api/projects/{pid}/knowledge").json()["instructions"] == saved["instructions"]
    # once known, it is not offered again, and saving it twice changes nothing
    assert "memory" not in _stream(client, pid, {"message": "GM means gross margin", "lang": "en"})
    again = client.post(f"/api/projects/{pid}/memory", json={"term": "GM", "meaning": "gross margin"}).json()
    assert again["instructions"] == saved["instructions"]


def test_remembering_needs_a_term_and_a_meaning(client):
    pid = client.post("/api/projects", json={"name": "q"}).json()["id"]
    assert client.post(f"/api/projects/{pid}/memory", json={"term": " ", "meaning": "x"}).status_code == 400
    assert client.post("/api/projects/nope/memory", json={"term": "GM", "meaning": "gross margin"}).status_code == 404
