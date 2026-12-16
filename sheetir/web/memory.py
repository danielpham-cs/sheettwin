"""What a project learns from its chat: terms the user defines ("GM means gross margin").

find_terms() reads a chat message for definitions, in English, Vietnamese or Chinese. It is deliberately strict, since a
wrong term ends up in every prompt of the project: a plain "is" / "là" / "是" / "=" only counts after an acronym
(`GM là gross margin`, not `giá là 650`), questions never count, and a meaning must contain a word, not only a number
(`VAT là 5%` is a value). The chat offers what it finds; only the user's confirmation stores it (remember()), as a line
in the project's instructions, which every later question in the project is given (knowledge.context_for).
"""
from __future__ import annotations

import re

HEADER = "Terms learned from chat:"

_ACRONYM = r"[A-Z][A-Z0-9&/-]{1,9}"
_CJK = r"[㐀-鿿]{1,8}"
_WORDS = r"[A-Za-z][\w&/-]*(?:\s+[A-Za-z][\w&/-]*){0,2}"
_OPEN, _CLOSE = r"[\"“「『']?", r"[\"”」』']?"
_WHERE = r"(?:\s*(?:here|in\s+this\s+(?:file|project|workbook)|ở\s+đây|trong\s+(?:file|project|bảng)\s+này|在這裡|在这里))?"
_STRONG = (r"means|stands\s+for|refers\s+to|is\s+short\s+for|có\s+nghĩa\s+là|nghĩa\s+là|là\s+viết\s+tắt\s+của|"
           r"viết\s+tắt\s+của|là\s+chỉ|是指|指的是|的意思是|意思是|代表")
_WEAK = r"là|is|=|是"
_START = r"(?:^|(?<=[\s,，:：]))"
_STRONG_RE = re.compile(rf"{_START}{_OPEN}(?P<term>{_ACRONYM}|{_CJK}|{_WORDS}){_CLOSE}{_WHERE}\s*(?:{_STRONG})\s*(?P<meaning>.+)$")
_WEAK_RE = re.compile(rf"{_START}{_OPEN}(?P<term>{_ACRONYM}){_CLOSE}{_WHERE}\s*(?:{_WEAK})\s*(?P<meaning>.+)$")

_CLAUSE = re.compile(r"[^.!?。！？;；\n]+[.!?。！？;；\n]?")
_QUESTION = re.compile(r"[?？]\s*$|\b(?:what|which|how|why)\b|\b(?:gì|sao|nào)\b|什麼|什么|嗎|吗|哪", re.IGNORECASE)
_TAIL = re.compile(r"[\s,，.。!！;；\"”」』']*(?:\b(?:nhé|nha|nhá|nhen|ạ|đó|đấy|thôi|please|ok|okay)\b|呢|喔|哦|吧|啊|喲)?[\s,，.。!！;；\"”」』']*$",
                   re.IGNORECASE)


def _clean_meaning(text: str) -> str:
    prev = None
    while prev != text:
        prev, text = text, _TAIL.sub("", text).strip()
    return text.strip(" \"“”「」『』'")


def find_terms(message: str) -> list[dict]:
    """The terms `message` defines, as [{"term", "meaning"}], each once, in order."""
    found: list[dict] = []
    for clause in _CLAUSE.findall(message or ""):
        if _QUESTION.search(clause):
            continue
        body = clause.rstrip(".!。！;；\n").strip()
        m = _STRONG_RE.search(body) or _WEAK_RE.search(body)
        if not m:
            continue
        term = re.sub(r"^(?:the|a|an)\s+", "", m["term"].strip(), flags=re.IGNORECASE)
        term = term.rstrip("的") if re.fullmatch(_CJK, term) else term
        meaning = _clean_meaning(m["meaning"])
        if (not term or not any(ch.isalpha() for ch in meaning) or len(meaning) > 80 or len(meaning.split()) > 12
                or term.lower() == meaning.lower()):
            continue
        if all(f["term"].lower() != term.lower() for f in found):
            found.append({"term": term, "meaning": meaning})
    return found


def known(instructions: str, term: str) -> bool:
    """Whether the instructions already mention `term` (as a whole word; case ignored)."""
    if re.search(_CJK, term):
        return term in (instructions or "")
    return re.search(rf"(?<!\w){re.escape(term)}(?!\w)", instructions or "", re.IGNORECASE) is not None


def remember(instructions: str, term: str, meaning: str) -> str:
    """The instructions with `term: meaning` added under HEADER (made once, at the end); unchanged when the term is
    already known."""
    text = (instructions or "").strip()
    if known(text, term):
        return text
    line = f"- {term}: {meaning}"
    lines = text.split("\n") if text else []
    if HEADER in lines:
        j = lines.index(HEADER) + 1
        while j < len(lines) and lines[j].startswith("- "):
            j += 1
        lines.insert(j, line)
        return "\n".join(lines)
    return (f"{text}\n\n" if text else "") + f"{HEADER}\n{line}"
