"""All colours and symbols used by the console."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from prompt_toolkit.styles import Style as PromptStyle
from rich.theme import Theme as RichTheme


@dataclass(frozen=True)
class Palette:
    primary: str
    muted: str
    warning: str
    error: str
    gradient: tuple[str, str]
    code_theme: str

    def rich(self) -> RichTheme:
        return RichTheme(
            {
                "primary": self.primary,
                "muted": self.muted,
                "warning": self.warning,
                "error": self.error,
                "markdown.code": self.primary,
                "markdown.code_block": self.primary,
                "markdown.h1": f"bold {self.primary}",
                "markdown.h2": f"bold {self.primary}",
                "markdown.h3": f"bold {self.primary}",
                "markdown.link_url": f"underline {self.primary}",
                "markdown.item.bullet": self.primary,
                "markdown.item.number": self.primary,
            }
        )

    def prompt(self) -> PromptStyle:
        return PromptStyle.from_dict(
            {
                "prompt": f"bold {self.primary}",
                "warning": f"bold {self.warning}",
                "bottom-toolbar": f"noreverse {self.muted}",
                "bottom-toolbar.mode": f"noreverse {self.primary}",
                "bottom-toolbar.auto": f"noreverse {self.warning}",
            }
        )


DARK = Palette(
    "#229977", "#7A8A85", "#D9A441", "#E0605A", gradient=("#146B52", "#5FE0B5"), code_theme="native"
)
LIGHT = Palette(
    "#1A7A5F",
    "#5F6F6A",
    "#8A6100",
    "#B3261E",
    gradient=("#0F4F3D", "#2AA583"),
    code_theme="friendly",
)


def pick_palette(name: str, env: Mapping[str, str]) -> Palette:
    if name == "dark":
        return DARK
    if name == "light":
        return LIGHT
    # Some terminals describe their colours as "foreground;background".
    background = env.get("COLORFGBG", "").rpartition(";")[2]
    return LIGHT if background in {"7", "15"} else DARK


@dataclass(frozen=True)
class Glyphs:
    tick: str
    cross: str
    prompt: str
    dot: str
    spinner: str


UNICODE = Glyphs("✓", "✗", "❯", "·", "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏")  # noqa: RUF001
ASCII = Glyphs("+", "x", ">", "-", "|/-\\")


def pick_glyphs(encoding: str | None) -> Glyphs:
    return UNICODE if (encoding or "").lower().replace("-", "").startswith("utf") else ASCII
