"""Researches, the pages they read and their logs, in one SQLite file."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import uuid
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

from pydantic import ValidationError

from dalal.research.model import Plan, Research, ResearchError, Status, Step

_VERSION = 1
_TABLES = (
    "CREATE TABLE research (id TEXT PRIMARY KEY, data TEXT NOT NULL, status TEXT NOT NULL, "
    "created REAL NOT NULL, updated REAL NOT NULL, beat REAL NOT NULL, archived INTEGER NOT NULL)",
    "CREATE TABLE pages (research_id TEXT NOT NULL, number INTEGER NOT NULL, text TEXT NOT NULL, "
    "PRIMARY KEY (research_id, number))",
    "CREATE TABLE steps (number INTEGER PRIMARY KEY AUTOINCREMENT, research_id TEXT NOT NULL, "
    "round INTEGER NOT NULL, at REAL NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, "
    "detail TEXT NOT NULL)",
    "CREATE INDEX steps_of ON steps (research_id)",
)
_COLUMNS = "data, status, created, updated, beat, archived"
_OWN = {"status", "created", "updated", "beat", "archived"}


class ResearchStore:
    def __init__(self, path: Path, *, redact: Callable[[str], str] = lambda text: text) -> None:
        self._path = path
        self._redact = redact

    # --- researches ---

    def list(self, *, archived: bool = False) -> list[Research]:
        """Newest first."""
        if not self._path.exists():
            return []
        with self._open() as db:
            rows = db.execute(
                f"SELECT {_COLUMNS} FROM research WHERE archived = ? ORDER BY created DESC",
                (archived,),
            ).fetchall()
        return [_research(row) for row in rows]

    def add(self, topic: str, description: str, plan: Plan, now: float) -> Research:
        topic, description = self._redact(topic).strip(), self._redact(description).strip()
        if not topic:
            raise ResearchError("A research needs a topic.")
        research = Research(
            id=uuid.uuid4().hex[:8],
            topic=topic,
            description=description,
            plan=plan,
            created=now,
            updated=now,
        )
        with self._open() as db:
            db.execute(
                f"INSERT INTO research (id, {_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (research.id, self._data(research), research.status, now, now, 0, False),
            )
        return research

    def get(self, research_id: str) -> Research:
        with self._open() as db:
            row = db.execute(
                f"SELECT {_COLUMNS} FROM research WHERE id = ?", (research_id,)
            ).fetchone()
        if row is None:
            raise ResearchError("There is no such research. It may have been deleted.")
        return _research(row)

    def find(self, text: str) -> Research:
        """By id, or by a part of the topic."""
        wanted = " ".join(text.casefold().split())
        everything = [*self.list(), *self.list(archived=True)]
        for matches in (
            [r for r in everything if r.id == wanted],
            [r for r in everything if " ".join(r.topic.casefold().split()) == wanted],
            [r for r in everything if wanted and wanted in " ".join(r.topic.casefold().split())],
        ):
            if len(matches) == 1:
                return matches[0]
            if matches:
                names = ", ".join(f"{r.id} ({r.topic[:40]})" for r in matches[:6])
                raise ResearchError(f"Several fit {text!r}. Use the id: {names}.")
        raise ResearchError(f"There is no research called {text!r}.")

    def begin(self, research_id: str, now: float) -> Research:
        """Take it for this program. Raises if another one works on it."""
        research = self.get(research_id)
        with self._open() as db:
            (status, beat) = db.execute(
                "SELECT status, beat FROM research WHERE id = ?", (research_id,)
            ).fetchone() or ("", 0)
            current = research.model_copy(update={"status": status, "beat": beat})
            if current.is_running(now):
                raise ResearchError("Another Dalal is working on this research.")
            db.execute(
                "UPDATE research SET status = 'running', beat = ?, updated = ? WHERE id = ?",
                (now, now, research_id),
            )
        return self.get(research_id)

    def beat(self, research_id: str, now: float) -> None:
        with self._open() as db:
            db.execute("UPDATE research SET beat = ? WHERE id = ?", (now, research_id))

    def save(self, research: Research, now: float, status: Status | None = None) -> None:
        if status is not None:
            research.status = status
        research.updated = now
        with self._open() as db:
            saved = db.execute(
                "UPDATE research SET data = ?, status = ?, updated = ? WHERE id = ?",
                (self._data(research), research.status, now, research.id),
            )
            if saved.rowcount != 1:
                raise ResearchError("This research was deleted.")

    def archive(self, research_id: str, archived: bool) -> None:
        with self._open() as db:
            db.execute("UPDATE research SET archived = ? WHERE id = ?", (archived, research_id))

    def delete(self, research_id: str) -> None:
        """Everything but the files of its reports."""
        with self._open() as db:
            db.execute("DELETE FROM research WHERE id = ?", (research_id,))
            db.execute("DELETE FROM pages WHERE research_id = ?", (research_id,))
            db.execute("DELETE FROM steps WHERE research_id = ?", (research_id,))

    def _data(self, research: Research) -> str:
        return self._redact(research.model_dump_json(exclude=_OWN))

    # --- pages and steps ---

    def keep_page(self, research_id: str, number: int, text: str) -> None:
        with self._open() as db:
            db.execute(
                "INSERT OR REPLACE INTO pages (research_id, number, text) VALUES (?, ?, ?)",
                (research_id, number, self._redact(text)),
            )

    def page(self, research_id: str, number: int) -> str:
        with self._open() as db:
            row = db.execute(
                "SELECT text FROM pages WHERE research_id = ? AND number = ?",
                (research_id, number),
            ).fetchone()
        return row[0] if row else ""

    def log(self, research_id: str, step: Step) -> Step:
        step = step.model_copy(
            update={"text": self._redact(step.text), "detail": self._redact(step.detail)}
        )
        with self._open() as db:
            db.execute(
                "INSERT INTO steps (research_id, round, at, kind, text, detail) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (research_id, step.round, step.at, step.kind, step.text, step.detail),
            )
        return step

    def steps(self, research_id: str) -> Sequence[Step]:
        with self._open() as db:
            rows = db.execute(
                "SELECT round, at, kind, text, detail FROM steps WHERE research_id = ? "
                "ORDER BY number",
                (research_id,),
            ).fetchall()
        return [Step(round=r, at=at, kind=k, text=t, detail=d) for r, at, k, t, d in rows]

    @contextlib.contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        """One transaction that nobody else can come between."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            if not self._path.exists():
                os.close(os.open(self._path, os.O_CREAT | os.O_WRONLY, 0o600))
            with contextlib.closing(
                sqlite3.connect(self._path, timeout=10, isolation_level=None)
            ) as db:
                db.execute("BEGIN IMMEDIATE")
                (version,) = db.execute("PRAGMA user_version").fetchone()
                if version > _VERSION:
                    raise ResearchError(f"{self._path} was made by a newer version of dalal.")
                if version == 0:
                    for table in _TABLES:
                        db.execute(table)
                    db.execute(f"PRAGMA user_version = {_VERSION}")
                yield db
                db.execute("COMMIT")
        except (sqlite3.Error, OSError) as exc:
            raise ResearchError(f"Cannot use {self._path}: {exc}") from exc


def _research(row: tuple[object, ...]) -> Research:
    data, status, created, updated, beat, archived = row
    try:
        research = Research.model_validate_json(_with_times(str(data)))
    except (ValueError, ValidationError) as exc:
        raise ResearchError("A saved research is damaged and cannot be read.") from exc
    return research.model_copy(
        update={
            "status": status,
            "created": created,
            "updated": updated,
            "beat": beat,
            "archived": bool(archived),
        }
    )


def _with_times(data: str) -> str:
    """The times have columns of their own, and the model wants them."""
    return '{"created": 0, "updated": 0, ' + data.lstrip()[1:]
