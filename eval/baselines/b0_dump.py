"""B0: the whole workbook as text in the prompt (cut to the context budget), and the question asked directly.

A server that refuses a prompt longer than the model's context (vLLM answers HTTP 400) gets the dump cut further and
sent again, so the bare model always sees as much of the workbook as it can hold. DIGITS (run_eval --b0-digits) writes
numbers with that many significant digits, as a person pasting from Excel would give them: stored at full precision, a
sheet of ratios costs about three times the tokens and may not fit the context at all.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from pydantic import BaseModel

from sheetir.llm import HTTPStatusError
from sheetir.refs import num_to_col

MAX_CHARS = 120_000  # about 40k tokens
REPLY_TOKENS = 1024  # room kept for the answer
MIN_CHARS = 4_000    # below this the workbook is not worth sending: the error is reported instead
DIGITS: int | None = None  # significant digits for numbers in the dump; None: as stored
_TOO_LONG = re.compile(r"context length|maximum model length|maximum input length|too long|input tokens|max_tokens"
                       r"|prompt is too|exceed", re.I)


def dump(ir_db: str | Path, max_chars: int = MAX_CHARS, digits: int | None = None) -> str:
    """Every sheet as 'row N: A=… | B=…' lines, with the values the file stores (formula results where stored);
    `digits` rounds numbers to that many significant digits."""
    con = sqlite3.connect(f"file:{Path(ir_db).as_posix()}?mode=ro", uri=True)
    try:
        sheets = json.loads(con.execute("SELECT value FROM meta WHERE key = 'sheets'").fetchone()[0])
        parts = []
        for s in sheets:
            rows: dict[int, list[str]] = {}
            for row, col, value, cached, formula in con.execute(
                    "SELECT row, col, value, cached, formula FROM cells WHERE sheet = ? ORDER BY row, col", (s,)):
                raw = cached if formula is not None else value
                v = "" if raw is None else json.loads(raw)
                if digits and isinstance(v, float):
                    v = float(f"{v:.{digits}g}")
                rows.setdefault(row, []).append(f"{num_to_col(col)}={v}")
            parts.append(f"## Sheet {s}\n" + "\n".join(f"row {r}: " + " | ".join(c) for r, c in sorted(rows.items())))
        text = "\n\n".join(parts)
    finally:
        con.close()
    return text if len(text) <= max_chars else text[:max_chars] + "\n… (cut: the workbook is longer than the context)"


class _Reply(BaseModel):
    answer: str


SYSTEM = ("You answer questions about an Excel workbook given as text (each sheet's cells row by row). Read the "
          "values carefully, compute what the question needs, and answer briefly in the language of the question.")


def _shrink(detail: str) -> float:
    """How much of the dump to keep after the server refused it: by the two token counts in its message (the limit and
    what was sent) when it gives them, else four fifths."""
    counts = sorted({int(x) for x in re.findall(r"\d{4,}", detail)} - {REPLY_TOKENS})
    if len(counts) >= 2 and counts[0] < counts[-1]:
        return max(0.3, min(0.9, 0.92 * (counts[0] - REPLY_TOKENS) / counts[-1]))
    return 0.8


def run(question: str, ir_db: str | Path, llm, max_chars: int = MAX_CHARS) -> dict:
    whole = len(dump(ir_db, 10 ** 9, DIGITS))
    while True:
        text = dump(ir_db, max_chars, DIGITS)
        try:
            r = llm.chat_json([{"role": "system", "content": SYSTEM},
                               {"role": "user", "content": f"{text}\n\n# Question\n{question}"}], _Reply, name="b0",
                              max_tokens=REPLY_TOKENS)
        except HTTPStatusError as e:
            if e.code in (400, 413) and _TOO_LONG.search(e.detail) and max_chars > MIN_CHARS:
                max_chars = max(MIN_CHARS, int(min(max_chars, len(text)) * _shrink(e.detail)))
                continue
            raise
        return {"answer": r.answer, "steps": 1, "workbook_chars": whole, "sent_chars": min(whole, max_chars)}
