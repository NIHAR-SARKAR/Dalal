"""Reading times from ordinary words, and working out when a task runs next."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from dalal.scheduler.when import (
    Daily,
    Every,
    Monthly,
    Once,
    Plan,
    countdown,
    describe,
    next_after,
    read_when,
)

NOW = datetime(2026, 12, 24, 14, 30)  # a Thursday


def upcoming(plan: Plan, moment: float, until: float, limit: int = 500) -> list[float]:
    found: list[float] = []
    while len(found) < limit:
        following = next_after(plan, moment)
        if following is None or following > until:
            break
        found.append(following)
        moment = following
    return found


def at(*parts: int) -> float:
    return datetime(*parts).timestamp()  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("text", "plan", "rest"),
    [
        ("every day at 9 check my mail", "every day at 09:00", "check my mail"),
        ("check my mail daily at 9:30pm", "every day at 21:30", "check my mail"),
        ("each morning summarise the news", "every day at 09:00", "summarise the news"),
        ("every weekday at 18:00 and 20:15 stop", "every weekday at 18:00 and 20:15", "stop"),
        ("report on mondays and fridays at 8am", "every Mon, Fri at 08:00", "report"),
        ("every monday, wed & sunday at noon x", "every Mon, Wed, Sun at 12:00", "x"),
        ("every weekend at 10.15 water plants", "every Sat, Sun at 10:15", "water plants"),
        ("every 30 minutes ping the server", "every 30 minutes", "ping the server"),
        ("every hour look", "every hour", "look"),
        ("ping every half an hour", "every 30 minutes", "ping"),
        ("every other day at 7 run", "every 2 days at 07:00", "run"),
        ("every 2 weeks on friday at 17:00 pay", "every 2 weeks on Fri at 17:00", "pay"),
        ("on the 5th of every month at 10 pay rent", "5th of each month at 10:00", "pay rent"),
        ("every month on the last day at 9 bill", "last day of each month at 09:00", "bill"),
        ("remind me in 20 minutes to call", "once, Thu 24 Dec 2026 14:50", "remind me to call"),
        ("in 1 hour and 30 min stop", "once, Thu 24 Dec 2026 16:00", "stop"),
        ("in half an hour stop", "once, Thu 24 Dec 2026 15:00", "stop"),
        ("remind me tomorrow at 9 to call", "once, Fri 25 Dec 2026 09:00", "remind me to call"),
        ("tonight at 9 lock up", "once, Thu 24 Dec 2026 21:00", "lock up"),
        ("tomorrow evening lock up", "once, Fri 25 Dec 2026 18:00", "lock up"),
        ("at 9 call", "once, Fri 25 Dec 2026 09:00", "call"),
        ("call at 3pm", "once, Thu 24 Dec 2026 15:00", "call"),
        ("on monday at 8 call", "once, Mon 28 Dec 2026 08:00", "call"),
        ("next thursday at 8 call", "once, Thu 31 Dec 2026 08:00", "call"),
        ("2026-12-31 23:30 toast", "once, Thu 31 Dec 2026 23:30", "toast"),
        ("on 5 jan at 10:00 start", "once, Tue 5 Jan 2027 10:00", "start"),
        ("March 3rd, 2027 at 10am start", "once, Wed 3 Mar 2027 10:00", "start"),
        ("31/12/2026 at 8 x", "once, Thu 31 Dec 2026 08:00", "x"),
        ("check 5 files in src at 8pm", "once, Thu 24 Dec 2026 20:00", "check 5 files in src"),
        ("3 ideas about monday every day at 9", "every day at 09:00", "3 ideas about monday"),
    ],
)  # fmt: skip
def test_words(text: str, plan: str, rest: str) -> None:
    found = read_when(text, NOW.timestamp())
    assert found.plan is not None, found
    assert (describe(found.plan), found.rest) == (plan, rest)


@pytest.mark.parametrize(
    ("text", "missing", "answer", "plan"),
    [
        ("check my mail", "when", None, ""),
        ("version 2.5 of the 3 files, 100% done", "when", None, ""),
        ("mail me tomorrow", "time", "at 9", "once, Fri 25 Dec 2026 09:00"),
        ("mail me every day", "time", "at 7pm", "every day at 19:00"),
        ("mail me every week", "weekday", "on friday at 8", "every Fri at 08:00"),
        ("mail me monthly", "month day", "on the 3rd at 8", "3rd of each month at 08:00"),
    ],
)
def test_what_is_missing(text: str, missing: str, answer: str | None, plan: str) -> None:
    found = read_when(text, NOW.timestamp())
    assert found.missing == missing and found.plan is None
    if answer:
        complete = read_when(f"{found.phrase} {answer}", NOW.timestamp()).plan
        assert complete is not None and describe(complete) == plan


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("today at 9 x", "has passed"),
        ("every 10 seconds x", "one minute"),
        ("at 25:00 x", "not a time"),
        ("at 13pm x", "not a time"),
        ("on 30 feb at 9 x", "no such date"),
        ("05/06/2027 at 9 x", "Is that day 5 or day 6"),
        ("on the 40th of every month at 9", "1 to 31"),
        ("tomorrow at 9:00 and 10:00 x", "one time"),
    ],
)
def test_what_cannot_be(text: str, problem: str) -> None:
    assert problem in read_when(text, NOW.timestamp()).problem


def test_next_times() -> None:
    now = NOW.timestamp()
    gap = Every(seconds=1800, start=now)
    assert next_after(gap, now) == now + 1800
    assert next_after(gap, now + 4000) == now + 5400  # keeps its rhythm after a break
    assert next_after(Once(at=now), now) is None
    weekly = Daily(times=("18:00", "08:00"), days=(3,), start=NOW.date())
    assert upcoming(weekly, now, at(2027, 1, 1)) == [
        at(2026, 12, 24, 18), at(2026, 12, 31, 8), at(2026, 12, 31, 18),
    ]  # fmt: skip
    last = Monthly(times=("09:00",), day=31)
    assert upcoming(last, now, at(2027, 3, 1)) == [
        at(2026, 12, 31, 9), at(2027, 1, 31, 9), at(2027, 2, 28, 9),
    ]  # fmt: skip
    pairs = Daily(times=("09:00",), step=14, start=date(2026, 12, 25))
    assert upcoming(pairs, now, at(2027, 1, 20)) == [at(2026, 12, 25, 9), at(2027, 1, 8, 9)]


def test_countdown() -> None:
    texts = [countdown(s) for s in (0, 45, 90, 660, 3600, 11520, 187200)]
    assert texts == ["0s", "45s", "1m 30s", "11m", "1h", "3h 12m", "2d 4h"]
