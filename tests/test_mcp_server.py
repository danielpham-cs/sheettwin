"""The MCP server's tools, called directly (the `mcp` package is only needed to serve them)."""

import filecmp

import pytest

from sheetir.build import build_ir
from sheetir.mcp_server import DESCRIPTIONS, Tools
from sheetir.sample import make_quotation

WID = "0123456789ab"


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    root = tmp_path_factory.mktemp("data")
    folder = root / WID
    folder.mkdir()
    xlsx = make_quotation(folder / "quotation.xlsx")
    build_ir(xlsx, folder / "ir.db")
    return root


def test_every_described_tool_exists(data):
    tools = Tools(data)
    assert all(callable(getattr(tools, name)) for name in DESCRIPTIONS)


def test_workbook_and_issues(data):
    tools = Tools(data)
    assert [w["id"] for w in tools.list_workbooks()["workbooks"]] == [WID]
    overview = tools.workbook_overview("quotation")  # by file name, without the extension
    assert overview["id"] == WID and overview["formula_cells"] == 108
    high = tools.list_issues(WID, severity="high")
    kinds = {i["kind"] for i in high["issues"]}
    assert {"inconsistent_formula", "hardcoded_in_formula_column"} <= kinds
    assert all(i["severity"] == "high" for i in high["issues"])


def test_trace_cell(data):
    tools = Tools(data)
    trace = tools.trace_cell("quote!j13", WID, depth=1)  # the sheet's case does not matter
    assert trace["cell"] == "Quote!J13"
    assert {"Quote!I13", "Quote!H13"} <= {x["cell"] for x in trace["trace"]}
    assert "error" in tools.trace_cell("J13", WID)
    assert "error" in tools.trace_cell("Nope!A1", WID)


def test_what_if_changes_nothing_on_disk(data, tmp_path):
    tools = Tools(data)
    before = tmp_path / "ir.db"
    before.write_bytes((data / WID / "ir.db").read_bytes())
    result = tools.what_if({"Inputs!B3": 340}, WID)
    assert result["n_changed"] > 0 and "result_id" not in result
    assert filecmp.cmp(before, data / WID / "ir.db", shallow=False)
    assert not (data / "projects").exists()  # nothing recorded in a history


def test_problems_come_back_as_errors(data):
    tools = Tools(data)
    assert "error" in tools.list_issues("nope")
    assert "error" in tools.run_sql("SELECT 1", WID)  # no catalog was built for this workbook
    assert "error" in tools.what_if({}, WID)
