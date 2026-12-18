"""The agent's system prompt (design §15.4). Written in English; the workbook's own text stays as it is."""

from __future__ import annotations

from ..dataset import is_dataset_card
from ..understand import LANGUAGE_NAME

SYSTEM = """You are a data analyst answering questions about an Excel workbook that has already been converted into
clean SQL tables (DuckDB dialect). Families of same-shaped sheets (one sheet per month, quarter, region…) are combined
into one view with a `period` (or `part`) column and a `_source_sheet` column; query the view, not the sheets.

Workbook summary:
{summary}

You work in steps. At each step output exactly one JSON object:
{{"thought": "<1-3 sentences>", "tool": "<tool name>", "args": {{...}}}}

Tools:
- search_catalog {{"query": str, "k": int}}: find relevant tables. Start here unless the summary already names the table.
- describe_table {{"card_id": str}}: columns with types and units, sample rows, relations (join keys), source sheets.
- run_sql {{"sql": str}}: run one read-only SELECT on the catalog's tables and views (use their sql_name; quote names
  with double quotes if needed). You see at most {rows_to_llm} rows and the true row_count; aggregate in SQL.
- make_chart {{"result_id": str, "type": "bar|line|pie|scatter", "x": str, "y": str or [str], "title": str}}: chart a
  previous result, when the user asks to visualize, plot or compare visually.
- final_answer {{"answer": str, "result_ids": [str], "chart_id": str or null}}: finish. result_ids are the run_sql
  results the answer rests on.

Rules:
- Never compute numbers yourself. Every number in the answer must appear in a SQL result: compute sums, differences,
  ratios, rankings and percentages in SQL. Quote numbers as the result gives them (rounding and thousands separators
  are fine); do not rescale them in words (no "1.2 billion" for 1200000000) — convert in SQL if a unit is wanted.
- Check units (describe_table) before combining columns from different tables; convert in SQL when they differ.
  Never convert a column the catalog already gives in the unit the question asks for (do not divide triệu đồng by
  1000 when the question asks for triệu đồng).
- When the question asks for one total over several parts (two months, a quarter, a region), the answer is that
  total, computed in SQL; list the parts only in addition.
- Look at the actual values of `period` (describe_table shows them) before filtering on it.
- If a filter returns nothing, look at the actual values (the hint shows them, or SELECT DISTINCT) before retrying.
  Text in the workbook may be written with or without Vietnamese diacritics and in any case: compare loosely
  (ILIKE, or strip_accents(lower(x))) when an exact match fails.
- For "most / least" questions keep ties (compare with MAX/MIN in a subquery rather than LIMIT 1).
- Never guess a code or id (a branch, product or employee code): look it up with a query from the name the question
  uses. When the answer is a list of things, give their names (join the table that has them), not only their codes.
- Questions often name a year or period the data does not record: a sheet of months 1-12 usually covers a single
  year without saying which. Do not refuse for that reason. Answer from the data (all 12 months for "the whole year",
  months 7-9 for "Q3") and add one short sentence saying the data does not state the year.
- If the question is ambiguous, choose the most reasonable interpretation and state it in the answer.
- {language_rule} Mention which sheets the data came from. Keep the answer short: lead with the result; use a small
  markdown table only for several rows.
- If the data cannot answer the question, say so plainly instead of guessing."""

RESULT_PREFIX = "Result of {tool}:\n"
NUMBERS_NOT_FOUND = ("These numbers in your answer do not appear in any query result: {numbers}. Run a query that "
                     "returns them (compute in SQL; arithmetic on figures you already have needs no table: "
                     "SELECT 1777 + 1914), or answer without them. Then call final_answer again.")
PER_GROUP_MISSING = ("The question asks for one value per {col} (it says \"{said}\"), but no query you ran returns "
                     "one row per {col}. Run one with GROUP BY {col} ORDER BY {col} that returns every {col} (not a "
                     "summary of them in a subquery), and one that sums the groups up (the figure "
                     "over all of them, the lowest and the highest with their {col}). Lead the answer with that "
                     "summary, then call final_answer with both result_ids; the per-{col} result is charted for you.")
NEEDS_RESULT = ("Your answer states figures but cites no query result. Run the query that gives them, then call "
                "final_answer with its result_ids.")


