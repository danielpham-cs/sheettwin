"""The agent loop (design §7.1, §7.5).

    result = answer(question, catalog, llm, settings, lang="en", on_step=callback)

Each step the model returns one AgentAction; SheetIR runs the tool and sends the result back. At final_answer SheetIR
checks the answer before returning it (§7.5): every number in it must appear in a query result (or the question), or
be plain arithmetic on numbers that do, which SheetIR does again; and an answer with figures must cite a result. A
failed check goes back to the model once; if it fails again the answer is returned with the unmatched numbers listed.
The reply language is the question's (checked, one rewrite). When the steps run out, the answer says so honestly and
shows the last query's result instead of a guess.
"""

from __future__ import annotations

import json
import re
import time
from typing import Callable

from pydantic import BaseModel

from ..config import Settings, get_settings
from ..llm import LLMError
from ..understand import LANGUAGE_NAME, question_language, text_language, ungrounded_numbers
from .prompts import (
    LAST_RESULT, MODEL_FAILED, NEEDS_RESULT, NUMBERS_NOT_FOUND, PER_GROUP_MISSING, RESULT_PREFIX, STOPPED,
    UNVERIFIED_NOTE, datasets_prompt, system_prompt,
)
from ..dataset import is_dataset_card
from .protocol import AgentAction, Step
from .method import method
from .provenance import provenance
from .tools import Toolbox, jsonable

MAX_RESULT_CHARS = 7000

# "per layer" in a question about a dataset: one value per layer is asked for, not one figure over all of them
PER_GROUP = {
    "layer": re.compile(r"每一?[個个]?層|各層|逐層|分層|per[- ]layer|each layer|every layer|by layer|layer[- ]by[- ]layer",
                        re.IGNORECASE),
    "part": re.compile(r"每一?[個个]?零件|各零件|per[- ]part|each part|every part|by part", re.IGNORECASE),
}
AUTO_CHART_MIN_ROWS = 3
AUTO_CHART_MAX_Y = 4


class AgentResult(BaseModel):
    answer: str
    lang: str
    results: list[dict]            # the run_sql results the answer rests on (rows for display)
    chart: dict | None = None
    provenance: list[dict] = []
    method: list[dict] = []        # how each result was computed, read from its SQL (method.py)
    steps: list[Step] = []
    grounded: bool = True
    ungrounded: list[str] = []
    stopped: str | None = None     # why the loop ended without a checked final answer: max_steps | llm_error
    model: str | None = None
    searches: list[list[str]] = [] # card ids each search_catalog returned
    sql_runs: list[dict] = []      # every query tried: {sql, ok, error}
    seconds: float = 0.0


def _table_md(res: dict, limit: int = 20) -> str:
    def cell(v):
        if isinstance(v, float) and res.get("dataset"):  # measurements: six significant digits, not 0.2796801029512694
            return f"{v:.6g}"
        return "" if v is None else str(v).replace("|", "\\|").replace("\n", " ")
    lines = ["| " + " | ".join(res["columns"]) + " |", "|" + "---|" * len(res["columns"])]
    lines += ["| " + " | ".join(cell(v) for v in r) + " |" for r in res["rows"][:limit]]
    return "\n".join(lines)


def _clip(obj: dict) -> str:
    text = json.dumps(jsonable(obj), ensure_ascii=False, default=str)
    return text if len(text) <= MAX_RESULT_CHARS else text[:MAX_RESULT_CHARS] + " …(cut)"


class _Answer(BaseModel):
    answer: str


