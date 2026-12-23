"""A release needs the same version everywhere."""

from __future__ import annotations

import tomllib
from pathlib import Path

from dalal import __version__


def test_versions_match() -> None:
    project = Path(__file__).parents[1] / "pyproject.toml"
    assert tomllib.loads(project.read_text(encoding="utf-8"))["project"]["version"] == __version__
