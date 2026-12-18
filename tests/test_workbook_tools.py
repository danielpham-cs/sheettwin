"""The agent's workbook environment (sheetir/agent/workbook_tools.py): looking at cells, formulas, traces and issues,
and trying an edit in the sandbox, on the sample quotation (Quote!I13 and Quote!G17 are its two seeded mistakes)."""

import filecmp
import shutil

import pytest

from sheetir.agent.loop import answer
from sheetir.agent.protocol import AgentAction
from sheetir.agent.tools import Toolbox
from sheetir.agent.workbook_tools import NAMES, WorkbookTools
from sheetir.build import build_ir
from sheetir.catalog.store import build_catalog
from sheetir.llm import LLMError
from sheetir.sample import make_quotation

WID = "0123456789ab"


@pytest.fixture(scope="module")
def folder(tmp_path_factory):
    d = tmp_path_factory.mktemp("env") / WID
    d.mkdir()
    build_ir(make_quotation(d / "quotation.xlsx"), d / "ir.db")
    return d


@pytest.fixture()
def env(folder):
    return WorkbookTools([(WID, "quotation.xlsx", folder / "ir.db")])


def view(tools, tool, **args):
    res = tools.dispatch(tool, args)
    assert "error" not in res, res
    return res, res["view"]


def test_the_map_names_the_sheets_tables_and_issues(env):
    res, v = view(env, "workbook_map")
    sheets = {s["sheet"]: s for s in v["sheets"]}
    assert list(sheets) == ["Inputs", "Materials", "Quote", "Report"]
    assert sheets["Quote"]["used_range"] == "A1:J22" and sheets["Quote"]["formulas"] == 104
    quote = sheets["Quote"]["tables"][0]
    assert {k: quote[k] for k in ("name", "range", "header_row", "total_row")} == \
        {"name": "quote", "range": "A1:J21", "header_row": 1, "total_row": 22}
    # what the table holds: its headings and first rows, so the model need not guess from the sheet's name
    assert quote["columns"][:3] == ["Product", "Material", "Copper (kg)"] and quote["columns"][-1] == "Margin"
    assert quote["first_rows"][0].startswith("Motor housing A | CU | 1.8")
    assert any(label == "Copper price (TWD/kg) 285" for label in sheets["Inputs"]["labels"])
    assert v["issues_by_severity"]["high"] == 2 and res["result_id"] == "v1"


def test_a_range_is_read_with_values_and_formulas(env):
    res, v = view(env, "read_range", range="quote!a13:j13")  # the sheet's case does not matter
    assert v["sheet"] == "Quote" and v["cells"] == 10 and v["formulas"] == 5
    assert 'A13="Cover plate"' in v["grid"] and "{=H13*1.12+Inputs!$B$6}" in v["grid"]
    assert v["write_cells_as"] == "Quote!A13"
    # the file was written by a program, so Excel saved no results: the twin's values stand in
    price = next(r for r in res["rows"] if r[0] == "Quote!I13")
    assert price[2] == "=H13*1.12+Inputs!$B$6" and isinstance(price[1], float) and price[1] > 0
    assert res["sources"] == [{"sheet": "Quote", "range": "A13:J13", "table_title": "cells read",
                               "workbook": "quotation.xlsx", "workbook_id": WID}]


def test_a_large_range_is_cut_and_says_so(env):
    res, v = view(env, "read_range", range="Quote!A:J")
    assert res["truncated"] and "read the rest" in v["truncated"] and len(res["rows"]) < v["cells"]


def test_a_sheet_must_be_known_and_named(env):
    assert "no sheet" in env.dispatch("read_range", {"range": "Nope!A1:B2"})["error"]
    assert "say which sheet" in env.dispatch("trace_cell", {"cell": "G17"})["error"]
    assert "range" in env.dispatch("trace_cell", {"cell": "Quote!G17:G18"})["error"]


def test_a_label_is_found_with_the_value_beside_it(env):
    _, v = view(env, "find_cells", query="labor rate")
    first = v["cells"][0]
    assert first["cell"] == "Inputs!A5" and first["right"] == "B5=650"
    assert v["found"] > len(v["cells"]) and "more" in v
    assert "hint" in view(env, "find_cells", query="zebra quantum")[1]


