from __future__ import annotations

import runpy
from pathlib import Path

import pytest
import yaml

build = runpy.run_path(str(Path(__file__).parents[1] / "scripts" / "build_manifests.py"))["build"]
FILES = ("macos-arm64", "macos-x64", "linux-x64", "windows-x64.exe")
SUMS = "".join(f"{str(n) * 63}a  dalal-{name}\n" for n, name in enumerate(FILES))


def test_manifests() -> None:
    files = build("someone/dalal", "v1.2.3", SUMS)
    formula = files["dalal.rb"]
    url = "https://github.com/someone/dalal/releases/download/v1.2.3"
    for number, name in enumerate(FILES[:3]):
        assert f'url "{url}/dalal-{name}"\n      sha256 "{str(number) * 63}a"' in formula
    assert "#{bin}/dalal info" in formula
    installer = yaml.safe_load(files["someone.Dalal.installer.yaml"])
    assert installer["Installers"][0]["InstallerSha256"] == "3" * 63 + "A"
    assert installer["Installers"][0]["InstallerUrl"] == f"{url}/dalal-windows-x64.exe"
    assert yaml.safe_load(files["someone.Dalal.locale.en-US.yaml"])["License"] == "MIT"
    assert len(files) == 4


def test_a_release_can_start_without_the_macos_programs() -> None:
    sums = "".join(line for line in SUMS.splitlines(keepends=True) if "macos" not in line)
    files = build("someone/dalal", "v1.2.3", sums)
    assert len(files) == 3 and "dalal.rb" not in files


@pytest.mark.parametrize(
    ("repo", "tag", "sums"),
    [("x", "v1", SUMS), ("a/b", "main", SUMS), ("a/b", "v1", SUMS.replace("linux", "beos"))],
)
def test_bad_input_stops_the_release(repo: str, tag: str, sums: str) -> None:
    with pytest.raises(SystemExit):
        build(repo, tag, sums)