def answer(question: str, catalog, llm, settings: Settings | None = None, lang: str = "en",
           on_step: Callable[[Step], None] | None = None, context: str = "", whatif=None,
           edits=None, workbook=None) -> AgentResult:
    """`context`: the project's instructions and documents, given after the rules. A number the answer takes from them
    counts as grounded, as one from the question does. `whatif`: the what-if tools (sheetir.agent.whatif_tools),
    whose results are cited like query results. `edits`: the tools to correct a dataset's values
    (sheetir.agent.dataset_tools), offered only for a dataset. `workbook`: the workbook environment
    (sheetir.agent.workbook_tools): cells, formulas, traces, the audit's issues and a sandbox; what it returns is
    cited and checked like a query result."""
    s = settings or get_settings()
    datasets = datasets_prompt(catalog.cards)
    # what the answer's numbers may come from, besides results: the question, the project's documents, and what
    # SheetIR itself says of a dataset (its row count, the share of zeros in a warning)
    asked = "\n".join(x for x in (question, context, datasets, _names(catalog, whatif, workbook)) if x)
    t_start = time.perf_counter()
    lang = question_language(question, lang)
    if workbook is not None:
        workbook.lang = lang
    tools = Toolbox(catalog, s, whatif, edits, workbook)
    messages = [{"role": "system", "content": system_prompt(catalog.summary(), lang, s.agent.max_rows_to_llm, context,
                                                            "\n\n".join(x.prompt() for x in (workbook, whatif, edits)
                                                                        if x is not None),
                                                            datasets)},
                {"role": "user", "content": f"Question: {question}"}]
    steps: list[Step] = []
    sent_back: set[str] = set()  # kinds of problem already sent back to the model
    stopped = None
    final = None
    try:
        for n in range(1, s.agent.max_steps + 1):
            t0 = time.perf_counter()
            try:
                action = llm.chat_json(messages, AgentAction, name="agent_step", thinking=s.agent.thinking,
                                       max_tokens=2048)
            except LLMError:
                stopped = "llm_error"
                break
            messages.append({"role": "assistant", "content": action.model_dump_json()})
            if action.tool == "final_answer":
                text = _without_ids(str(action.args.get("answer") or "").strip(), tools)
                rids = [r for r in (action.args.get("result_ids") or []) if r in tools.results]
                # each kind of problem goes back to the model once: a fix of the numbers must not use up the
                # chance to fix the grouping
                problems = [(k, p) for k, p in (("numbers", _check(asked, text, rids, tools)),
                                                ("per_group", _per_group(question, catalog, tools))) if p]
                kind, problem = next(((k, p) for k, p in problems if k not in sent_back), (None, None))
                if problem:
                    sent_back.add(kind)
                    result = {"error": problem}
                    steps.append(Step(n=n, thought=action.thought, tool="final_answer", args=jsonable(action.args),
                                      result=result, seconds=round(time.perf_counter() - t0, 2)))
                    if on_step:
                        on_step(steps[-1])
                    messages.append({"role": "user", "content": RESULT_PREFIX.format(tool="final_answer") + problem})
                    continue
                final = (text, rids, action.args.get("chart_id"))
                steps.append(Step(n=n, thought=action.thought, tool="final_answer", args={"result_ids": rids},
                                  result={}, seconds=round(time.perf_counter() - t0, 2)))
                if on_step:
                    on_step(steps[-1])
                break
            result = tools.dispatch(action.tool, action.args)
            display = dict(result)
            if "result_id" in result and "rows" in result:
                display["rows"] = result["rows"][:10]
            steps.append(Step(n=n, thought=action.thought, tool=action.tool, args=jsonable(action.args),
                              result=jsonable(display), seconds=round(time.perf_counter() - t0, 2)))
            if on_step:
                on_step(steps[-1])
            messages.append({"role": "user", "content": RESULT_PREFIX.format(tool=action.tool) + _clip(result)})
        else:
            stopped = "max_steps"
    finally:
        tools.close()

    if final is None:
        last = list(tools.results.values())[-1:] if tools.results else []
        key = lang if lang in STOPPED else "en"
        text = MODEL_FAILED[key] if stopped == "llm_error" else STOPPED[key].format(n=s.agent.max_steps)
        if last:
            text += LAST_RESULT.get(lang, LAST_RESULT["en"]) + "\n\n" + _table_md(last[0])
        # the model stopped, but a grouped result it ran can still be shown as a chart
        return _result(text, lang, last, _auto_chart(catalog, list(tools.results.values()), tools), catalog, steps, [],
                       stopped or "max_steps", llm, tools, t_start)

    text, rids, chart_id = final
    used = [tools.results[r] for r in rids] or list(tools.results.values())
    if text_language(text) not in (lang, "neutral"):
        try:
            text = llm.chat_json([{"role": "user", "content": f"Rewrite this answer in {LANGUAGE_NAME[lang]}. Keep "
                                   f"every number, name and table exactly as written.\n\n{text}"}], _Answer,
                                 name="rewrite_language").answer.strip() or text
        except LLMError:
            pass
    missing = _ungrounded(asked, text, tools)
    if missing:
        text += "\n\n> " + UNVERIFIED_NOTE.get(lang, UNVERIFIED_NOTE["en"]) + ", ".join(missing)
    chart = tools.charts.get(str(chart_id)) if chart_id else None
    if chart is None:
        chart = _auto_chart(catalog, used + [r for r in tools.results.values() if r not in used], tools)
    return _result(text, lang, used, chart, catalog, steps, missing, None, llm, tools, t_start)