def test_a_cell_in_a_table_is_found_by_its_row_and_column(env):
    _, v = view(env, "find_cells", query="How is the Cover plate price calculated?")  # filler words do not count
    assert [c["cell"] for c in v["cells"]] == ["Quote!I13"] and v["cells"][0]["formula"] == "=H13*1.12+Inputs!$B$6"
    _, sql_name = view(env, "find_cells", query="cover plate unit_cost")  # a column written the way SQL names it
    assert [c["cell"] for c in sql_name["cells"]] == ["Quote!H13"]
    _, close = view(env, "find_cells", query="cover plate discount")
    assert "discount" in close["note"] and close["cells"][0]["cell"] == "Quote!A13"


def test_a_trace_shows_the_cells_own_formula_and_what_it_reads(env):
    _, v = view(env, "trace_cell", cell="Quote!I13", depth=1)
    assert v["formula"] == "=H13*1.12+Inputs!$B$6"  # its own, not the column's 1.15
    assert {c["cell"] for c in v["cells"]} == {"Inputs!B6", "Quote!H13"}
    _, typed = view(env, "trace_cell", cell="Quote!G17")
    assert typed["typed"] and typed["value"] == "3250" and not typed["cells"]


def test_dependents_follow_ranges(env):
    _, v = view(env, "trace_cell", cell="Quote!G17", direction="dependents", depth=3)
    cells = {c["cell"]: c["level"] for c in v["cells"]}
    assert cells["Quote!H17"] == 1 and cells["Quote!G22"] == 1  # G22 reads it inside SUM(G2:G21)
    assert cells["Report!B3"] == 3


def test_issues_come_explained_with_their_fix(env):
    res, v = view(env, "list_issues")
    assert v["issues_in_workbook"] == 7 and [i["cell"] for i in v["issues"][:2]] == ["Quote!I13", "Quote!G17"]
    assert "1.12" in v["issues"][0]["explanation"] and "=H13*1.15+Inputs!$B$6" in v["issues"][0]["fix"]
    # the cell's contents and the fix as edits: what the sandbox and a correction take as they are
    assert v["issues"][0]["contents"].startswith("=H13*1.12")
    assert v["issues"][0]["fix_edits"] == {"Quote!I13": "=H13*1.15+Inputs!$B$6"}
    assert v["issues"][1]["contents"] == "3250" and v["issues"][1]["fix_edits"]["Quote!G17"].startswith("=")
    _, tried = view(env, "sandbox_edit", edits=v["issues"][0]["fix_edits"])
    assert tried["edited"][0]["contents_before"].startswith("=H13*1.12")
    assert tried["edited"][0]["contents_after"] == "=H13*1.15+Inputs!$B$6"
    env.dispatch("sandbox_edit", {"reset": True})
    assert len(res["rows"]) == 7
    _, one = view(env, "list_issues", cell="Quote!G17")
    assert one["matching"] == 1 and one["issues"][0]["problem"] == "Typed-in value in a formula column"
    _, none = view(env, "list_issues", sheet="Materials")
    assert none["matching"] == 0 and "no issue matches" in none["note"]


def test_the_sandbox_recomputes_adds_up_and_resets(env):
    res, v = view(env, "sandbox_edit", edits={"quote!g17": "=E17*LaborRate"})
    assert v["sandbox"] == {"Quote!G17": "=E17*LaborRate"} and res["result_id"] == "x1"
    assert v["edited"][0]["before"] == 3250 and v["edited"][0]["after"] == pytest.approx(195)  # 0.3 h x 650
    assert v["cells_that_change"] == 7 and any(e["cell"] == "Quote!G22" for e in v["effects"])
    _, both = view(env, "sandbox_edit", edits={"Quote!I13": "=H13*1.15+Inputs!$B$6"})
    assert set(both["sandbox"]) == {"Quote!G17", "Quote!I13"}  # edits add up
    bad = env.dispatch("sandbox_edit", {"edits": {"Quote!I13": "=NOSUCHFUNCTION(H13"}})
    assert "error" in bad and set(env.sandbox[WID]) == {"Quote!G17", "Quote!I13"}  # a refused edit is not kept
    _, empty = view(env, "sandbox_edit", reset=True)
    assert empty["sandbox"] == {} and WID not in env.sandbox


