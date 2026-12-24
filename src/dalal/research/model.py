"""What a research consists of. Everything here is saved, so that it can go on later."""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from dalal.core.messages import Usage

Format = Literal["md", "txt"]
Status = Literal["pending", "running", "completed", "failed", "cancelled"]
Standing = Literal["confirmed", "single", "disputed"]
Kind = Literal[
    "run", "plan", "search", "read", "skip", "facts", "check", "gap", "round", "report", "error"
]

MAX_ROUNDS = 10
MIN_WORDS, MAX_WORDS = 200, 10_000
ALIVE_SECONDS = 90
"""A research that runs says so more often than this. Otherwise its program has ended."""


class ResearchError(Exception):
    """Something the user has to know. What was found so far is saved."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class Plan(_Frozen):
    """The settings of one research."""

    format: Format = "md"
    rounds: int = Field(default=3, ge=1, le=MAX_ROUNDS)
    words: int = Field(default=1_500, ge=MIN_WORDS, le=MAX_WORDS)


class Found(_Frozen):
    """A page that a search gave, or an address that the user typed."""

    url: str
    title: str = ""
    extract: str = ""


class Source(_Frozen):
    number: int
    url: str
    title: str
    published: str = ""
    read_at: float = 0
    is_extract: bool = False
    """The page could not be read, so only what the search showed of it is known."""

    @property
    def site(self) -> str:
        return site_of(self.url)


class Evidence(_Frozen):
    source: int
    quote: str
    """Word for word from the page. The program has checked that it is there."""


class Fact(_Frozen):
    """What one page says, before it is compared with the others."""

    text: str
    question: int
    evidence: Evidence


class Claim(_Frozen):
    """A statement with everything that was found for and against it."""

    number: int
    text: str
    question: int
    support: tuple[Evidence, ...]
    against: tuple[Evidence, ...] = ()


class Section(_Frozen):
    heading: str
    text: str


class Report(_Frozen):
    """What the model wrote. Everything else in a report is put together by the program."""

    title: str
    summary: str
    findings: tuple[str, ...] = ()
    analysis: tuple[Section, ...] = ()
    limits: tuple[str, ...] = ()
    conclusion: str = ""


class Tally(BaseModel):
    """What the program did for a research, over all its runs."""

    requests: int = 0
    """To the model, also those that were repeated."""
    searches: int = 0
    opened: int = 0
    """Pages that were asked for, also those that refused."""
    seconds: float = 0
    """How long it was worked on. Pauses do not count."""

    @property
    def calls(self) -> int:
        return self.searches + self.opened


class State(BaseModel):
    """Where a research is. What is still to do stands in `queries`, `pages` and `fresh`."""

    questions: list[str] = []
    round: int = 1
    queries: list[str] = []
    pages: list[Found] = []
    fresh: list[Fact] = []
    asked: list[str] = []
    known: list[str] = []
    """Addresses that were read, tried or put aside."""
    sources: list[Source] = []
    claims: list[Claim] = []
    gaps: list[str] = []
    again: list[int] = []
    """Sources to look at once more, with the open questions of this round."""
    ended: str = ""
    """Why no more rounds are needed. Empty while the search goes on."""
    usage: Usage = Usage()
    tally: Tally = Field(default_factory=Tally)

    def source(self, number: int) -> Source | None:
        return next((s for s in self.sources if s.number == number), None)

    def standing(self, claim: Claim) -> Standing:
        """Not a judgement of the model: it follows from who says what."""
        if claim.against:
            return "disputed"
        return "confirmed" if self._voices(claim.support) > 1 else "single"

    def _voices(self, evidence: tuple[Evidence, ...]) -> int:
        """How many owners of sites say it in their own words. The same words twice are a copy."""
        owners: set[str] = set()
        said: set[str] = set()
        for item in evidence:
            source = self.source(item.source)
            words = plain(item.quote)
            if source is None or owner_of(source.url) in owners or words in said:
                continue
            owners.add(owner_of(source.url))
            said.add(words)
        return len(owners)

    def count(self, standing: Standing) -> int:
        return sum(self.standing(claim) == standing for claim in self.claims)


class Research(BaseModel):
    id: str
    topic: str
    description: str = ""
    plan: Plan = Plan()
    status: Status = "pending"
    created: float
    updated: float
    beat: float = 0
    """When the program that works on it last said that it is still there."""
    archived: bool = False
    model: str = ""
    problem: str = ""
    state: State = State()
    report: Report | None = None
    files: list[str] = []

    def shown_status(self, now: float) -> str:
        """`interrupted` is a run whose program is gone. It can go on like a failed one."""
        if self.status == "running" and now - self.beat > ALIVE_SECONDS:
            return "interrupted"
        return self.status

    def is_running(self, now: float) -> bool:
        return self.shown_status(now) == "running"


class Step(_Frozen):
    """One line of the log."""

    round: int
    at: float
    kind: Kind
    text: str
    detail: str = ""


def site_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


_SHARED = {
    "blogspot.com",
    "wordpress.com",
    "github.io",
    "substack.com",
    "netlify.app",
    "tumblr.com",
}
"""Under these, each name belongs to somebody else."""


def owner_of(url: str) -> str:
    """The part of the address that one owner has: docs.example.co.uk is example.co.uk."""
    labels = site_of(url).split(".")
    size = 2
    if ".".join(labels[-2:]) in _SHARED or (
        len(labels) > 2 and len(labels[-1]) == 2 and len(labels[-2]) <= 3
    ):
        size = 3
    return ".".join(labels[-size:])


def plain(text: str) -> str:
    """Only letters and digits, because models change quotation marks, dashes and spaces."""
    return " ".join(re.findall(r"\w+", text.casefold()))


def says(page: str, quote: str) -> bool:
    """Whether the quote is on the page. Parts may be left out with dots."""
    text = f" {plain(page)} "
    parts = [part for part in map(plain, re.split(r"\.{3,}|…|\[…\]", quote)) if part]
    if sum(len(part) for part in parts) < 12:  # too short to prove anything
        return False
    return all(f" {part} " in text for part in parts)
