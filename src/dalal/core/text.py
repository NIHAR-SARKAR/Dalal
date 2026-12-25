"""Makes text from models, tools and strangers safe to show."""

from __future__ import annotations

import re

_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])")
# Control characters, plus invisible and direction-changing ones that can disguise text.
_UNSAFE = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]"
)


def safe_text(text: str, *, strip_colours: bool = False) -> str:
    """Make untrusted text safe to print, showing hidden characters as escapes."""
    text = text.replace("\r\n", "\n")
    if strip_colours:
        text = _ANSI.sub("", text)
    return _UNSAFE.sub(_escape, text)


def _escape(match: re.Match[str]) -> str:
    code = ord(match.group())
    return f"\\x{code:02x}" if code < 256 else f"\\u{code:04x}"