def _names(catalog, *tools) -> str:
    """The names an answer may write that have digits in them: the workbooks' file names and their sheets
    ("NHI_113-12.ods", sheet "11312"). A name is not a figure, so its digits are not numbers to check."""
    names = {str(s.get(k)) for c in catalog.cards for s in c.sources for k in ("sheet", "workbook") if s.get(k)}
    for t in tools:
        names |= {str(b[1]) for b in getattr(t, "workbooks", None) or [] if len(b) > 1}
    return " ".join(sorted(names))


def _ungrounded(question: str, text: str, tools: Toolbox) -> list[str]:
    sources = [question] + [json.dumps(r["rows"], default=str) for r in tools.results.values()] \
        + [r["seen"] for r in tools.results.values() if r.get("seen")]
    extra = tuple(float(r["row_count"]) for r in tools.results.values())
    # plain arithmetic on figures the answer quotes from results is done again and accepted (a SUM formula explained
    # as "9,042 + 1 = 9,043"); a sum that does not add up is reported like any other number
    return ungrounded_numbers(text, sources, extra, derived=True)


_ID_WORDS = "see|from|per|in|sources?|results?|result_ids?|ids?|結果|结果|來源|来源|參見|参见|見|见"
_NAMED = "sandbox|scenarios?|results?|runs?|views?|quer(?:y|ies)"  # what the model calls a result it names by id


def _without_ids(text: str, tools: Toolbox) -> str:
    """The answer without the ids of the results it rests on: the reader does not see those. A note in brackets goes,
    "(result x1)" or "(r1, v2)"; a result named by its id in a sentence keeps its name, "in sandbox scenario x1" reads
    "in the sandbox". The history's ids stay (scenario S3, proposal C2): the user can look them up."""
    ids = [re.escape(k) for k in [*tools.results, *tools.charts] if re.fullmatch(r"[a-z]\d+", k)]
    if not ids:
        return text
    one = "`?(?:" + "|".join(ids) + ")`?"
    note = rf"[ \t]*[(（](?:(?i:{_ID_WORDS})[:：\s]*)*{one}(?:\s*(?:,|、|&|(?i:and)|和|及)\s*{one})*[)）]"
    text = re.sub(note, "", text)

    def named(m: re.Match) -> str:
        words = m.group(1).lower()
        return "the sandbox" if "sandbox" in words or m.group(2).strip("`").startswith("x") else \
            "the " + words.split()[-1]
    return re.sub(rf"(?<![\w`])(?i:the\s+)?((?:(?i:{_NAMED})\s+)+)({one})(?![\w`])", named, text)


