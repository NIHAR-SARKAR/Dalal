"""Saved conversations, in one SQLite file."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter, ValidationError

from dalal.core.context import Session
from dalal.core.messages import TextBlock, ToolCallBlock, ToolResultBlock

_VERSION = 1
_TITLE = 80
_MIN_ID = 4
_adapter = TypeAdapter(Session)
_COLUMNS = "id, folder, provider, model, title, created, updated"


class SessionError(Exception):
    """A storage problem with a message fit to show the user."""


@dataclass(frozen=True)
class SessionInfo:
    id: str
    folder: str
    provider: str
    model: str
    title: str = ""
    created: float = 0.0
    updated: float = 0.0


class SessionStore:
    def __init__(self, path: Path, *, redact: Callable[[str], str] = lambda text: text) -> None:
        self._path = path
        self._redact = redact

    def save(self, session: Session, info: SessionInfo) -> None:
        """Insert or replace a conversation. Does nothing while it is empty."""
        if not session.messages:
            return
        data = _adapter.dump_python(session, mode="json")
        clean = _redacted(data, self._redact)
        now = time.time()
        title = self._redact(info.title or session.last_request)
        title = " ".join(title.split())[:_TITLE]
        with self._open() as db:
            db.execute(
                f"INSERT INTO sessions ({_COLUMNS}, data) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET provider = excluded.provider, "
                "model = excluded.model, updated = excluded.updated, data = excluded.data",
                (
                    *(session.id, info.folder, info.provider, info.model, title, now, now),
                    json.dumps(clean, ensure_ascii=False),
                ),
            )

    def load(self, session_id: str) -> tuple[Session, SessionInfo]:
        """Load by id, or by the first few characters of one."""
        prefix = session_id.strip().lower()
        if len(prefix) < _MIN_ID or not prefix.isalnum():
            raise SessionError(f"Give at least {_MIN_ID} characters of the session id.")
        with self._open() as db:
            rows = db.execute(
                f"SELECT {_COLUMNS}, data FROM sessions WHERE id LIKE ? LIMIT 2", (prefix + "%",)
            ).fetchall()
        if not rows:
            raise SessionError(f"No session starts with {session_id}.")
        if len(rows) > 1:
            raise SessionError(f"More than one session starts with {session_id}.")
        *columns, data = rows[0]
        try:
            return _adapter.validate_json(data), SessionInfo(*columns)
        except ValidationError as exc:
            raise SessionError(f"Session {session_id} is damaged and cannot be read.") from exc

    def list(self, folder: Path | None = None) -> list[SessionInfo]:
        """Newest first."""
        query = f"SELECT {_COLUMNS} FROM sessions"
        values: tuple[str, ...] = ()
        if folder is not None:
            query += " WHERE folder = ?"
            values = (str(folder),)
        with self._open() as db:
            rows = db.execute(f"{query} ORDER BY updated DESC", values).fetchall()
        return [SessionInfo(*row) for row in rows]

    @contextlib.contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            if not self._path.exists():
                # Conversations are private: create the file readable by its owner only.
                os.close(os.open(self._path, os.O_CREAT | os.O_WRONLY, 0o600))
            with contextlib.closing(sqlite3.connect(self._path, timeout=10)) as db, db:
                (version,) = db.execute("PRAGMA user_version").fetchone()
                if version > _VERSION:
                    raise SessionError(f"{self._path} was made by a newer version of dalal.")
                if version == 0:
                    db.execute(
                        "CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, "
                        "folder TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, "
                        "title TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL, "
                        "data TEXT NOT NULL)"
                    )
                    db.execute(f"PRAGMA user_version = {_VERSION}")
                yield db
        except (sqlite3.Error, OSError) as exc:
            raise SessionError(f"Cannot use {self._path}: {exc}") from exc


def _redacted(data: dict[str, Any], redact: Callable[[str], str]) -> dict[str, Any]:
    """Remove keys from everything except opaque blocks, which cannot be edited."""

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            return redact(value)
        if isinstance(value, list):
            return [clean(v) for v in value]
        if isinstance(value, dict):
            return (
                value if value.get("type") == "opaque" else {k: clean(v) for k, v in value.items()}
            )
        return value

    result: dict[str, Any] = clean(data)
    if result != data:
        # Opaque blocks are tied to the original text, and may repeat the key.
        for message in result["messages"]:
            message["blocks"] = [b for b in message["blocks"] if b["type"] != "opaque"]
        result["messages"] = [m for m in result["messages"] if m["blocks"]]
    return result


def export_markdown(session: Session, info: SessionInfo) -> str:
    out = [f"# {info.title or 'Session'}", "", f"Folder: {info.folder}", f"Model: {info.model}"]
    for message in session.messages:
        for block in message.blocks:
            match block:
                case TextBlock():
                    who = "You" if message.role == "user" else "Dalal"
                    out += ["", f"## {who}", "", block.text]
                case ToolCallBlock():
                    arguments = json.dumps(block.args, indent=2, ensure_ascii=False)
                    out += ["", f"### Tool: {block.name}", "", _fenced(arguments, "json")]
                case ToolResultBlock():
                    out += ["", "Failed:" if block.is_error else "Result:", ""]
                    out.append(_fenced(block.content))
                case _:
                    pass
    return "\n".join(out) + "\n"


def _fenced(text: str, language: str = "") -> str:
    fence = "```"
    while fence in text:
        fence += "`"
    return f"{fence}{language}\n{text}\n{fence}"
