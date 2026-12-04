"""A project's conversations with SheetTwin, kept on the server next to its history:

    data/projects/<id>/chats.db
        threads    thread_id, title, created, updated, titled (who named it: auto, model or user)
        messages   a thread's messages in order: each as the chat shows it (JSON: role, content, cells, workbook,
                   files, meta, at)

A conversation is named from its first question at once (`auto_title`: cut at a word, and told apart from another of
the same name by its file, then its time), then by the language model after its first answer (app._name_thread), and
never again once the user renamed it.

A reply keeps everything the chat shows of it (`slim`): its text, cells, sources, steps and chart, but not the rows its
queries returned, which can be large (each step still says how many came back). A follow-up question is read against
the last turns of its thread (`turns`; app._standalone). Conversations follow the data folder, so each signed-in user
has their own (users.py), and a deleted project takes its conversations with it.
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import threading
import unicodedata
from pathlib import Path

from .provenance import now

FILE = "chats.db"
ID_RE = re.compile(r"^[0-9a-f]{12}$")
MAX_TITLE = 80
MAX_IMPORT = 2000  # messages a thread brought from the browser may hold
MAX_TEXT = 40_000  # characters of one message's text kept
KEPT_ROWS = 10  # rows of each query result a stored reply keeps
TURN_TEXT = 600  # characters of an earlier answer a follow-up is read against
_lock = threading.Lock()

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS threads(thread_id TEXT PRIMARY KEY, title TEXT NOT NULL, created TEXT NOT NULL,
                                   updated TEXT NOT NULL, titled TEXT NOT NULL DEFAULT 'auto');
CREATE TABLE IF NOT EXISTS messages(thread_id TEXT NOT NULL REFERENCES threads(thread_id) ON DELETE CASCADE,
                                    seq INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY(thread_id, seq));
"""


class ChatError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _scalar(v):
    return v[:500] if isinstance(v, str) else v


def slim(meta: dict) -> dict:
    """What a stored reply keeps of its details: all the chat shows, without the rows its queries returned (a step's
    result keeps its plain values, such as row_count, sql and error)."""
    out = dict(meta)
    if out.get("results"):
        out["results"] = [{**r, "rows": list(r.get("rows") or [])[:KEPT_ROWS]} for r in out["results"]]
    if out.get("steps"):
        out["steps"] = [{**s, "result": {k: _scalar(v) for k, v in (s.get("result") or {}).items()
                                          if v is None or isinstance(v, (str, int, float, bool))}}
                        for s in out["steps"]]
    return out


def _title(text: str) -> str:
    return " ".join((text or "").split())[:MAX_TITLE]


