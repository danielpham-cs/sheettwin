"""The query agent (sheetir/agent): SQL guard, tools and hints, the loop's checks, provenance."""

import json

import pytest

from eval.generator.base_data import make_world
from eval.generator.perturb import write_workbook
from sheetir.agent.loop import answer
from sheetir.agent.protocol import AgentAction
from sheetir.agent.provenance import _filter_values
from sheetir.agent.sql_guard import SQLRejected, check_sql
from sheetir.agent.tools import Toolbox
from sheetir.build import build_ir
from sheetir.catalog.store import build_catalog
from sheetir.config import Settings
from sheetir.llm import LLMError


@pytest.fixture(scope="module")
def cat(tmp_path_factory):
    d = tmp_path_factory.mktemp("agent")
    world = make_world(5)
    write_workbook(world, d / "w.xlsx", {"split_period", "total_rows", "unit_shift"}, 5)
    build_ir(d / "w.xlsx", d / "ir.db", verify=False)
    h = build_catalog(d / "ir.db", d)
    h.world = world
    return h


@pytest.mark.parametrize("sql", [
    "DROP TABLE t", "SELECT 1; SELECT 2", "SELECT * FROM read_csv('x.csv')", "SELECT * FROM 'x.csv'",
    "SELECT * FROM unknown_table", "COPY t TO 'x'", "SELECT * FROM glob('*')", "SELECT getenv('HOME')",
    "ATTACH 'x.db'", "SELECT * FROM main.t_a", "INSTALL httpfs",
])
def test_guard_rejects(sql):
    with pytest.raises(SQLRejected):
        check_sql(sql, {"t_a"})


def test_guard_accepts_ctes_unions_and_joins():
    sql = "WITH x AS (SELECT * FROM t_a) SELECT * FROM x JOIN v_b ON x.k = v_b.k UNION ALL SELECT * FROM t_a"
    assert sorted(check_sql(sql, {"t_a", "v_b"})) == ["t_a", "v_b"]


def test_run_sql_keeps_results_and_counts_rows(cat):
    tb = Toolbox(cat, Settings(agent={"max_rows_to_llm": 3, "max_rows_return": 5}))
    try:
        r = tb.run_sql("SELECT * FROM v_fam_dt")
        assert r["result_id"] == "r1" and len(r["rows"]) == 3 and r["truncated"]
        assert r["row_count"] == 12 * len(cat.world.branches)
        assert len(tb.results["r1"]["rows"]) == 5
        assert tb.run_sql("SELECT nope FROM v_fam_dt")["columns"]["v_fam_dt"][0] == "period"
        assert "unknown table" in tb.run_sql("SELECT * FROM t_secret")["error"]
    finally:
        tb.close()


def test_empty_filter_hint_shows_real_values(cat):
    tb = Toolbox(cat)
    try:
        r = tb.run_sql("SELECT * FROM t_chinhanh__t1 WHERE mien = 'Mien Bac'")
        assert r["row_count"] == 0 and "Bắc" in r["hints"][0]
    finally:
        tb.close()


def test_make_chart_checks_columns(cat):
    tb = Toolbox(cat)
    try:
        tb.run_sql("SELECT period, SUM(doanh_thu) AS dt FROM v_fam_dt GROUP BY period ORDER BY period")
        assert "error" in tb.make_chart("r1", "bar", "period", "nope")
        assert "error" in tb.make_chart("r1", "bar", "dt", "period")  # y must be numeric
        c = tb.make_chart("r1", "line", "period", "dt", "Doanh thu")
        assert c == {"chart_id": "c1", "points": 12} and tb.charts["c1"]["type"] == "line"
    finally:
        tb.close()


def test_provenance_filters_family_members():
    assert _filter_values("SELECT * FROM v WHERE period IN ('01', '02') AND x = 1") == {"01", "02"}
    assert _filter_values("SELECT * FROM v WHERE _source_sheet = 'DT_T3'") == {"DT_T3"}
    assert _filter_values("SELECT * FROM v WHERE period >= '03'") is None
    assert _filter_values("SELECT * FROM v") is None


class ScriptedAgent:
    """A model that returns a fixed sequence of actions (dicts) from chat_json."""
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


