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
    shine: str
    """Where light passes over something."""
    faint: str
    """Lines, and what is empty or off. Never for text that has to be read."""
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
                "title": "bold",
                "active": "bold",
                "choice": self.muted,
                "muted": self.muted,
                "validation-toolbar": f"noreverse {self.warning}",
                "bottom-toolbar": f"noreverse {self.muted}",
                "bottom-toolbar.mode": f"noreverse {self.primary}",
                "bottom-toolbar.auto": f"noreverse {self.warning}",
                "bottom-toolbar.full": f"noreverse {self.error}",
                "completion-menu": "bg:default",
                "completion-menu.completion": f"bg:default {self.muted}",
                "completion-menu.completion.current": f"bg:default reverse {self.primary}",
                "completion-menu.meta.completion": f"bg:default {self.muted}",
                "completion-menu.meta.completion.current": f"bg:default {self.muted}",
                "scrollbar.background": "bg:default",
                "scrollbar.button": "bg:default",
            }
        )


DARK = Palette(
    "#229977",
    "#7A8A85",
    "#D9A441",
    "#E0605A",
    gradient=("#146B52", "#5FE0B5"),
    shine="#E8FFF6",
    faint="#3B4A45",
    code_theme="native",
)
LIGHT = Palette(
    "#1A7A5F",
    "#5F6F6A",
    "#8A6100",
    "#B3261E",
    gradient=("#0F4F3D", "#2AA583"),
    shine="#04261C",
    faint="#C2CEC9",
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
    spinner: tuple[str, ...]
    """All of the same width."""
    bar: str
    on: str
    off: str
    full: str
    empty: str
    up: str
    down: str
    right: str
    closed: str
    opened: str
    sides: str
    """The keys to the left and right."""
    side: str
    corners: tuple[str, str, str, str]
    """Of a folder: top left, top right, and where its sides turn into the line below."""
    cut: str
    """Stands for the rest of a text that is too long."""
    ascii_only: bool = False


UNICODE = Glyphs(
    tick="✓",
    cross="✗",
    prompt="❯",  # noqa: RUF001
    dot="·",
    # A circle of eight dots, two characters wide, with a gap that goes round.
    spinner=("⢎⡠", "⢎⡁", "⢎⠑", "⠎⠱", "⠊⡱", "⢈⡱", "⢄⡱", "⢆⡰"),
    bar="▌",
    on="●",
    off="○",
    full="━",
    empty="─",
    up="↑",
    down="↓",
    right="→",
    closed="▸",
    opened="▾",
    sides="←→",
    side="│",
    corners=("╭", "╮", "╯", "╰"),
    cut="…",
)
ASCII = Glyphs(
    tick="+",
    cross="x",
    prompt=">",
    dot="-",
    spinner=("|", "/", "-", "\\"),
    ascii_only=True,
    bar=">",
    on="*",
    off="o",
    full="=",
    empty="-",
    up="^",
    down="v",
    right=">",
    closed="+",
    opened="-",
    sides="<>",
    side="|",
    corners=("+", "+", "+", "+"),
    cut="~",
)


def pick_glyphs(encoding: str | None) -> Glyphs:
    return UNICODE if (encoding or "").lower().replace("-", "").startswith("utf") else ASCII