def test_nothing_on_disk_changes(folder, tmp_path):
    before = tmp_path / "before"
    shutil.copytree(folder, before)
    env = WorkbookTools([(WID, "quotation.xlsx", folder / "ir.db")])
    for tool, args in [("workbook_map", {}), ("read_range", {"range": "Quote!A1:J22"}),
                       ("find_cells", {"query": "margin"}), ("trace_cell", {"cell": "Report!B3", "depth": 4}),
                       ("list_issues", {}), ("sandbox_edit", {"edits": {"Inputs!B5": "700", "Quote!G17": "=E17*B5"}})]:
        assert "error" not in env.dispatch(tool, args)
    cmp = filecmp.dircmp(before, folder)
    assert not cmp.diff_files and not cmp.left_only and not cmp.right_only


@pytest.fixture(scope="module")
def postings(tmp_path_factory):
    """A trading book whose deals look their price up on a sheet of posted crude prices, as Enron's did: the sheet
    is called "Postings", which reads as bookkeeping unless its contents are shown."""
    import datetime as dt

    from openpyxl import Workbook

    d = tmp_path_factory.mktemp("postings") / "abcdef012345"
    d.mkdir()
    wb = Workbook()
    p = wb.active
    p.title = "Postings"
    p.append(["Posting:", "01-186"])
    p.append(["Date:", dt.datetime(2001, 11, 14)])
    for crude, price in [("WTI", 16.5), ("WTS", 11.75), ("LLS", 15.75)]:
        p.append([crude, price])
    p["A9"], p["B9"], p["C9"] = "DEL_POINT_CD", "Posting", "Price"
    points = [("CUSHING", "WTI"), ("ST.JAMES", "LLS"), ("MIDLAND", "WTS"), ("ADAIR", "WTI")]
    for i, (point, crude) in enumerate(points, start=10):
        p[f"A{i}"], p[f"B{i}"], p[f"C{i}"] = point, crude, f"=VLOOKUP(B{i},$A$3:$B$5,2,FALSE)"
    deals = wb.create_sheet("Deals")
    deals.append(["DEAL NUMBER", "COUNTER PARTY", "SWAP_QTY", "DEL_POINT_CD", "Posting", "Notional Value"])
    rows = [("Y23916.2", "AMOCOPROD", -15500, "CUSHING"), ("Y23916.1", "AMOCOPROD", 15500, "ST.JAMES"),
            ("YE5034.1", "BAYOILUSALIM", 20000, "MIDLAND"), ("YE5035.1", "BAYOILUSALIM", -5000, "ADAIR"),
            ("Q60823.1", "CONAGRAENESER", -90000, "CUSHING")]
    for r, (deal, party, qty, point) in enumerate(rows, start=2):
        deals.append([deal, party, qty, point, f"=VLOOKUP(D{r},Postings!$A$10:$C$13,3,FALSE)", f"=C{r}*E{r}"])
    wb.save(d / "book.xlsx")
    build_ir(d / "book.xlsx", d / "ir.db")
    return WorkbookTools([(d.name, "book.xlsx", d / "ir.db")])


def test_the_map_shows_what_a_sheet_holds_and_how_sheets_use_each_other(postings):
    import json

    _, v = view(postings, "workbook_map")
    sheet = next(s for s in v["sheets"] if s["sheet"] == "Postings")
    shown_of_it = json.dumps(sheet, ensure_ascii=False)
    assert "WTI" in shown_of_it and "16.5" in shown_of_it and "2001-11-14" in shown_of_it
    assert "00:00:00" not in shown_of_it  # a date's midnight is left out
    lookups = {(x["on"], x["looks_up"]): x for x in v["links"]["lookups"]}
    deals = lookups[("Deals", "Postings!A10:A13")]
    assert deals["function"] == "VLOOKUP" and deals["returns"] == "Postings!C10:C13" and deals["cells"] == 5
    assert lookups[("Postings", "Postings!A3:A5")]["cells"] == 4
    assert {"sheet": "Deals", "reads_from": "Postings", "cells": 5} in v["links"]["reads_other_sheets"]


def test_the_rules_say_to_describe_a_sheet_from_its_contents(env):
    assert "never from its name alone" in env.prompt() and "`links`" in env.prompt()


def test_a_large_map_is_made_to_fit():
    import json

    from sheetir.agent.workbook_tools import MAP_MAX_CHARS, _fit

    table = {"name": "t", "range": "A1:Z500", "columns": ["a" * 28] * 10, "first_rows": ["x" * 90] * 3}
    view = {"workbook": "big.xlsx", "sheets": [{"sheet": f"S{i}", "labels": ["l" * 48] * 12,
                                                 "tables": [dict(table) for _ in range(12)]} for i in range(20)]}
    _fit(view)
    assert len(json.dumps(view, ensure_ascii=False)) <= MAP_MAX_CHARS
    # what is left out is counted, not dropped silently; the last sheets give way first
    assert view["sheets"][0]["more_tables"] == 8 and view["sheets"][-1]["more_tables"] == 11