def test_loop_answers_from_a_query_with_provenance(cat):
    month1 = round(sum(r["doanh_thu"] for r in cat.world.revenue[1]), 1)
    jan = next(v for t, v in cat.families[0].member_values.items() if cat.tables[t].spec.sheet == "DT_T1")
    llm = ScriptedAgent(
        {"thought": "find", "tool": "search_catalog", "args": {"query": "doanh thu"}},
        {"thought": "sum", "tool": "run_sql",
         "args": {"sql": f"SELECT ROUND(SUM(doanh_thu), 1) AS t FROM v_fam_dt WHERE period = '{jan}'"}},
        {"thought": "done", "tool": "final_answer",
         "args": {"answer": f"Tổng doanh thu tháng 1 là {month1} triệu đồng.", "result_ids": ["r1"]}})
    steps = []
    r = answer("Tổng doanh thu tháng 1?", cat, llm, on_step=steps.append)
    assert r.grounded and r.stopped is None and r.lang == "vi"
    assert [s.tool for s in r.steps] == ["search_catalog", "run_sql", "final_answer"] and len(steps) == 3
    assert [p["sheet"] for p in r.provenance] == ["DT_T1"]
    assert r.results[0]["rows"] == [[month1]]


def test_loop_sends_back_numbers_no_query_returned(cat):
    llm = ScriptedAgent(
        {"thought": "guess", "tool": "final_answer", "args": {"answer": "It is 123456.7.", "result_ids": []}},
        {"thought": "query", "tool": "run_sql", "args": {"sql": "SELECT COUNT(*) AS n FROM t_chinhanh__t1"}},
        {"thought": "done", "tool": "final_answer",
         "args": {"answer": f"There are {len(cat.world.branches)} branches.", "result_ids": ["r1"]}})
    r = answer("How many branches are there?", cat, llm)
    assert "123456.7" in llm.seen[1] and r.grounded and str(len(cat.world.branches)) in r.answer


def test_loop_flags_numbers_it_cannot_ground(cat):
    llm = ScriptedAgent(
        {"thought": "guess", "tool": "final_answer", "args": {"answer": "About 999999.", "result_ids": []}},
        {"thought": "again", "tool": "final_answer", "args": {"answer": "Still 999999.", "result_ids": []}})
    r = answer("How much revenue?", cat, llm)
    assert not r.grounded and r.ungrounded == ["999999"] and "may be wrong" in r.answer


def test_loop_stops_honestly_at_max_steps(cat):
    llm = ScriptedAgent(*[{"thought": "look", "tool": "run_sql", "args": {"sql": "SELECT COUNT(*) AS n FROM v_fam_dt"}}] * 3)
    r = answer("How many rows?", cat, llm, Settings(agent={"max_steps": 2}))
    assert r.stopped == "max_steps" and "| n |" in r.answer and r.grounded


def test_unit_mismatch_hint(cat, tmp_path):
    # a join of two money columns in different units gets a warning
    tb = Toolbox(cat)
    try:
        card = cat.card("fam_dt")
        assert {c.unit for c in card.columns if c.name == "doanh_thu"} == {"trieu_vnd"}
        r = tb.run_sql("SELECT d.ma_cn, SUM(d.doanh_thu) FROM v_fam_dt d JOIN t_chinhanh__t1 c ON d.ma_cn = c.ma_cn "
                       "GROUP BY d.ma_cn")
        assert "hints" not in r  # one unit only
    finally:
        tb.close()
    json.dumps(r)  # results are JSON-able


def test_or_without_parentheses_gets_a_hint(cat):
    tb = Toolbox(cat)
    try:
        r = tb.run_sql("SELECT COUNT(*) FROM t_chinhanh__t1 WHERE mien = 'Bắc' OR mien = 'Nam' AND ma_cn = 'x'")
        assert any("parentheses" in h for h in r.get("hints", []))
        r = tb.run_sql("SELECT COUNT(*) FROM t_chinhanh__t1 WHERE (mien = 'Bắc' OR mien = 'Nam') AND ma_cn <> 'x'")
        assert not any("parentheses" in h for h in r.get("hints", []))
    finally:
        tb.close()


# ---- measurement datasets: the model sees every column's definition and the rules for such data ------------------------

