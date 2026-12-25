"""Asks a text classification service whether a text gives orders to a model.

The format is that of Hugging Face, which many models and small servers of your own understand:
`{"inputs": text}` is answered with `[[{"label": "INJECTION", "score": 0.98}, ...]]`.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from typing import Any

from dalal.core.guard import ClassifierError, Guard
from dalal.loading import finished, in_background
from dalal.storage.config import SecuritySettings

_SECONDS = 15
_PART_CHARS = 1_800
"""Such models read about 500 tokens and cut off the rest without saying so."""
_MOST_PARTS = 8
_ORDERS = {"INJECTION", "LABEL_1", "JAILBREAK", "MALICIOUS", "UNSAFE"}
_HARMLESS = {"SAFE", "LABEL_0", "BENIGN", "LEGIT"}


class HttpClassifier:
    """Implements Classifier."""

    def __init__(self, url: str, key: Callable[[], str] = lambda: "") -> None:
        self._url = url
        self._key = key

    async def score(self, text: str) -> float:
        await finished(in_background(_load))
        import httpx2

        key = self._key()
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        try:
            async with (
                asyncio.timeout(_SECONDS),
                # Redirects are not followed: they could take the text and the key elsewhere.
                httpx2.AsyncClient(headers=headers, timeout=_SECONDS) as http,
            ):
                answers = await asyncio.gather(
                    *(http.post(self._url, json={"inputs": p}) for p in _parts(text))
                )
        except TimeoutError as exc:
            raise ClassifierError("it took too long") from exc
        except httpx2.HTTPError as exc:
            raise ClassifierError(str(exc) or type(exc).__name__) from exc
        for answer in answers:
            if answer.status_code != 200:
                raise ClassifierError(f"it answered with status {answer.status_code}")
        try:
            return max(read_answer(answer.json()) for answer in answers)
        except ValueError as exc:
            raise ClassifierError(f"its answer makes no sense: {exc}") from exc


def _load() -> None:
    import httpx2  # noqa: F401


def _parts(text: str) -> list[str]:
    """Pieces that overlap a little. Of a very long text, the beginning and the end."""
    step = _PART_CHARS - 200
    parts = [text[i : i + _PART_CHARS] for i in range(0, max(1, len(text) - 200), step)]
    if len(parts) > _MOST_PARTS:
        half = _MOST_PARTS // 2
        parts = parts[:half] + parts[-half:]
    return parts


def read_answer(data: Any) -> float:
    """How sure the service is that these are orders. Raises ValueError."""
    while isinstance(data, list) and data and isinstance(data[0], list):
        data = data[0]
    if not isinstance(data, list) or not data:
        raise ValueError("no list of labels")
    found: list[tuple[float, str]] = []
    for entry in data:
        score = entry.get("score") if isinstance(entry, dict) else None
        if isinstance(score, bool) or not isinstance(score, int | float) or not 0 <= score <= 1:
            raise ValueError("no score from 0 to 1")
        found.append((float(score), str(entry.get("label", "")).upper()))
    score, label = max(found)
    if label in _ORDERS:
        return score
    if label in _HARMLESS:
        return 1 - score
    raise ValueError(f"unknown label {label[:40]!r}")


def set_guard(guard: Guard, saved: SecuritySettings) -> Guard:
    """Make the check follow the settings, also in the middle of a chat."""
    guard.enabled, guard.threshold = saved.enabled, saved.threshold
    variable = saved.classifier_key_env
    guard.classifier = (
        HttpClassifier(saved.classifier_url, lambda: os.environ.get(variable, ""))
        if saved.classifier_url
        else None
    )
    return guard