class Scripted:
    """A model that returns a fixed sequence of actions from chat_json."""
    model = "scripted"

    def __init__(self, *actions):
        self.actions = list(actions)
        self.seen = []

    def chat_json(self, messages, schema, **kw):
        self.seen.append(messages[-1]["content"])
        if not self.actions:
            raise LLMError("no more actions")
        a = self.actions.pop(0)
        return schema(**a) if schema is AgentAction else schema(answer=a["answer"])


@pytest.fixture(scope="module")
def catalog(folder):
    return build_catalog(folder / "ir.db", folder)


def test_the_agent_answers_from_the_cells_it_read(folder, catalog):
    env = WorkbookTools([(WID, "quotation.xlsx", folder / "ir.db")])
    llm = Scripted(
        {"thought": "the cell's own formula", "tool": "trace_cell", "args": {"cell": "Quote!I13", "depth": 1}},
        {"thought": "done", "tool": "final_answer",
         "args": {"answer": "`Quote!I13` is its unit cost times 1.12, plus the freight of 120.", "result_ids": ["v1"]}})
    r = answer("How is the price of the cover plate calculated?", catalog, llm, workbook=env)
    assert r.stopped is None and r.grounded and [s.tool for s in r.steps] == ["trace_cell", "final_answer"]
    assert r.provenance == [{"sheet": "Quote", "range": "I13", "table_title": "cell traced",
                             "workbook": "quotation.xlsx", "workbook_id": WID}]
    assert r.results[0]["result_id"] == "v1" and r.results[0]["columns"][:3] == ["cell", "level", "value"]


def test_a_number_from_no_cell_the_agent_read_goes_back_and_is_flagged(folder, catalog):
    env = WorkbookTools([(WID, "quotation.xlsx", folder / "ir.db")])
    wrong = {"thought": "done", "tool": "final_answer",
             "args": {"answer": "`Quote!I13` uses 1.12 where the other rows use 1.15.", "result_ids": ["v1"]}}
    llm = Scripted({"thought": "look", "tool": "trace_cell", "args": {"cell": "Quote!I13", "depth": 1}}, wrong,
                   dict(wrong))
    r = answer("How is the price of the cover plate calculated?", catalog, llm, workbook=env)
    assert "1.15" in llm.seen[2] and "do not appear" in llm.seen[2]  # 1.15 is in no cell it read: sent back once
    assert r.ungrounded == ["1.15"] and not r.grounded


def test_the_prompt_describes_the_tools_only_when_the_workbook_is_given(folder, catalog):
    seen = {}

    class Peek(Scripted):
        def chat_json(self, messages, schema, **kw):
            seen.setdefault("system", messages[0]["content"])
            return super().chat_json(messages, schema, **kw)

    done = {"thought": "nothing to do", "tool": "final_answer", "args": {"answer": "ok", "result_ids": []}}
    answer("anything", catalog, Peek(done), workbook=WorkbookTools([(WID, "quotation.xlsx", folder / "ir.db")]))
    assert all(name in seen["system"] for name in NAMES) and "quotation.xlsx (id 0123456789ab)" in seen["system"]
    seen.clear()
    answer("anything", catalog, Peek(dict(done)))
    assert "sandbox_edit" not in seen["system"]


def test_without_the_environment_the_tools_say_so(catalog):
    tb = Toolbox(catalog)
    try:
        assert "not available" in tb.dispatch("read_range", {"range": "Quote!A1"})["error"]
    finally:
        tb.close()


def test_what_the_model_reads_has_no_rows_but_the_result_keeps_them(folder, catalog):
    tb = Toolbox(catalog, workbook=WorkbookTools([(WID, "quotation.xlsx", folder / "ir.db")]))
    try:
        out = tb.dispatch("read_range", {"range": "Inputs!A1:B9"})
        assert "rows" not in out and "grid" in out and out["result_id"] == "v1"
        assert tb.results["v1"]["rows"] and tb.results["v1"]["sources"][0]["sheet"] == "Inputs"
    finally:
        tb.close()