def _measurements(tmp_path):
    from sheetir import dataset, dictionary
    src = tmp_path / "src" / "X4" / "part01"
    src.mkdir(parents=True)
    for layer in (1, 2, 3):
        rows = [f"1,{0 if i == 0 else 0.2 + 0.01 * i + 0.001 * layer:g},{0 if i == 0 else 0.18 + 0.01 * i:g}"
                for i in range(8)]
        (src / f"L{layer:04d}.csv").write_text("\n".join(rows) + "\n")
    res = dataset.import_folder(tmp_path / "data", src.parent)
    folder = tmp_path / "data" / res["id"]
    dictionary.apply(folder, [
        {"index": 1, "label": "Part number", "unit": "N/A", "definition": "Same as scanning order", "page": 12},
        {"index": 2, "label": "Melt pool length", "unit": "mm", "definition": "Major axis, threshold 80", "page": 12},
        {"index": 3, "label": "Melt pool length", "unit": "mm", "definition": "Major axis, threshold 100", "page": 12}],
        "spec.pdf")
    from sheetir.catalog.store import CatalogHandle
    return CatalogHandle.open(folder)


def test_a_dataset_is_described_in_full_in_the_prompt(tmp_path):
    from sheetir.agent.prompts import datasets_prompt
    h = _measurements(tmp_path)
    text = datasets_prompt(h.cards)
    assert "c02_melt_pool_length_t80 [mm]: Melt pool length: Major axis, threshold 80" in text
    assert "c03_melt_pool_length_t100" in text and "0 means nothing was measured" in text  # the warning
    assert "never add, average or otherwise combine them" in text and "GROUP BY" in text
    assert datasets_prompt([]) == ""


def test_the_agent_gets_the_dataset_rules_and_a_title_finds_the_table(tmp_path):
    h = _measurements(tmp_path)
    class Recording(ScriptedAgent):
        def chat_json(self, messages, schema, **kw):
            self.system = messages[0]["content"]
            return super().chat_json(messages, schema, **kw)

    llm = Recording(
        {"thought": "", "tool": "describe_table", "args": {"card_id": h.cards[0].title}},
        {"thought": "", "tool": "run_sql", "args": {"sql": "SELECT layer, AVG(c02_melt_pool_length_t80) FILTER "
         "(WHERE c02_melt_pool_length_t80 > 0) AS avg_len FROM measurements GROUP BY layer ORDER BY layer"}},
        {"thought": "", "tool": "final_answer", "args": {"answer": "第 1 到 3 層。", "result_ids": ["r1"]}})
    r = answer("每層平均熔池長度是多少？", h, llm, lang="zh")
    assert "Measurement datasets" in llm.system
    assert "error" not in r.steps[0].result  # "part01" is the dataset's title, not its card id
    m = r.method[0]
    assert [c["name"] for c in m["columns"]][:2] == ["layer", "c02_melt_pool_length_t80"]
    col = m["columns"][1]
    assert (col["label"], col["unit"], col["definition"]) == ("Melt pool length", "mm", "Major axis, threshold 80")
    assert m["filters"] == ["c02_melt_pool_length_t80 > 0"] and m["group_by"] == ["layer"]


def test_method_reads_where_filter_and_grouping(cat):
    from sheetir.agent.method import method
    m = method(cat, "SELECT period, SUM(doanh_thu) AS s FROM v_fam_dt WHERE period IN ('T1', 'T2') AND doanh_thu > 0 "
                    "GROUP BY period HAVING SUM(doanh_thu) > 10", ["v_fam_dt"])
    assert m["filters"] == ["period IN ('T1', 'T2')", "doanh_thu > 0", "SUM(doanh_thu) > 10"]
    assert m["group_by"] == ["period"] and m["measures"] == ["SUM(doanh_thu) AS s"]
    assert method(cat, "not sql at all ((", []) is None


