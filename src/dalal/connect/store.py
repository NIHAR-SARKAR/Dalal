"""What Dalal Connect has to know after a restart, in one SQLite file.

It holds who talks in which saved chat, which messages were handled, and what a running gateway
says about itself. The conversations are in the store for all chats.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import time
from collections.abc import Iterator
from dataclasses import astuple, dataclass, field
from pathlib import Path
from typing import Any

from dalal.connect.models import Address, ConnectError

ALIVE = 15.0
"""Seconds without a sign of life after which a gateway counts as gone."""
_VERSION = 1
_SEEN_SECONDS = 7 * 86_400.0
_REFUSED = 50
_TABLES = (
    "CREATE TABLE talks (key TEXT PRIMARY KEY, session TEXT NOT NULL, mode TEXT NOT NULL, "
    "profile TEXT NOT NULL, updated REAL NOT NULL)",
    "CREATE TABLE chats (session TEXT PRIMARY KEY, key TEXT NOT NULL, updated REAL NOT NULL)",
    "CREATE TABLE seen (id TEXT PRIMARY KEY, at REAL NOT NULL)",
    "CREATE TABLE refused (channel TEXT, user TEXT, name TEXT, chat TEXT, reason TEXT, "
    "at REAL NOT NULL, PRIMARY KEY (channel, user, chat))",
    "CREATE TABLE tasks (task TEXT PRIMARY KEY, channel TEXT, account TEXT, chat TEXT, "
    "thread TEXT, user TEXT, told TEXT NOT NULL)",
    "CREATE TABLE gateway (one INTEGER PRIMARY KEY CHECK (one = 1), id TEXT NOT NULL, "
    "beat REAL NOT NULL, state TEXT NOT NULL)",
    "CREATE TABLE orders (number INTEGER PRIMARY KEY, what TEXT NOT NULL)",
)


@dataclass(frozen=True)
class Talk:
    """What one conversation in a chat app goes on with."""

    session: str
    mode: str = ""
    profile: str = ""


@dataclass(frozen=True)
class Refused:
    channel: str
    user: str
    name: str
    chat: str
    """Only for group chats."""
    reason: str
    at: float


@dataclass(frozen=True)
class GatewayState:
    id: str
    beat: float
    state: dict[str, Any] = field(default_factory=dict)

    def is_alive(self, now: float) -> bool:
        return now - self.beat < ALIVE


class ConnectStore:
    def __init__(self, path: Path) -> None:
        self._path = path

    # --- conversations ---

    def talk(self, key: str) -> Talk | None:
        with self._open() as db:
            row = db.execute(
                "SELECT session, mode, profile FROM talks WHERE key = ?", (key,)
            ).fetchone()
        return Talk(*row) if row else None

    def save_talk(self, key: str, talk: Talk, now: float) -> None:
        with self._open() as db:
            db.execute(
                "INSERT OR REPLACE INTO talks VALUES (?, ?, ?, ?, ?)",
                (key, talk.session, talk.mode, talk.profile, now),
            )
            db.execute("INSERT OR REPLACE INTO chats VALUES (?, ?, ?)", (talk.session, key, now))

    def chats(self, key: str) -> list[str]:
        """The saved chats that belong to this conversation and no other, newest first."""
        with self._open() as db:
            rows = db.execute(
                "SELECT session FROM chats WHERE key = ? ORDER BY updated DESC, rowid DESC", (key,)
            ).fetchall()
        return [row[0] for row in rows]

    # --- messages ---

    def claim(self, message: str, now: float) -> bool:
        """Whether this message is new. Apps send one again if they are not sure it arrived."""
        with self._open() as db:
            db.execute("DELETE FROM seen WHERE at < ?", (now - _SEEN_SECONDS,))
            return (
                db.execute("INSERT OR IGNORE INTO seen VALUES (?, ?)", (message, now)).rowcount > 0
            )

    def refuse(self, refused: Refused) -> None:
        with self._open() as db:
            db.execute("INSERT OR REPLACE INTO refused VALUES (?, ?, ?, ?, ?, ?)", astuple(refused))
            db.execute(
                "DELETE FROM refused WHERE rowid NOT IN "
                "(SELECT rowid FROM refused ORDER BY at DESC LIMIT ?)",
                (_REFUSED,),
            )

    def refused(self) -> list[Refused]:
        with self._open() as db:
            rows = db.execute("SELECT * FROM refused ORDER BY at DESC").fetchall()
        return [Refused(*row) for row in rows]

    def forget_refused(self, channel: str, user: str) -> None:
        with self._open() as db:
            db.execute("DELETE FROM refused WHERE channel = ? AND user = ?", (channel, user))

    # --- scheduled tasks that were planned in a chat app ---

    def link_task(self, task: str, address: Address) -> None:
        with self._open() as db:
            db.execute(
                "INSERT OR REPLACE INTO tasks VALUES (?, ?, ?, ?, ?, ?, '')",
                (task, *astuple(address)),
            )

    def tasks(self) -> dict[str, tuple[Address, str]]:
        """For each task, who planned it, and the last run they were told about."""
        with self._open() as db:
            rows = db.execute(
                "SELECT task, channel, account, chat, thread, user, told FROM tasks"
            ).fetchall()
        return {row[0]: (Address(*row[1:6]), row[6]) for row in rows}

    def told(self, task: str, run: str) -> None:
        with self._open() as db:
            db.execute("UPDATE tasks SET told = ? WHERE task = ?", (run, task))

    def unlink_task(self, task: str) -> None:
        with self._open() as db:
            db.execute("DELETE FROM tasks WHERE task = ?", (task,))

    # --- the gateway, and what other programs want from it ---

    def begin(self, id: str, state: dict[str, Any], now: float) -> bool:
        """Become the one gateway. False if there is one already."""
        with self._open() as db:
            row = db.execute("SELECT id, beat FROM gateway").fetchone()
            if row is not None and row[0] != id and now - row[1] < ALIVE:
                return False
            db.execute("DELETE FROM orders")
            db.execute(
                "INSERT OR REPLACE INTO gateway VALUES (1, ?, ?, ?)", (id, now, json.dumps(state))
            )
        return True

    def beat(self, id: str, state: dict[str, Any], now: float) -> list[str] | None:
        """Say that it is alive, and take the orders. None if another gateway took over."""
        with self._open() as db:
            done = db.execute(
                "UPDATE gateway SET beat = ?, state = ? WHERE id = ?", (now, json.dumps(state), id)
            )
            if done.rowcount != 1:
                return None
            orders = [r[0] for r in db.execute("SELECT what FROM orders ORDER BY number")]
            db.execute("DELETE FROM orders")
        return orders

    def end(self, id: str) -> None:
        with self._open() as db:
            db.execute("DELETE FROM gateway WHERE id = ?", (id,))

    def gateway(self) -> GatewayState | None:
        with self._open() as db:
            row = db.execute("SELECT id, beat, state FROM gateway").fetchone()
        return GatewayState(row[0], row[1], json.loads(row[2])) if row else None

    def running(self) -> GatewayState | None:
        found = self.gateway()
        return found if found is not None and found.is_alive(time.time()) else None

    def order(self, what: str) -> None:
        with self._open() as db:
            db.execute("INSERT INTO orders (what) VALUES (?)", (what,))

    @contextlib.contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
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
                    raise ConnectError(f"{self._path} was made by a newer version of dalal.")
                if version == 0:
                    for table in _TABLES:
                        db.execute(table)
                    db.execute(f"PRAGMA user_version = {_VERSION}")
                yield db
                db.execute("COMMIT")
        except (sqlite3.Error, OSError) as exc:
            raise ConnectError(f"Cannot use {self._path}: {exc}") from exc
