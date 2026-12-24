"""Puts a report together. The model wrote the prose; facts, quotes and sources come from the
saved research. So the format and the length can change later without the model."""

from __future__ import annotations

import re
import textwrap
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Literal

from dalal.research.model import Claim, Evidence, Format, Report, Research, Section, State

_CITES = re.compile(r"\s?\[(\d{1,4}(?:\s*[,;]\s*\d{1,4})*)\]")
_SENTENCE = re.compile(r"(?<=[.!?])(?:\s?\[\d+\])*\s+(?=\S)")
_WIDTH = 88
_QUOTE = 25
"""Words of a quote that are shown."""
_FACTS = 6
_DISPUTES = 3
_NO_LIMITS = "Nothing contradictory was found, and no question stayed open."

Block = tuple[str, str]
"""A kind (title, note, h2, h3, text, item, quote, source) and its text."""


def render(research: Research, format: Format, words: int | None = None) -> str:
    """The whole report. The word limit covers everything but the list of sources."""
    _, blocks, numbers = _laid_out(research, words)
    body = [(kind, _renumbered(text, numbers)) for kind, text in blocks]
    everything = [*body, *_source_list(research.state, numbers)]
    lines = _as_text(everything) if format == "txt" else _as_markdown(everything)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() + "\n"


def main_points(research: Research) -> tuple[str, tuple[str, ...]]:
    """The summary and the key findings, with the same reference numbers as in the file."""
    report, _, numbers = _laid_out(research, None)
    findings = tuple(_renumbered(finding, numbers) for finding in report.findings)
    return _renumbered(report.summary, numbers), findings


def _laid_out(research: Research, words: int | None) -> tuple[Report, list[Block], dict[int, int]]:
    """What fits, in order, and which number each source gets."""
    if research.report is None:
        raise ValueError("there is no report yet")
    report = _checked(research.report, research.state)
    shown = _fit(research, report, words or research.plan.words)
    blocks = list(_blocks(research, shown))
    return shown.report, blocks, _numbers(blocks, research.state)


def count_words(text: str) -> int:
    return len(re.findall(r"\w[\w'\u2019.,-]*", _CITES.sub("", text)))


def write_file(folder: Path, research: Research, format: Format, text: str) -> Path:
    """Save it next to the others. A file that the user has changed is not replaced."""
    name = "-".join(re.findall(r"\w+", research.topic.casefold()))[:50].strip("-") or "research"
    folder.mkdir(parents=True, exist_ok=True)
    for number in range(1, 1000):
        ending = f"-{number}" if number > 1 else ""
        path = folder / f"{name}-{research.id}{ending}.{format}"
        if not path.exists():
            path.write_text(text, encoding="utf-8")
            return path
        if path.read_text(encoding="utf-8", errors="replace") == text:
            return path
    raise OSError(f"too many reports in {folder}")


# --- what goes in ---


def _checked(report: Report, state: State) -> Report:
    """Without references to sources that do not exist, and without links and pictures."""
    known = {source.number for source in state.sources}

    def cite(match: re.Match[str]) -> str:
        numbers = dict.fromkeys(int(n) for n in re.findall(r"\d+", match[1]))
        good = "".join(f"[{n}]" for n in numbers if n in known)
        return f" {good}" if good else ""

    def clean(text: str) -> str:
        text = re.sub(r"!?\[([^\]\d][^\]]*)\]\([^)\s]*\)", r"\1", text)
        text = re.sub(r"</?[a-zA-Z][^>]{0,200}>", "", text)
        return _CITES.sub(cite, text).replace("] [", "][").strip()

    return Report(
        title=" ".join(clean(report.title).split()),
        summary=clean(report.summary),
        findings=tuple(filter(None, map(clean, report.findings))),
        analysis=tuple(
            Section(heading=" ".join(clean(s.heading).split()), text=clean(s.text))
            for s in report.analysis
        ),
        limits=tuple(filter(None, map(clean, report.limits))),
        conclusion=clean(report.conclusion),
    )


@dataclass(frozen=True)
class _Shown:
    """What a report has room for."""

    report: Report
    facts: tuple[Claim, ...]
    disputes: tuple[Claim, ...]


def _everything(research: Research, report: Report) -> _Shown:
    """Statements with most sources first."""
    state = research.state
    claims = sorted(state.claims, key=lambda c: -len(c.support) - len(c.against))
    facts = tuple(c for c in claims if state.standing(c) == "confirmed")
    disputes: list[Claim] = []
    told: set[Evidence] = set()
    for claim in claims:  # both sides of a contradiction are disputed, but it is told once
        if state.standing(claim) == "disputed" and not told & set(claim.support):
            disputes.append(claim)
            told |= set(claim.against)
    return _Shown(report, facts, tuple(disputes))