def test_a_per_layer_question_answered_with_one_figure_goes_back_once_and_the_layers_are_charted(tmp_path):
    h = _measurements(tmp_path)
    overall = "SELECT ROUND(AVG(c02_melt_pool_length_t80), 4) AS v FROM measurements WHERE c02_melt_pool_length_t80 > 0"
    per_layer = ("SELECT layer, ROUND(AVG(c02_melt_pool_length_t80), 4) AS avg_len FROM measurements "
                 "WHERE c02_melt_pool_length_t80 > 0 GROUP BY layer ORDER BY layer")
    con = h.connect()
    v = con.execute(overall).fetchone()[0]
    con.close()
    llm = ScriptedAgent(
        {"thought": "", "tool": "run_sql", "args": {"sql": overall}},
        {"thought": "", "tool": "final_answer", "args": {"answer": f"平均 {v} mm。", "result_ids": ["r1"]}},
        {"thought": "", "tool": "run_sql", "args": {"sql": per_layer}},
        {"thought": "", "tool": "final_answer", "args": {"answer": f"整體平均 {v} mm。", "result_ids": ["r1", "r2"]}})
    r = answer("每層平均熔池長度是多少？", h, llm, lang="zh")
    sent_back = r.steps[1].result["error"]
    assert "GROUP BY layer" in sent_back and "每層" in sent_back
    assert r.stopped is None and r.grounded
    assert r.chart and r.chart["type"] == "line" and r.chart["x"] == "layer" and r.chart["y"] == ["avg_len"]
    assert [d["layer"] for d in r.chart["data"]] == [1, 2, 3]


def test_a_question_over_all_layers_is_not_sent_back(tmp_path):
    h = _measurements(tmp_path)
    sql = "SELECT ROUND(AVG(c02_melt_pool_length_t80), 4) AS v FROM measurements WHERE c02_melt_pool_length_t80 > 0"
    con = h.connect()
    v = con.execute(sql).fetchone()[0]
    con.close()
    llm = ScriptedAgent({"thought": "", "tool": "run_sql", "args": {"sql": sql}},
                        {"thought": "", "tool": "final_answer", "args": {"answer": f"平均 {v} mm。", "result_ids": ["r1"]}})
    r = answer("平均熔池長度是多少？", h, llm, lang="zh")
    assert [s.tool for s in r.steps] == ["run_sql", "final_answer"] and r.chart is None


def test_a_fix_of_the_numbers_does_not_use_up_the_send_back_for_the_grouping(tmp_path):
    """As qwen3 did: an unchecked number first (sent back), then the same one figure over every layer (sent back for
    the grouping, which is a problem of its own), then the per-layer query."""
    h = _measurements(tmp_path)
    overall = "SELECT ROUND(AVG(c02_melt_pool_length_t80), 4) AS v FROM measurements WHERE c02_melt_pool_length_t80 > 0"
    per_layer = ("SELECT layer, ROUND(AVG(c02_melt_pool_length_t80), 4) AS avg_len FROM measurements "
                 "WHERE c02_melt_pool_length_t80 > 0 GROUP BY layer ORDER BY layer")
    con = h.connect()
    v = con.execute(overall).fetchone()[0]
    con.close()
    llm = ScriptedAgent(
        {"thought": "", "tool": "run_sql", "args": {"sql": overall}},
        {"thought": "", "tool": "final_answer", "args": {"answer": f"平均 {v} mm，共 98765 列。", "result_ids": ["r1"]}},
        {"thought": "", "tool": "final_answer", "args": {"answer": f"平均 {v} mm，共 {h.cards[0].row_count} 列。",
                                                          "result_ids": ["r1"]}},
        {"thought": "", "tool": "run_sql", "args": {"sql": per_layer}},
        {"thought": "", "tool": "final_answer", "args": {"answer": f"整體平均 {v} mm。", "result_ids": ["r1", "r2"]}})
    r = answer("每層平均熔池長度是多少？", h, llm, lang="zh")
    errors = [s.result.get("error", "") for s in r.steps if s.tool == "final_answer"]
    assert "98765" in errors[0] and "GROUP BY layer" in errors[1] and errors[2] == ""
    assert r.chart and r.chart["x"] == "layer" and r.grounded  # the dataset's row count is SheetIR's, so it is checked
    assert [m["group_by"] for m in r.method] == [[], ["layer"]]  # computed two ways: both said


def test_a_summary_over_a_per_layer_result_reads_as_it_and_is_said_once(tmp_path):
    from sheetir.agent.loop import _methods
    h = _measurements(tmp_path)
    inner = ("SELECT layer, AVG(c02_melt_pool_length_t80) AS a FROM measurements WHERE c02_melt_pool_length_t80 > 0 "
             "GROUP BY layer")
    used = [{"sql": f"SELECT AVG(a) FROM ({inner}) t", "tables": ["measurements"], "dataset": True},
            {"sql": inner + " ORDER BY layer", "tables": ["measurements"], "dataset": True}]
    assert len(_methods(h, used)) == 1


