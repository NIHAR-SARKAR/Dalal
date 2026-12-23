from __future__ import annotations

import runpy
from pathlib import Path

import pytest
import yaml

build = runpy.run_path(str(Path(__file__).parents[1] / "scripts" / "build_manifests.py"))["build"]
FILES = ("macos-arm64", "macos-x64", "linux-arm64", "linux-x64", "windows-x64.exe")
SUMS = "".join(f"{str(n) * 63}a  dalal-{name}\n" for n, name in enumerate(FILES))


def test_manifests() -> None:
    files = build("someone/dalal", "v1.2.3", SUMS)
    formula = files["dalal.rb"]
    url = "https://github.com/someone/dalal/releases/download/v1.2.3"
    for number, name in enumerate(FILES[:4]):
        assert f'url "{url}/dalal-{name}"\n      sha256 "{str(number) * 63}a"' in formula
    assert "#{bin}/dalal info" in formula
    installer = yaml.safe_load(files["someone.Dalal.installer.yaml"])
    assert installer["Installers"][0]["InstallerSha256"] == "4" * 63 + "A"
    assert installer["Installers"][0]["InstallerUrl"] == f"{url}/dalal-windows-x64.exe"
    assert yaml.safe_load(files["someone.Dalal.locale.en-US.yaml"])["License"] == "MIT"
    assert len(files) == 4


def listed(*systems: str) -> dict[str, str]:
    lines = SUMS.splitlines(keepends=True)
    sums = "".join(line for line in lines if any(name in line for name in systems))
    files: dict[str, str] = build("someone/dalal", "v1.2.3", sums)
    return files


def test_each_platform_is_published_alone() -> None:
    assert len(listed("windows")) == 3 and "dalal.rb" not in listed("windows")
    assert listed("linux-arm64") == listed("macos") == {}
    assert set(listed("linux", "macos")) == {"dalal.rb"}


@pytest.mark.parametrize(
    ("repo", "tag", "sums"),
    [("x", "v1", SUMS), ("a/b", "main", SUMS), ("a/b", "v1", "nothing")],
)
def test_bad_input_stops_the_release(repo: str, tag: str, sums: str) -> None:
    with pytest.raises(SystemExit):
        build(repo, tag, sums)