def room_for_prose(research: Research) -> int:
    """How many words the model can write, next to what the program puts in the report."""
    words = research.plan.words
    shown = _everything(research, Report(title=research.topic, summary=""))
    shown = replace(shown, facts=shown.facts[:_FACTS], disputes=shown.disputes[:_DISPUTES])
    return max(words * 45 // 100, words - _size(research, shown))


def _size(research: Research, shown: _Shown) -> int:
    return sum(count_words(text) for _, text in _blocks(research, shown))


def _fit(research: Research, report: Report, limit: int) -> _Shown:
    """Cut until it fits, in turns, so that no part of the report disappears before the others are
    short. Always whole sentences."""
    shown = _everything(research, report)
    while (over := _size(research, shown) - limit) > 0:
        for smaller in _cuts(shown, over):
            if smaller is not None:
                shown = smaller
                break
        else:
            break
    return shown


def _cuts(shown: _Shown, over: int) -> Iterator[_Shown | None]:
    """Ways to make it shorter, the least painful first. None where one is used up."""
    report = shown.report

    def facts(least: int) -> _Shown | None:
        return replace(shown, facts=shown.facts[:-1]) if len(shown.facts) > least else None

    def disputes(least: int) -> _Shown | None:
        few = len(shown.disputes) <= least
        return None if few else replace(shown, disputes=shown.disputes[:-1])

    def items(name: Literal["findings", "limits"], least: int) -> _Shown | None:
        now = getattr(report, name)
        if len(now) <= least:
            return None
        return replace(shown, report=report.model_copy(update={name: now[:-1]}))

    def analysis(least: int) -> _Shown | None:
        sizes = [(len(_SENTENCE.split(s.text)), n) for n, s in enumerate(report.analysis)]
        longest, number = max(sizes, default=(0, 0))
        if longest <= least:
            return None
        sections = list(report.analysis)
        text = _shorter(sections[number].text, over // len(sections) + 1, least)
        sections[number] = Section(heading=sections[number].heading, text=text)
        return replace(shown, report=report.model_copy(update={"analysis": tuple(sections)}))

    def prose(name: Literal["summary", "conclusion"]) -> _Shown | None:
        text = getattr(report, name)
        shorter = _shorter(text, over, 1)
        if shorter == text:
            return None
        return replace(shown, report=report.model_copy(update={name: shorter}))

    yield facts(_FACTS)
    yield disputes(_DISPUTES)
    yield items("limits", 3)
    yield analysis(3)
    yield facts(3)
    yield items("findings", 4)
    yield disputes(1)
    yield items("limits", 1)
    yield analysis(1)
    yield prose("conclusion")
    yield prose("summary")
    yield facts(1)
    yield items("findings", 1)
    if report.analysis:
        fewer = report.model_copy(update={"analysis": report.analysis[:-1]})
        yield replace(shown, report=fewer)


def _shorter(text: str, words: int, least: int) -> str:
    """Without as many sentences at the end as have about that many words, but not below `least`."""
    ends = list(_SENTENCE.finditer(text))[least - 1 :]
    for end in reversed(ends):
        if end is ends[0] or count_words(text[end.end() :]) >= words:
            return text[: end.end()].rstrip()
    return text


def _blocks(research: Research, shown: _Shown) -> Iterator[Block]:
    state, report = research.state, shown.report
    yield "title", report.title or research.topic
    rounds = f"{state.round} round{'' if state.round == 1 else 's'}"
    yield "note", f"{_day(research.updated)}, {rounds}, {len(state.sources)} pages"
    yield "h2", "Executive summary"
    yield "text", report.summary
    yield "h2", "Research objectives"
    if research.description:
        yield "text", _cut(research.description, 80)
    for question in state.questions:
        yield "item", question
    yield "h2", "Key findings"
    for finding in report.findings:
        yield "item", finding
    if report.analysis:
        yield "h2", "Detailed analysis"
        for section in report.analysis:
            yield "h3", section.heading
            yield "text", section.text
    yield "h2", "Verified facts and evidence"
    confirmed, disputed = state.count("confirmed"), state.count("disputed")
    if confirmed:
        yield (
            "text",
            f"At least two different websites say these.{_left_out(confirmed, shown.facts)}",
        )
    else:
        yield "text", "No statement was found on two different websites."
    for claim in shown.facts:
        yield "item", f"{claim.text} {_cites(claim)}"
        first = claim.support[0]
        yield "quote", f'"{_cut(first.quote, _QUOTE)}" [{first.source}]'
    yield "h2", "Conflicting information and limitations"
    if disputed:
        more = "" if len(shown.disputes) == disputed else " The log has all of them."
        yield "text", f"Sources disagree about these.{more}"
    for claim in shown.disputes:
        against = claim.against[0]
        yield "item", f"{claim.text} {_cites(claim)}"
        yield "quote", f'Against it: "{_cut(against.quote, _QUOTE)}" [{against.source}]'
    single = state.count("single")
    if single:
        yield "item", f"{single} of {len(state.claims)} statements were found on one website only."
    for limit in report.limits:
        yield "item", limit
    if not (disputed or single or report.limits):
        yield "text", _NO_LIMITS
    yield "h2", "Conclusions"
    yield "text", report.conclusion


def _source_list(state: State, numbers: dict[int, int]) -> Iterator[Block]:
    yield "h2", "Sources"
    for old, new in numbers.items():
        source = state.source(old)
        if source is None:
            continue
        parts = [f"published {source.published}"] if source.published else []
        parts.append(f"read {_day(source.read_at)}")
        if source.is_extract:
            parts.append("only the extract that the search gave")
        title = " ".join(source.title.split()) or source.site
        yield "source", f"{new}\n{title}\n{source.url}\n{', '.join(parts)}"


def _numbers(blocks: Iterable[Block], state: State) -> dict[int, int]:
    """Sources in the order in which they are named, counted from 1."""
    named: dict[int, int] = {}
    for _, text in blocks:
        for match in _CITES.finditer(text):
            for number in map(int, re.findall(r"\d+", match[1])):
                if number not in named and state.source(number):
                    named[number] = len(named) + 1
    return named


def _renumbered(text: str, numbers: dict[int, int]) -> str:
    return re.sub(
        r"\[(\d{1,4})\]",
        lambda m: f"[{numbers[int(m[1])]}]" if int(m[1]) in numbers else m[0],
        text,
    )


def _cites(claim: Claim) -> str:
    return "".join(f"[{n}]" for n in dict.fromkeys(e.source for e in claim.support))


def _left_out(total: int, shown: tuple[Claim, ...]) -> str:
    return f" {len(shown)} of {total} are shown." if len(shown) < total else ""


def _cut(text: str, most: int) -> str:
    """The first words of a text."""
    # Brackets with a number would look like references to other sources.
    words = re.sub(r"\[(\d+)\]", r"(\1)", text).split()
    return " ".join(words) if len(words) <= most else f"{' '.join(words[:most])} ..."


def _day(moment: float) -> str:
    return datetime.fromtimestamp(moment).strftime("%Y-%m-%d")


# --- how it looks ---


def _as_markdown(blocks: Iterable[Block]) -> Iterator[str]:
    for kind, text in blocks:
        match kind:
            case "title":
                yield f"# {text}\n"
            case "note":
                yield f"*{text}*\n"
            case "h2":
                yield f"\n## {text}\n"
            case "h3":
                yield f"\n### {text}\n"
            case "item":
                yield f"- {text}"
            case "quote":
                yield f"  > {text}\n"
            case "source":
                number, title, url, about = text.split("\n")
                name = re.sub(r"([\\\[\]*_`<>])", r"\\\1", title)
                address = url.replace("(", "%28").replace(")", "%29").replace(" ", "%20")
                yield f"{number}. [{name}]({address}), {about}"
            case _:
                yield f"{text}\n"


def _as_text(blocks: Iterable[Block]) -> Iterator[str]:
    for kind, text in blocks:
        if kind == "source":
            number, title, url, about = text.split("\n")
            yield f"[{number}] {title}\n    {url}\n    {about}\n"
            continue
        text = _without_marks(text)
        match kind:
            case "title":
                yield f"{text.upper()}\n{'=' * min(_WIDTH, len(text))}"
            case "h2":
                yield f"\n{text.upper()}\n{'-' * len(text)}"
            case "h3":
                yield f"\n{text}\n"
            case "item":
                yield textwrap.fill(text, _WIDTH, initial_indent="- ", subsequent_indent="  ")
            case "quote":
                indent = "    "
                yield textwrap.fill(text, _WIDTH, initial_indent=indent, subsequent_indent=indent)
            case _:
                for paragraph in text.split("\n"):
                    yield textwrap.fill(paragraph, _WIDTH)
                yield ""


def _without_marks(text: str) -> str:
    text = re.sub(r"(\*\*|__|`)(.+?)\1", r"\2", text)
    text = re.sub(r"(?<!\w)[*_](\S.*?\S|\S)[*_](?!\w)", r"\1", text)
    return re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