def test_when_the_model_stops_a_grouped_result_is_still_charted(tmp_path):
    h = _measurements(tmp_path)
    per_layer = ("SELECT layer, AVG(c02_melt_pool_length_t80) AS avg_len FROM measurements "
                 "WHERE c02_melt_pool_length_t80 > 0 GROUP BY layer ORDER BY layer")
    r = answer("每層平均熔池長度是多少？", h, ScriptedAgent({"thought": "", "tool": "run_sql", "args": {"sql": per_layer}}),
               lang="zh")  # the next call raises LLMError: the model server stopped answering
    assert r.stopped == "llm_error" and r.chart and r.chart["x"] == "layer"
    first = r.answer.split("| 1 | ")[1].split(" |")[0]
    assert first.startswith("0.2") and len(first) <= 8  # six significant digits, not 0.27968010295126940


def test_a_chart_of_a_dataset_names_its_lowest_and_highest_point(tmp_path):
    h = _measurements(tmp_path)
    tb = Toolbox(h)
    try:
        tb.run_sql("SELECT layer, AVG(c02_melt_pool_length_t80) AS a FROM measurements GROUP BY layer ORDER BY layer")
        c = tb.charts[tb.make_chart("r1", "line", "layer", "a", "")["chart_id"]]
        ys = [d["a"] for d in c["data"]]
        assert c["dataset"] and c["extremes"]["low"]["y"] == min(ys) and c["extremes"]["high"]["y"] == max(ys)
        assert c["extremes"]["high"]["x"] == c["data"][ys.index(max(ys))]["layer"]
    finally:
        tb.close()


def test_a_workbook_answer_is_as_it_was_before_datasets(cat):
    """What datasets get (a chart the model did not make, how it was computed, extremes, more rows, a table found by
    its title) must not change the answers about workbooks."""
    tb = Toolbox(cat, Settings(agent={"max_rows_return": 5}))
    try:
        tb.run_sql("SELECT period, SUM(doanh_thu) AS dt FROM v_fam_dt GROUP BY period ORDER BY period")
        assert len(tb.results["r1"]["rows"]) == 5 and tb.results["r1"]["dataset"] is False  # the setting, not 1000
        c = tb.charts[tb.make_chart("r1", "line", "period", "dt", "")["chart_id"]]
        assert "extremes" not in c and "dataset" not in c
        assert "error" in tb.describe_table(cat.cards[0].title)  # a title finds only a dataset's card
    finally:
        tb.close()
    sql = "SELECT period, SUM(doanh_thu) AS dt FROM v_fam_dt GROUP BY period ORDER BY period"
    r = answer("Doanh thu theo tháng?", cat, ScriptedAgent(
        {"thought": "", "tool": "run_sql", "args": {"sql": sql}},
        {"thought": "", "tool": "final_answer", "args": {"answer": "Xem bảng.", "result_ids": ["r1"]}}))
    assert r.chart is None and r.method == []


# ---- sources of an answer about a dataset: the rows the query read ---------------------------------------------------

@pytest.mark.parametrize("where, scope", [
    ("c02 > 0", {"filters": ["c02:gt:0"], "complete": True}),
    ("layer BETWEEN 1 AND 50 AND part = 1 AND c02 > 0", {"layer_min": 1, "layer_max": 50, "part": 1}),
    ("layer IN (7, 9) AND 0 < c03", {"layers": [7, 9], "filters": ["c03:gt:0"]}),
    ("layer > 6.5 AND layer < 10 AND c02 >= -0.5", {"layer_min": 7, "layer_max": 9, "filters": ["c02:ge:-0.5"]}),
    ("source_file = 'part01/L0001.csv'", {"file": "part01/L0001.csv", "complete": True}),
    ("layer = 7 OR c02 > 1", {"layers": None, "filters": [], "complete": False}),  # an OR: nothing claimed
    ("layer = 7 AND c02 > c03", {"layers": [7], "filters": [], "complete": False}),  # two columns: left out
])
def test_dataset_scope_reads_the_rows_a_query_kept(where, scope):
    from sheetir.agent.provenance import dataset_scope
    got = dataset_scope(f"SELECT AVG(c02) FROM measurements WHERE {where}", {"c02", "c03"})
    assert {k: got[k] for k in scope} == scope