def _methods(catalog, used: list[dict]) -> list[dict]:
    """How each result over a dataset was computed, once for results computed from the same columns, rows and grouping
    (a summary over a per-layer result reads the same as the per-layer result). A workbook's results get none."""
    out, seen = [], set()
    for r in used:
        if not r.get("dataset"):
            continue
        m = method(catalog, r["sql"], r.get("tables", [])) if r.get("sql") else None
        key = m and (tuple(sorted(c["name"] for c in m["columns"])), tuple(m["filters"]), tuple(m["group_by"]))
        if m and key not in seen:
            seen.add(key)
            out.append(m)
    return out


def _grouped_by(catalog, res: dict) -> list[str]:
    m = method(catalog, res["sql"], res.get("tables", [])) if res.get("sql") else None
    return m["group_by"] if m else []


def _per_group(question: str, catalog, tools: Toolbox) -> str | None:
    """A question about a dataset that asks for a value per layer (or part), answered without any query grouped that
    way: what to do instead. Read from the question alone, not the documents given with it."""
    if not any(is_dataset_card(c) for c in catalog.cards):
        return None
    for col, rx in PER_GROUP.items():
        said = rx.search(question)
        # the groups themselves (two rows or more), not only a figure computed from them in a subquery
        if said and not any(r.get("row_count", 0) > 1 and re.search(rf"\b{col}\b", g)
                             for r in tools.results.values() for g in _grouped_by(catalog, r)):
            return PER_GROUP_MISSING.format(col=col, said=said[0])
    return None


def _auto_chart(catalog, used: list[dict], tools: Toolbox) -> dict | None:
    """A chart of the answer's grouped result over a dataset when the model made none: x the grouping (first) column,
    y its numeric columns; a line over numbers (layers), bars over names. None when no result suits a chart."""
    for res in used:
        if not res.get("dataset"):  # only a dataset's answers get a chart the model did not make
            continue
        rows, cols = res.get("rows") or [], res.get("columns") or []
        if len(rows) < AUTO_CHART_MIN_ROWS or len(cols) < 2 or not _grouped_by(catalog, res):
            continue
        ys = [c for i, c in enumerate(cols[1:], start=1)
              if all(isinstance(r[i], (int, float)) and not isinstance(r[i], bool) for r in rows if r[i] is not None)
              and any(r[i] is not None for r in rows)][:AUTO_CHART_MAX_Y]
        if not ys:
            continue
        numeric_x = all(isinstance(r[0], (int, float)) for r in rows if r[0] is not None)
        made = tools.make_chart(res["result_id"], "line" if numeric_x else "bar", cols[0], ys, "")
        if "chart_id" in made:
            return tools.charts[made["chart_id"]]
    return None


def _check(question: str, text: str, rids: list[str], tools: Toolbox) -> str | None:
    """Why a final answer is not acceptable yet, or None. A figure that is in no query result is refused, which also
    covers an answer with figures and no query at all (§7.5: a quantitative answer must rest on a result)."""
    if not text:
        return "The answer is empty."
    missing = _ungrounded(question, text, tools)
    if missing:
        return (NEEDS_RESULT + " " if not tools.results else "") + NUMBERS_NOT_FOUND.format(numbers=", ".join(missing))
    return None


def _result(text, lang, used, chart, catalog, steps, missing, stopped, llm, tools, t_start) -> AgentResult:
    return AgentResult(
        answer=text, lang=lang,
        results=[{k: r[k] for k in ("result_id", "sql", "columns", "rows", "row_count", "truncated")} for r in used],
        chart=chart, provenance=provenance(catalog, used),
        method=_methods(catalog, used),
        steps=steps, grounded=not missing, ungrounded=missing,
        stopped=stopped, model=getattr(llm, "model", None), searches=tools.searches, sql_runs=tools.sql_runs,
        seconds=round(time.perf_counter() - t_start, 2))