def test_a_row_the_sql_table_leaves_out_is_pointed_to_on_the_sheet(folder, catalog):
    tb = Toolbox(catalog, workbook=WorkbookTools([(WID, "quotation.xlsx", folder / "ir.db")]))
    try:
        # the total row is kept out of the SQL table: the first hint says where it is and how to read its figure
        r = tb.run_sql("SELECT product, margin FROM t_quote__t1 WHERE product LIKE '%Total%' OR product = 'total'")
        assert r["row_count"] == 0 and len(r["hints"]) == 3  # said once, before the two lists of values
        assert '"Total" (Quote!A22)' in r["hints"][0] and 'find_cells {"query": "Total Margin"}' in r["hints"][0]
        found = tb.dispatch("find_cells", {"query": "Total Margin"})
        assert [c["cell"] for c in found["cells"]] == ["Quote!J22"]
        # a label the table does hold, written in another case, is not "left out": the values are the only hint
        r = tb.run_sql("SELECT product FROM t_quote__t1 WHERE product = 'cover plate'")
        assert len(r["hints"]) == 1 and r["hints"][0].startswith("no rows matched")
        # nor are words no row of the sheet has
        assert len(tb.run_sql("SELECT product FROM t_quote__t1 WHERE product LIKE '%zebra%'")["hints"]) == 1
    finally:
        tb.close()
    # without the workbook tools there is nothing to read the row with, so nothing is said about it
    tb = Toolbox(catalog)
    try:
        r = tb.run_sql("SELECT product, margin FROM t_quote__t1 WHERE product LIKE '%Total%'")
        assert len(r["hints"]) == 1 and r["hints"][0].startswith("no rows matched")
    finally:
        tb.close()


def test_arithmetic_on_quoted_figures_is_done_again():
    from sheetir.understand import ungrounded_numbers
    cell = ['{"cell": "FC39", "value": 9043, "formula": "=SUM(EY39:FB39)+1", "reads": [1777, 1914, 2890, 2461]}']
    ok = "The four quarters (1,777, 1,914, 2,890 and 2,461) sum to 9,042; one more is added, giving 9,043."
    assert ungrounded_numbers(ok, cell, derived=True) == []
    assert ungrounded_numbers(ok, cell) == ["9,042"]  # the plain check, which the one-shot answers use
    assert ungrounded_numbers(ok.replace("9,042", "9,052"), cell, derived=True) == ["9,052"]  # does not add up
    rows = ["rows: [[581914, 83730, 329, 10]]"]
    assert ungrounded_numbers("Sales rose from 83,730 to 581,914, by 498,184.", rows, derived=True) == []
    assert ungrounded_numbers("329 x 10 = 3,290", rows, derived=True) == []
    assert ungrounded_numbers("83,730 is 14.4% of 581,914.", rows, derived=True) == []
    assert ungrounded_numbers("83,730 is 15.4% of 581,914.", rows, derived=True) == ["15.4%"]
    assert ungrounded_numbers("Sales were 83,730 and profit 7,120.", rows, derived=True) == ["7,120"]


def test_result_ids_are_taken_out_of_the_answer():
    from sheetir.agent.loop import _without_ids

    class Kept:
        results = {"x1": {}, "v2": {}, "r3": {}}
        charts = {"c1": {}}

    assert _without_ids("F10 changes to 48,000,000 (result x1).", Kept) == "F10 changes to 48,000,000."
    assert _without_ids("Both agree (v2, r3), see cell (X1).", Kept) == "Both agree, see cell (X1)."
    assert _without_ids("Scenario S3 (proposal C2) is pending.", Kept) == "Scenario S3 (proposal C2) is pending."
    assert _without_ids("Floor area (m2) of 120", Kept) == "Floor area (m2) of 120"  # not an id of this answer
    assert _without_ids("變動如下（結果 x1）。", Kept) == "變動如下。"
    # named in a sentence: the name stays, the id goes
    assert _without_ids("This change is recorded in sandbox scenario x1.", Kept) == \
        "This change is recorded in the sandbox."
    assert _without_ids("This is based on scenario x1.", Kept) == "This is based on the sandbox."
    assert _without_ids("The total is in result r3 and the view v2 shows the formula.", Kept) == \
        "The total is in the result and the view shows the formula."
    assert _without_ids("Scenario S3 keeps the old rate; cell X1 holds 5.", Kept) == \
        "Scenario S3 keeps the old rate; cell X1 holds 5."
