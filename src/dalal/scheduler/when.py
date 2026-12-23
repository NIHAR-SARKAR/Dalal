"""When a task runs, and reading that from ordinary words such as "every weekday at 9".

Times are local. A plan by the clock keeps its hour when summer time starts or ends.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
MIN_GAP = 60
_LONGEST_SEARCH = 800  # days

Clock = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]


class _Plan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Once(_Plan):
    kind: Literal["once"] = "once"
    at: float


class Every(_Plan):
    """A fixed gap, counted from `start`."""

    kind: Literal["every"] = "every"
    seconds: int = Field(ge=MIN_GAP)
    start: float


class Daily(_Plan):
    kind: Literal["daily"] = "daily"
    times: tuple[Clock, ...] = Field(min_length=1)
    days: tuple[int, ...] = (0, 1, 2, 3, 4, 5, 6)
    """Monday is 0."""
    step: int = Field(default=1, ge=1, le=366)
    """2 is every other day, 14 every other week. Counted from `start`."""
    start: date


class Monthly(_Plan):
    kind: Literal["monthly"] = "monthly"
    times: tuple[Clock, ...] = Field(min_length=1)
    day: int = Field(ge=1, le=31)
    """In a shorter month, its last day."""


Plan = Annotated[Once | Every | Daily | Monthly, Field(discriminator="kind")]


def next_after(plan: Plan, moment: float) -> float | None:
    """The first time after this moment. None if there is none."""
    match plan:
        case Once():
            return plan.at if plan.at > moment else None
        case Every():
            gaps = max(0, int((moment - plan.start) // plan.seconds)) + 1
            return plan.start + gaps * plan.seconds
        case Daily():
            days: Iterator[date] = _daily(plan, datetime.fromtimestamp(moment).date())
        case Monthly():
            days = _monthly(plan.day, datetime.fromtimestamp(moment).date())
    for day in days:
        for clock in sorted(plan.times):
            found = _at(day, clock)
            if found > moment:
                return found
    return None


def _daily(plan: Daily, today: date) -> Iterator[date]:
    for number in range(_LONGEST_SEARCH):
        day = today + timedelta(days=number)
        since = (day - plan.start).days
        if since >= 0 and since % plan.step == 0 and day.weekday() in plan.days:
            yield day


def _monthly(day: int, today: date) -> Iterator[date]:
    year, month = today.year, today.month
    for _ in range(3):
        yield date(year, month, min(day, calendar.monthrange(year, month)[1]))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def _at(day: date, clock: str) -> float:
    return datetime.combine(day, datetime.strptime(clock, "%H:%M").time()).timestamp()


# --- in words ---


def describe(plan: Plan) -> str:
    match plan:
        case Once():
            return f"once, {moment_text(plan.at)}"
        case Every():
            return f"every {_gap_text(plan.seconds)}"
        case Monthly():
            day = "last day" if plan.day == 31 else ordinal(plan.day)
            return f"{day} of each month at {_times(plan)}"
        case Daily():
            if plan.step > 1 and plan.step % 7 == 0:
                name = DAYS[plan.start.weekday()]
                days = f"every {plan.step // 7} weeks on {name}"
            elif plan.step > 1:
                days = f"every {plan.step} days"
            elif len(plan.days) == 7:
                days = "every day"
            elif plan.days == (0, 1, 2, 3, 4):
                days = "every weekday"
            else:
                days = f"every {', '.join(DAYS[d] for d in plan.days)}"
            return f"{days} at {_times(plan)}"


def moment_text(moment: float) -> str:
    when = datetime.fromtimestamp(moment)
    return (
        f"{DAYS[when.weekday()]} {when.day} {MONTHS[when.month - 1]} {when.year} "
        f"{when.hour:02}:{when.minute:02}"
    )


def countdown(seconds: float) -> str:
    """Two units at most: 2d 4h, 3h 12m, 45s."""
    left = max(0, round(seconds))
    parts = [
        (left // 86400, "d"),
        (left // 3600 % 24, "h"),
        (left // 60 % 60, "m"),
        (left % 60, "s"),
    ]
    first = next((n for n, (amount, _) in enumerate(parts) if amount), len(parts) - 1)
    shown = parts[first : first + (1 if first == 2 and left >= 600 else 2)]
    return " ".join(f"{amount}{unit}" for amount, unit in shown if amount) or "0s"


def ordinal(number: int) -> str:
    ending = (
        "th" if 10 <= number % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    )
    return f"{number}{ending}"


def _times(plan: Daily | Monthly) -> str:
    return " and ".join(sorted(plan.times))


def _gap_text(seconds: int) -> str:
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds % size == 0:
            amount = seconds // size
            return name if amount == 1 else f"{amount} {name}s"
    return countdown(seconds)


# --- from words ---

Missing = Literal["when", "time", "weekday", "month day"]


@dataclass(frozen=True)
class Reading:
    """What was understood. Either a plan, or what is missing, or what is wrong."""

    rest: str
    """The text without the words about time."""
    phrase: str = ""
    """The words about time, to which an answer can be added."""
    plan: Plan | None = None
    missing: Missing | None = None
    problem: str = ""


_DAY = r"(?:mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?"
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_AND = r"\s*(?:,\s*and|,|and|&)\s*"
_UNIT = r"(?:seconds?|secs?|minutes?|mins?|m|hours?|hrs?|h|days?|d|weeks?|w)"
_AMOUNT = rf"(?:\d+\s*|(?:half\s+an?|an?|one|two|three|four|five|six|ten)\s+){_UNIT}"
_EXACT = r"(?:\d{1,2}[:.]\d{2}(?:\s*[ap]\.?m\b\.?)?|\d{1,2}\s*[ap]\.?m\b\.?|noon|midnight)"
_TIME = re.compile(
    rf"(?:\b(?:at|around|by)\s+|@\s*)(?:{_EXACT}|\d{{1,2}}(?![\d/:.-]*\d|\s*%))(?:{_AND}{_EXACT})*"
    rf"|(?<![\d:./-])\b{_EXACT}(?:{_AND}{_EXACT})*",
    re.I,
)
_PART_HOURS = {"morning": 9, "afternoon": 14, "evening": 18, "night": 21, "tonight": 21}
_PART = r"(?:\s+(?P<part>morning|afternoon|evening|night))?"
_WORDS = {
    **{"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4},
    **{"five": 5, "six": 6, "ten": 10, "other": 2, "second": 2},
}
_FORMS = [
    (name, re.compile(rf"(?<![\w-])(?:{pattern})(?![\w-])", re.I))
    for name, pattern in (
        ("weeks", rf"(?:every|each)\s+(?P<n>\d+|two|three|four|other|second)\s+weeks?"
                  rf"(?:\s+on\s+(?P<day>{_DAY})s?)?"),
        ("weeks", rf"(?:every|each)\s+(?P<n>other|second)\s+(?P<day>{_DAY})"),
        ("days", r"(?:every|each)\s+(?P<n>\d+|two|three|four|five|six|ten|other|second)\s+days?"),
        ("gap", r"(?:every|each)\s+(?P<half>half(?:\s+an)?)\s+hour|(?P<hourly>hourly)"
                r"|(?:every|each)\s+(?:(?P<n>\d+|two|three|four|five|six|ten|other|second)\s*)?"
                r"(?P<unit>seconds?|secs?|minutes?|mins?|m|hours?|hrs?|h)"),
        ("month", r"(?:on\s+)?(?:the\s+)?(?P<n>\d{1,2})(?:st|nd|rd|th)?(?:\s+day)?\s+of\s+"
                  r"(?:every|each|the)\s+month"),
        ("month", r"(?:on\s+)?(?:the\s+)?(?P<last>last)\s+day\s+of\s+(?:every|each|the)\s+month"),
        ("month", r"(?:(?:every|each)\s+month|monthly)"
                  r"(?:\s+on\s+(?:the\s+|day\s+)?(?:(?P<n>\d{1,2})(?:st|nd|rd|th)?"
                  r"|(?P<last>last(?:\s+day)?)))?"),
        ("workdays", r"(?:(?:every|each)\s+(?:week|work(?:ing)?\s*)day|on\s+weekdays|weekdays)"
                     rf"{_PART}"),
        ("weekend", r"(?:every|each)\s+weekend|on\s+weekends|weekends"),
        ("weekly", rf"(?:(?:every|each)\s+week\s+on|weekly\s+on|every|each)\s+"
                   rf"(?P<days>{_DAY}s?(?:{_AND}{_DAY}s?)*){_PART}"),
        ("weekly", rf"(?:on\s+)?(?P<days>{_DAY}s(?:{_AND}{_DAY}s)*){_PART}"),
        ("week", r"(?:every|each)\s+week|weekly"),
        ("daily", rf"(?:(?:every|each)\s*day|daily){_PART}"
                  r"|(?:every|each)\s+(?P<alone>morning|afternoon|evening|night)"),
        ("after", rf"(?:in|after)\s+(?P<amounts>{_AMOUNT}(?:(?:{_AND}|\s+)?{_AMOUNT})*)"
                  r"(?:\s+from\s+now)?"),
        ("near", rf"(?P<near>day\s+after\s+tomorrow|tomorrow|today|tonight){_PART}"),
        ("date", r"(?:on\s+)?(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})"),
        ("date", rf"(?:on\s+)?(?:the\s+)?(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?"
                 rf"(?P<month>{_MONTH})(?:,?\s+(?P<y>\d{{4}}))?"),
        ("date", rf"(?:on\s+)?(?P<month>{_MONTH})\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?"
                 rf"(?:,?\s+(?P<y>\d{{4}}))?"),
        ("slashes", r"(?:on\s+)?(?P<a>\d{1,2})[/.-](?P<b>\d{1,2})[/.-](?P<y>\d{4})"),
        ("weekday", rf"(?:on|next|this|coming)\s+(?:next\s+)?(?P<day>{_DAY}){_PART}"),
    )
]  # fmt: skip


def read_when(text: str, now: float) -> Reading:
    """Find the words about time. The first kind in the list above that fits is taken."""
    form, found = next(
        ((name, match) for name, pattern in _FORMS if (match := pattern.search(text))), ("", None)
    )
    # A date such as 2026-12-05 must not be taken for a time.
    others = text if found is None else _blank(text, found.span())
    clock = _TIME.search(others) if form not in {"gap", "after"} else None
    if found is None and clock is None:
        return Reading(_tidy(text), missing="when")
    spans = sorted(m.span() for m in (found, clock) if m is not None)
    rest = text
    for span in reversed(spans):
        rest = f"{rest[: span[0]]} {rest[span[1] :]}"
    phrase = " ".join(text[start:end].strip() for start, end in spans)
    try:
        plan = _plan(form, found, clock[0] if clock else "", now)
    except _Missing as exc:
        return Reading(_tidy(rest), phrase, missing=exc.what)
    except _Wrong as exc:
        return Reading(_tidy(rest), phrase, problem=str(exc))
    return Reading(_tidy(rest), phrase, plan)


class _Missing(Exception):
    def __init__(self, what: Missing) -> None:
        super().__init__(what)
        self.what = what


class _Wrong(Exception):
    pass


def _plan(form: str, found: re.Match[str] | None, clock: str, now: float) -> Plan:
    here = datetime.fromtimestamp(now)
    today = here.date()
    got = found.groupdict() if found else {}
    amount = _number(got.get("n") or "1")
    if form == "gap":
        return _gap(got, amount, now)
    if form == "after":
        seconds = _seconds(got["amounts"] or "")
        if not 0 < seconds <= 366 * 86400:
            raise _Wrong("That is too long from now. Give a date instead.")
        return Once(at=now + seconds)

    near = (got.get("near") or "").lower()
    part = (got.get("part") or got.get("alone") or ("tonight" if near == "tonight" else "")).lower()

    def times() -> tuple[str, ...]:
        read = _read_times(clock, part)
        if not read:
            raise _Missing("time")
        return read

    match form:
        case "daily":
            return Daily(times=times(), start=today)
        case "workdays":
            return Daily(times=times(), days=(0, 1, 2, 3, 4), start=today)
        case "weekend":
            return Daily(times=times(), days=(5, 6), start=today)
        case "weekly":
            names = re.findall(_DAY, got["days"] or "", re.I)
            return Daily(
                times=times(), days=tuple(sorted({_weekday(n) for n in names})), start=today
            )
        case "week":
            raise _Missing("weekday")
        case "weeks":
            if not got.get("day"):
                raise _Missing("weekday")
            _check(1 <= amount <= 52, "Choose 1 to 52 weeks.")
            first = _coming(_weekday(got["day"] or ""), times(), now)
            return Daily(times=times(), step=7 * amount, start=first)
        case "days":
            _check(1 <= amount <= 366, "Choose 1 to 366 days.")
            first = today if any(_at(today, t) > now for t in times()) else today + timedelta(1)
            return Daily(times=times(), step=amount, start=first)
        case "month":
            if not got.get("last") and not got.get("n"):
                raise _Missing("month day")
            day = 31 if got.get("last") else amount
            _check(1 <= day <= 31, "The day of the month is 1 to 31.")
            return Monthly(times=times(), day=day)
        case "weekday":
            return _once(_coming(_weekday(got["day"] or ""), times(), now), times(), now)
        case "near":
            ahead = {"tomorrow": 1, "today": 0, "tonight": 0}.get(near, 2)
            return _once(today + timedelta(days=ahead), times(), now)
        case "date" | "slashes":
            return _once(_date(form, got, today), times(), now)
        case _:
            first = today if _at(today, times()[0]) > now else today + timedelta(days=1)
            return _once(first, times(), now)


def _gap(got: dict[str, str | None], amount: int, now: float) -> Every:
    if got.get("half"):
        seconds = 1800
    elif got.get("hourly"):
        seconds = 3600
    else:
        seconds = amount * _unit(got["unit"] or "")
    _check(seconds >= MIN_GAP, "The shortest gap is one minute.")
    _check(seconds <= 366 * 86400, "That gap is too long. Give a date instead.")
    return Every(seconds=seconds, start=now)


def _once(day: date, times: tuple[str, ...], now: float) -> Once:
    _check(len(times) == 1, "A task that runs once takes one time.")
    moment = _at(day, times[0])
    _check(moment > now, f"{moment_text(moment)} has passed already.")
    return Once(at=moment)


def _date(form: str, got: dict[str, str | None], today: date) -> date:
    year = int(got.get("y") or today.year)
    if form == "slashes":
        a, b = int(got["a"] or 0), int(got["b"] or 0)
        _check(a > 12 or b > 12 or a == b, f"Is that day {a} or day {b}? Write it as {year}-12-31.")
        day, month = (a, b) if a > 12 or a == b else (b, a)
    else:
        day = int(got["d"] or 0)
        name = (got.get("month") or "").title()[:3]
        month = MONTHS.index(name) + 1 if name else int(got["m"] or 0)
    try:
        found = date(year, month, day)
        if not got.get("y") and found < today:
            found = date(year + 1, month, day)
    except ValueError:
        raise _Wrong("There is no such date.") from None
    return found


def _coming(weekday: int, times: tuple[str, ...], now: float) -> date:
    today = datetime.fromtimestamp(now).date()
    day = today + timedelta(days=(weekday - today.weekday()) % 7)
    return day if any(_at(day, t) > now for t in times) else day + timedelta(days=7)


def _read_times(text: str, part: str) -> tuple[str, ...]:
    if not text:
        return (f"{_PART_HOURS[part]:02}:00",) if part else ()
    found = []
    for match in re.finditer(
        r"noon|midnight|(\d{1,2})(?:[:.](\d{2}))?\s*(?:([ap])\.?m\b)?", text, re.I
    ):
        word = match[0].lower()
        if word in {"noon", "midnight"}:
            found.append("12:00" if word == "noon" else "00:00")
            continue
        hour, minute, half = int(match[1]), int(match[2] or 0), (match[3] or "").lower()
        if half:
            _check(1 <= hour <= 12, f"{match[0].strip()}m is not a time.")
            hour = hour % 12 + (12 if half == "p" else 0)
        elif part not in {"", "morning"} and hour < 12:
            hour += 12  # "tonight at 9"
        _check(hour < 24 and minute < 60, f"{match[0].strip()} is not a time. Use 9:30 or 21:30.")
        found.append(f"{hour:02}:{minute:02}")
    return tuple(dict.fromkeys(found))


def _seconds(text: str) -> int:
    total = 0.0
    number_words = r"half\s+an?|an?|one|two|three|four|five|six|ten"
    pattern = rf"(?<![a-z])(?:(\d+)\s*|({number_words})\s+)({_UNIT})(?![a-z])"
    for digits, word, unit in re.findall(pattern, text, re.I):
        amount = digits or word
        number = 0.5 if amount.lower().startswith("half") else _number(amount)
        total += number * _unit(unit)
    return round(total)


def _unit(name: str) -> int:
    return {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[name[0].lower()]


def _number(word: str) -> int:
    return int(word) if word.isdigit() else _WORDS.get(word.lower(), 0)


def _weekday(name: str) -> int:
    return DAYS.index(name[:3].title())


def _check(good: bool, problem: str) -> None:
    if not good:
        raise _Wrong(problem)


def _blank(text: str, span: tuple[int, int]) -> str:
    return text[: span[0]] + " " * (span[1] - span[0]) + text[span[1] :]


def _tidy(text: str) -> str:
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text).strip(" ,;:-")
    return re.sub(r"^(?:to|that|and|then)\s+", "", text, flags=re.I)
