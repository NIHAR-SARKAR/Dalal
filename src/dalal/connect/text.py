"""Cuts long answers, and turns Markdown into what each app understands."""

from __future__ import annotations

import html
import re
from collections.abc import Callable

_FENCE = re.compile(r"\s{0,3}(`{3,})(.*)")
_CODE = re.compile(r"(`+)(.+?)\1", re.S)
_BLOCK = re.compile(r"^ {0,3}(`{3,})([^\n`]*)\n(.*?)(?:\n {0,3}\1`*[ \t]*$|\Z)", re.S | re.M)
_LINK = re.compile(r"\[([^\]\n]{1,300})\]\((https?://[^\s)<>\"]{1,2000})\)")
_BOLD = re.compile(r"(\*\*|__)(?=\S)(.{1,2000}?)(?<=\S)\1")
_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+?)[ \t]*#*$", re.M)


def utf16(text: str) -> int:
    """How Telegram and Discord count."""
    return len(text.encode("utf-16-le")) // 2


def utf8(text: str) -> int:
    return len(text.encode("utf-8"))


def split(text: str, limit: int, size: Callable[[str], int] = len) -> list[str]:
    """Cut at ends of lines. A code block that is cut goes on as one in the next part."""
    text = text.strip("\n")
    if size(text) <= limit:
        return [text] if text.strip() else []
    room = limit - 24  # for closing and opening a code block
    parts: list[str] = []
    current: list[str] = []
    used, fence = 0, ""

    def finish() -> None:
        nonlocal current, used
        body = "\n".join(current)
        if body.strip() and body.strip() != fence:
            parts.append(f"{body}\n{re.match('`*', fence)[0]}" if fence else body)  # type: ignore[index]
        current = [fence] if fence else []
        used = size(fence) + 1 if fence else 0

    for line in text.split("\n"):
        for piece in cut(line, room - size(fence) - 1, size):
            if current and used + size(piece) > room:
                finish()
            current.append(piece)
            used += size(piece) + 1
        if found := _FENCE.fullmatch(line):
            if not fence:
                fence = found[1] + found[2].strip()[:12]
            elif found[1].startswith(re.match("`*", fence)[0]) and not found[2].strip():  # type: ignore[index]
                fence = ""
    fence = ""
    finish()
    return parts


def split_plain(text: str, limit: int, size: Callable[[str], int] = len) -> list[str]:
    """Cut without adding or leaving out anything but the ends of lines between two parts."""
    parts: list[str] = []
    current = ""
    for number, line in enumerate(text.split("\n")):
        for index, piece in enumerate(cut(line, limit, size)):
            joined = f"{current}\n{piece}" if number and not index else current + piece
            if size(joined) > limit:
                parts.append(current)
                joined = piece
            current = joined
    return [part for part in (*parts, current) if part]


def cut(line: str, limit: int, size: Callable[[str], int] = len) -> list[str]:
    """Pieces of one line that fit, at a space where there is one."""
    pieces: list[str] = []
    while size(line) > limit:
        low, high = 1, min(len(line), limit)
        while low < high:  # the most characters that fit
            middle = (low + high + 1) // 2
            low, high = (middle, high) if size(line[:middle]) <= limit else (low, middle - 1)
        space = line.rfind(" ", low // 2, low)
        end = space + 1 if space > 0 else low
        pieces.append(line[:end])
        line = line[end:]
    return [*pieces, line]


def _convert(
    text: str,
    *,
    block: Callable[[str], str],
    code: Callable[[str], str],
    rest: Callable[[str], str],
) -> str:
    """Treat code apart from the rest, because nothing in it is Markdown."""

    def inline(part: str) -> str:
        out, end = [], 0
        for found in _CODE.finditer(part):
            out += [rest(part[end : found.start()]), code(found[2])]
            end = found.end()
        return "".join([*out, rest(part[end:])])

    out, end = [], 0
    for found in _BLOCK.finditer(text):
        out += [inline(text[end : found.start()]), block(found[3])]
        end = found.end()
    return "".join([*out, inline(text[end:])])


def to_html(text: str) -> str:
    """For Telegram."""

    def rest(part: str) -> str:
        part = html.escape(part, quote=False)
        part = _LINK.sub(lambda m: f'<a href="{m[2]}">{m[1]}</a>', part)
        part = _HEADING.sub(r"<b>\1</b>", part)
        return _BOLD.sub(lambda m: m[2] if "<b>" in m[2] else f"<b>{m[2]}</b>", part)

    return _convert(
        text,
        block=lambda code: f"<pre>{html.escape(code, quote=False)}</pre>",
        code=lambda code: f"<code>{html.escape(code, quote=False)}</code>",
        rest=rest,
    )


def to_whatsapp(text: str) -> str:
    def rest(part: str) -> str:
        part = _LINK.sub(r"\1 (\2)", part)
        part = _HEADING.sub(lambda m: f"*{m[1].replace('**', '')}*", part)
        return _BOLD.sub(r"*\2*", part)

    return _convert(
        text, block=lambda code: f"```{code}```", code=lambda code: f"`{code}`", rest=rest
    )


def to_plain(text: str) -> str:
    """For apps that show signs such as ** as they are."""

    def rest(part: str) -> str:
        part = _LINK.sub(lambda m: m[2] if m[1] == m[2] else f"{m[1]} ({m[2]})", part)
        return _BOLD.sub(r"\2", _HEADING.sub(r"\1", part))

    return _convert(text, block=lambda code: code, code=lambda code: code, rest=rest)


def literal_block(text: str) -> str:
    """Show text exactly, in an app where signs such as * would otherwise vanish."""
    return "```\n" + text.replace("```", "`\u200b`\u200b`") + "\n```"
