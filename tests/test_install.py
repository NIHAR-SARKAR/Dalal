"""The install script for Linux and macOS, with a pretended computer and a local download."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "install.sh"
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Windows uses install.ps1")


def install(
    tmp_path: Path,
    system: str,
    cpu: str,
    *,
    bits: str = "64",
    kind: str = "GNU/Linux",
    old: bool = False,
) -> subprocess.CompletedProcess[str]:
    tools, release = tmp_path / "tools", tmp_path / "release"
    tools.mkdir()
    release.mkdir()
    uname = f'case "$1" in -s) echo {system} ;; -m) echo {cpu} ;; -o) echo {kind} ;; esac'
    for name, body in (("uname", uname), ("getconf", f"echo {bits}")):
        (tools / name).write_text(f"#!/bin/sh\n{body}\n")
        (tools / name).chmod(0o755)
    (tmp_path / "bin").mkdir()
    sums = []
    for name in ("linux-x64", "linux-arm64", "macos-x64"):
        (release / f"dalal-{name}").write_text(f"#!/bin/sh\necho {name}\n")
        digest = hashlib.sha256((release / f"dalal-{name}").read_bytes()).hexdigest()
        sums.append(f"{digest}  dalal-{name}\n")
        if not old:
            (release / f"dalal-{name}.sha256").write_text(sums[-1])
    if old:
        (release / "SHA256SUMS").write_text("".join(sums))
    env = {
        "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "DALAL_INSTALL_URL": release.as_uri(),
        "DALAL_INSTALL_DIR": str(tmp_path / "bin"),
    }
    return subprocess.run(["sh", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize(
    ("system", "cpu", "program"),
    [
        ("Linux", "x86_64", "linux-x64"),
        ("Linux", "aarch64", "linux-arm64"),
        ("Linux", "arm64", "linux-arm64"),
        ("Darwin", "x86_64", "macos-x64"),
    ],
)
def test_the_right_program_is_installed(
    tmp_path: Path, system: str, cpu: str, program: str
) -> None:
    done = install(tmp_path, system, cpu)
    assert done.returncode == 0, done.stderr
    installed = tmp_path / "bin" / "dalal"
    assert subprocess.run([installed], capture_output=True, text=True).stdout == f"{program}\n"


@pytest.mark.parametrize(
    ("cpu", "bits", "kind", "problem"),
    [
        ("armv7l", "32", "GNU/Linux", "64-bit"),
        ("aarch64", "32", "GNU/Linux", "64-bit"),  # 64-bit kernel, as on older Raspberry Pi OS
        ("aarch64", "64", "Android", "Android"),
        ("arm64", "64", "Darwin", "uv tool install"),
        ("riscv64", "64", "GNU/Linux", "no build for riscv64"),
    ],
)
def test_other_computers_get_a_clear_answer(
    tmp_path: Path, cpu: str, bits: str, kind: str, problem: str
) -> None:
    system = "Darwin" if kind == "Darwin" else "Linux"
    done = install(tmp_path, system, cpu, bits=bits, kind=kind)
    assert done.returncode == 1 and problem in done.stderr
    assert not list((tmp_path / "bin").iterdir())


def test_a_release_with_one_list_of_checksums(tmp_path: Path) -> None:
    done = install(tmp_path, "Linux", "x86_64", old=True)
    assert done.returncode == 0, done.stderr


def test_a_changed_download_is_not_installed(tmp_path: Path) -> None:
    install(tmp_path, "Linux", "x86_64")
    release, folder = tmp_path / "release", tmp_path / "other"
    (release / "dalal-linux-x64").write_text("something else")
    env = {**os.environ, "DALAL_INSTALL_URL": release.as_uri(), "DALAL_INSTALL_DIR": str(folder)}
    env["PATH"] = f"{tmp_path / 'tools'}{os.pathsep}{env['PATH']}"
    script = ["sh", str(SCRIPT)]
    done = subprocess.run(script, env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and "checksum does not match" in done.stderr
    (release / "dalal-linux-x64").unlink()
    done = subprocess.run(script, env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and "can be missing in a new release" in done.stderr
    assert not folder.exists()