def _width(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1  # a Chinese character takes two columns


def cut(text: str, n: int = 48) -> str:
    """`text` on one line, at most `n` columns wide (a Chinese character counts two), cut after a word (or anywhere,
    in a language written without spaces) and marked with an ellipsis."""
    text = " ".join((text or "").split())
    widths = [_width(c) for c in text]
    if sum(widths) <= n:
        return text
    k = total = 0
    while k < len(text) and total + widths[k] <= n - 1:
        total += widths[k]
        k += 1
    head = text[:k]
    space = head.rfind(" ")
    return (head[:space] if space >= k // 2 else head).rstrip(" ,;:，、；：") + "…"


def auto_title(question: str, taken: set[str], file: str | None = None, at: str | None = None) -> str:
    """A conversation's name from its first question, told apart from the names `taken` by other conversations: by
    the file it is about (a suggested question asked of each file), then by when it was asked."""
    title = cut(question)
    if title.lower() in taken and file:
        title = f"{cut(question, 36)} · {Path(file).stem}"
    if title.lower() in taken and at:
        title = f"{title} · {at[5:16].replace('T', ' ')}"
    return title[:MAX_TITLE]


def clean_title(text: str) -> str:
    """A name the language model gave, without quotes, a full stop or more than one line."""
    t = " ".join(str(text or "").split()).strip("\"'“”‘’「」『』《》*`")
    return cut(t.rstrip(".。!！?？ ").strip("\"'“”‘’「」『』《》*`"), 60)


def _message(raw: dict) -> dict | None:
    """A message brought from the browser, kept to the fields the chat uses; None for anything else."""
    if not isinstance(raw, dict) or raw.get("role") not in ("user", "assistant") or not isinstance(raw.get("content"), str):
        return None
    m: dict = {"id": secrets.token_hex(6), "role": raw["role"], "content": raw["content"][:MAX_TEXT],
               "at": raw["at"] if isinstance(raw.get("at"), str) else None}
    if isinstance(raw.get("cells"), list):
        m["cells"] = [c for c in raw["cells"] if isinstance(c, str)][:50]
    if isinstance(raw.get("workbook"), str):
        m["workbook"] = raw["workbook"]
    if isinstance(raw.get("files"), list):
        m["files"] = [{"id": f["id"], "name": f["name"], "version": f.get("version")} for f in raw["files"][:20]
                      if isinstance(f, dict) and isinstance(f.get("id"), str) and isinstance(f.get("name"), str)]
    if isinstance(raw.get("meta"), dict):
        m["meta"] = slim(raw["meta"])
    if raw.get("error") is True:
        m["error"] = True
    return m


class Chats:
    def __init__(self, folder: Path):
        self.path = Path(folder) / FILE

    def _con(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path, timeout=10)
        con.execute("PRAGMA foreign_keys=ON")
        con.executescript(SCHEMA)
        if "titled" not in {r[1] for r in con.execute("PRAGMA table_info(threads)")}:  # made before names were tracked
            con.execute("ALTER TABLE threads ADD COLUMN titled TEXT NOT NULL DEFAULT 'auto'")
        return con

    def _run(self, fn):
        with _lock:
            con = self._con()
            try:
                out = fn(con)
                con.commit()
                return out
            finally:
                con.close()  # explicitly: an open chats.db would keep the project folder from being deleted on Windows

    @staticmethod
    def _summary(con, tid: str) -> dict:
        row = con.execute("SELECT thread_id, title, created, updated, titled FROM threads WHERE thread_id = ?",
                          (tid,)).fetchone()
        if row is None:
            raise ChatError(404, "conversation not found")
        n = con.execute("SELECT COUNT(*) FROM messages WHERE thread_id = ?", (tid,)).fetchone()[0]
        return {"id": row[0], "title": row[1], "created": row[2], "updated": row[3], "count": n, "titled": row[4]}

    @staticmethod
    def _check(tid: str) -> str:
        if not isinstance(tid, str) or not ID_RE.match(tid):
            raise ChatError(400, "bad conversation id")
        return tid

    # ---- threads ------------------------------------------------------------------------------------------------

    def threads(self) -> list[dict]:
        """Every conversation, the one written to last first."""
        if not self.path.exists():
            return []
        return self._run(lambda con: [self._summary(con, tid) for (tid,) in con.execute(
            "SELECT thread_id FROM threads ORDER BY updated DESC, rowid DESC").fetchall()])

    def create(self, title: str | None = None, messages: list | None = None) -> dict:
        """A new conversation; `messages`, when given, are those of a conversation kept in the browser before
        conversations moved to the server (anything that is not a chat message is left out)."""
        kept = [m for m in map(_message, (messages or [])[:MAX_IMPORT]) if m]
        first = next((m["content"] for m in kept if m["role"] == "user"), "")
        tid, stamp = secrets.token_hex(6), now()

        def go(con):
            con.execute("INSERT INTO threads VALUES (?, ?, ?, ?, ?)",
                        (tid, _title(title) if title else cut(first), stamp, stamp, "user" if title else "auto"))
            con.executemany("INSERT INTO messages VALUES (?, ?, ?)",
                            [(tid, i, json.dumps(m, ensure_ascii=False)) for i, m in enumerate(kept)])
            return self._summary(con, tid)
        return self._run(go)

    def get(self, tid: str) -> dict:
        """A conversation with its messages."""
        self._check(tid)

        def go(con):
            out = self._summary(con, tid)
            out["messages"] = [json.loads(d) for (d,) in con.execute(
                "SELECT data FROM messages WHERE thread_id = ? ORDER BY seq", (tid,))]
            return out
        return self._run(go)

    def rename(self, tid: str, title: str) -> dict:
        self._check(tid)
        name = _title(title)
        if not name:
            raise ChatError(400, "a conversation needs a title")

        def go(con):
            self._summary(con, tid)
            con.execute("UPDATE threads SET title = ?, titled = 'user' WHERE thread_id = ?", (name, tid))
            return self._summary(con, tid)
        return self._run(go)

    def needs_name(self, tid: str) -> bool:
        """Whether the conversation still has the name made from its first question (not the model's or the user's)."""
        self._check(tid)
        return self._run(lambda con: self._summary(con, tid)["titled"] == "auto")

    def name(self, tid: str, title: str) -> str | None:
        """Give the conversation the name the language model made, unless the user has named it meanwhile; the name
        it has then, or None if it kept the user's."""
        self._check(tid)
        name = clean_title(title)
        if not name:
            return None

        def go(con):
            done = con.execute("UPDATE threads SET title = ?, titled = 'model' WHERE thread_id = ? AND titled != 'user'",
                               (name, tid)).rowcount
            return name if done else None
        return self._run(go)

    def delete(self, tid: str) -> None:
        self._check(tid)

        def go(con):
            self._summary(con, tid)
            con.execute("DELETE FROM threads WHERE thread_id = ?", (tid,))
        self._run(go)

    # ---- messages -----------------------------------------------------------------------------------------------

    def add_turn(self, tid: str, question: str, reply: dict, workbook: str | None = None,
                 files: list[dict] | None = None) -> dict:
        """Keep a question and the reply it got (the chat's reply: reply, cells, and its details); returns both as
        the chat shows them: {"user": message, "assistant": message}. `files`: the file versions the reply rests on
        ({"id", "name", "version"}), so the chat can say when a file has had a newer version since."""
        self._check(tid)
        stamp = now()
        user = {"id": secrets.token_hex(6), "role": "user", "content": question[:MAX_TEXT], "at": stamp}
        details = {k: v for k, v in reply.items() if k not in ("reply", "cells", "turn", "thread")}
        answer = {"id": secrets.token_hex(6), "role": "assistant", "content": str(reply.get("reply") or "")[:MAX_TEXT],
                  "cells": list(reply.get("cells") or []), "workbook": reply.get("workbook") or workbook,
                  "files": list(files or []), "meta": slim(details), "at": stamp}

        def go(con):
            this = self._summary(con, tid)
            seq = con.execute("SELECT COALESCE(MAX(seq), -1) + 1 FROM messages WHERE thread_id = ?", (tid,)).fetchone()[0]
            con.executemany("INSERT INTO messages VALUES (?, ?, ?)",
                            [(tid, seq, json.dumps(user, ensure_ascii=False)),
                             (tid, seq + 1, json.dumps(answer, ensure_ascii=False))])
            title = this["title"]
            if not title:  # its first question names it, told apart from the project's other conversations
                taken = {t.lower() for (t,) in con.execute("SELECT title FROM threads WHERE thread_id != ?", (tid,))}
                first = answer["files"][0]["name"] if answer["files"] else None
                title = auto_title(question, taken, first, stamp)
            con.execute("UPDATE threads SET updated = ?, title = ? WHERE thread_id = ?", (stamp, title, tid))
            return {"user": user, "assistant": answer}
        return self._run(go)

    def turns(self, tid: str, n: int) -> list[tuple[str, str, list[str]]]:
        """The last `n` questions of a conversation with the answers they got, as (question, answer, cells); an
        answer that was an error is left out with its question."""
        msgs = self.get(tid)["messages"]
        out = []
        for q, a in zip(msgs, msgs[1:]):
            if q["role"] == "user" and a["role"] == "assistant" and not a.get("error"):
                out.append((q["content"], a["content"][:TURN_TEXT], list(a.get("cells") or [])))
        return out[-n:] if n > 0 else []