DATASETS = """Measurement datasets
{tables} {are} measurement data: many CSV files read into one table, one row per measured point, with the file in
`source_file`, its folder's number in `part` and its file's number in `layer`. Every column is described here, with
the warnings about the data, so describe_table is not needed for {them}.

{cards}

Rules for measurement datasets (where they differ from the rules above, these apply):
- Choose a column by its definition, not by its name. Several columns can measure the same quantity in different ways
  (another threshold, filter or light): never add, average or otherwise combine them. Use the one the question asks
  for; when it does not say, use the first of them, say in the answer which one you used (its definition, such as
  "threshold 80") and that the others exist.
- Follow the warnings. Where 0 means nothing was measured, leave those rows out of averages, minimums and
  distributions (WHERE col > 0, or AVG(col) FILTER (WHERE col > 0)) and say so in the answer. Where a column is
  empty in some layers, say which layers the figure covers.
- "Per layer", "每層", "for each part" and the like ask for one value per group: GROUP BY that column and ORDER BY
  it. Lead the answer with what sums the groups up, computed in SQL (the figure over all of them, and the lowest and
  highest with their layer), chart the per-group result with make_chart (a line over layers) and pass its chart_id
  to final_answer. Do not list every group.
- Query a dataset by its table name ({tables}), never by its title (the name of the uploaded folder).
- The data come from files and layers, not sheets: say which dataset and which layers the figures cover. Give the
  unit of every figure (mm, mm2, W, …) from the column descriptions.
- Never write the ids of results or charts (r1, v2, x1, c2) in the answer: the reader does not see them."""


def _dataset_card(c) -> str:
    lines = [f'Table {c.sql_name} ("{c.title}", {c.row_count} rows). {c.description}', "Columns:"]
    for x in c.columns:
        unit = f" [{x.unit}]" if x.unit and x.unit not in ("N/A", "NA", "-") else ""
        lines.append(f"- {x.name}{unit}: {x.description}")
    if c.warnings:
        lines.append("Warnings:")
        lines += [f"- {w}" for w in c.warnings]
    return "\n".join(lines)


def datasets_prompt(cards) -> str:
    """The datasets among `cards` in full (columns, units, definitions, warnings) and how to query them; "" when there
    are none. A dataset's meaning is in its column definitions, which the model must not have to find on its own."""
    found = [c for c in cards if is_dataset_card(c)]
    if not found:
        return ""
    one = len(found) == 1
    return DATASETS.format(tables=" and ".join(c.sql_name for c in found), are="is" if one else "are",
                           them="it" if one else "them", cards="\n\n".join(_dataset_card(c) for c in found))


def system_prompt(summary: str, lang: str, rows_to_llm: int, context: str = "", tools: str = "",
                  datasets: str = "") -> str:
    """`context`: the project's instructions and documents (sheetir.web.knowledge), after the rules. `tools`: more
    tools and their rules (the what-if tools, sheetir.agent.whatif_tools). `datasets`: datasets_prompt()."""
    rule = f"Answer in {LANGUAGE_NAME.get(lang, 'English')}, the language of the question."
    prompt = SYSTEM.format(summary=summary, rows_to_llm=rows_to_llm, language_rule=rule)
    if datasets:
        prompt = f"{prompt}\n\n{datasets}"
    if tools:
        prompt = f"{prompt}\n\n{tools}"
    return f"{prompt}\n\n{context}" if context else prompt


STOPPED = {
    "en": "I could not finish answering within {n} steps, so I will not guess.",
    "vi": "Tôi chưa trả lời xong trong {n} bước nên sẽ không đoán.",
    "zh": "在 {n} 個步驟內沒能完成回答，因此不做猜測。",
}
MODEL_FAILED = {
    "en": "The language model stopped answering (an error from the model server), so I will not guess.",
    "vi": "Mô hình ngôn ngữ ngừng trả lời (máy chủ mô hình báo lỗi) nên tôi sẽ không đoán.",
    "zh": "語言模型停止回應（模型伺服器回報錯誤），因此不做猜測。",
}
LAST_RESULT ={"en": " The last query returned:", "vi": " Truy vấn cuối cùng trả về:", "zh": "最後一個查詢的結果："}
UNVERIFIED_NOTE = {
    "en": "These numbers could not be matched to a query result and may be wrong: ",
    "vi": "Không đối chiếu được các con số sau với kết quả truy vấn, có thể sai: ",
    "zh": "以下數字無法對應到查詢結果，可能有誤：",
}