def test_the_filter_of_an_aggregate_counts_and_having_does_not():
    from sheetir.agent.provenance import dataset_scope
    got = dataset_scope("SELECT layer, AVG(c02) FILTER (WHERE c02 > 0) FROM measurements GROUP BY layer "
                        "HAVING AVG(c02) > 1", {"c02"})
    assert got["filters"] == ["c02:gt:0"] and got["complete"]


def test_an_answer_about_a_dataset_cites_the_rows_it_read(tmp_path):
    h = _measurements(tmp_path)
    sql = ("SELECT AVG(c02_melt_pool_length_t80) AS a FROM measurements WHERE layer = 2 "
           "AND c02_melt_pool_length_t80 > 0")
    con = h.connect()
    v = con.execute(sql).fetchone()[0]
    con.close()
    r = answer("第 2 層平均熔池長度？", h, ScriptedAgent(
        {"thought": "", "tool": "run_sql", "args": {"sql": sql}},
        {"thought": "", "tool": "final_answer", "args": {"answer": f"{v:.4f} mm", "result_ids": ["r1"]}}), lang="zh")
    (src,) = r.provenance
    assert src["dataset"]["layers"] == [2] and src["dataset"]["filters"] == ["c02_melt_pool_length_t80:gt:0"]
    assert src["range"] == "layer 2 · c02_melt_pool_length_t80 > 0" and src["card_id"] == "dataset"


def test_a_summary_of_the_layers_is_not_the_per_layer_answer(tmp_path):
    """qwen3 once answered "per layer" with AVG over a grouped subquery: one row, no layer to chart. It goes back."""
    h = _measurements(tmp_path)
    summary = ("WITH l AS (SELECT layer, AVG(c02_melt_pool_length_t80) AS a FROM measurements "
               "WHERE c02_melt_pool_length_t80 > 0 GROUP BY layer) SELECT ROUND(AVG(a), 4) AS v FROM l")
    per_layer = ("SELECT layer, AVG(c02_melt_pool_length_t80) AS a FROM measurements WHERE c02_melt_pool_length_t80 > 0 "
                 "GROUP BY layer ORDER BY layer")
    con = h.connect()
    v = con.execute(summary).fetchone()[0]
    con.close()
    r = answer("每層平均熔池長度是多少？", h, ScriptedAgent(
        {"thought": "", "tool": "run_sql", "args": {"sql": summary}},
        {"thought": "", "tool": "final_answer", "args": {"answer": f"平均 {v} mm", "result_ids": ["r1"]}},
        {"thought": "", "tool": "run_sql", "args": {"sql": per_layer}},
        {"thought": "", "tool": "final_answer", "args": {"answer": f"平均 {v} mm", "result_ids": ["r1", "r2"]}}),
        lang="zh")
    assert "returns every layer" in r.steps[1].result["error"] and r.chart and r.chart["x"] == "layer"


def test_the_prompt_names_the_table_to_query_and_hides_ids(tmp_path):
    from sheetir.agent.prompts import datasets_prompt
    text = datasets_prompt(_measurements(tmp_path).cards)
    assert "Query a dataset by its table name (measurements), never by its title" in text
    assert "Never write the ids of results or charts" in text


def test_a_dataset_whose_folder_has_no_number_answers_with_its_source(tmp_path):
    from sheetir import dataset
    src = tmp_path / "src" / "sensors"
    src.mkdir(parents=True)
    for name in ("sensor_A", "sensor_B", "sensor_C"):
        (src / f"{name}.csv").write_text("time,flow\n" + "".join(f"{i},{i % 3}\n" for i in range(20)))
    from sheetir.catalog.store import CatalogHandle
    h = CatalogHandle.open(tmp_path / "data" / dataset.import_folder(tmp_path / "data", src)["id"])
    flow = [c.name for c in h.cards[0].columns if "flow" in c.name][0]
    sql = f"SELECT source_file, SUM({flow}) AS s FROM measurements GROUP BY source_file ORDER BY source_file"
    r = answer("每個檔案的流量總和？", h, ScriptedAgent(
        {"thought": "", "tool": "run_sql", "args": {"sql": sql}},
        {"thought": "", "tool": "final_answer", "args": {"answer": "三個檔案都是 19。", "result_ids": ["r1"]}}), lang="zh")
    assert r.stopped is None and r.provenance and r.provenance[0]["dataset"]["part"] is None
    assert r.chart and r.chart["type"] == "bar"
