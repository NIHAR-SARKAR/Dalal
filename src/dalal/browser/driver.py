"""Finds the two things that the browser tools need: Playwright's driver, and a browser.

The driver is part of the Playwright package. It is large, and a packaged program unpacks itself at
every start, so there the driver is left out and fetched once, when the user sets up the browser.
The build writes down where from, and the checksum (see scripts/build_binary.py).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Callable, Iterator, Mapping
from importlib import resources, util
from pathlib import Path

from dalal.tools.shell import clean_env

SOURCE = "driver.json"
_INSIDE = "playwright/driver/"
_INSTALL_SECONDS = 900
_NODE = "node.exe" if sys.platform == "win32" else "node"


class BrowserError(Exception):
    """A problem with the browser or a page, fit to show the user and the model."""


def packaged() -> bool:
    return bool(getattr(sys, "frozen", False))


def driver_folder(data: Path) -> Path | None:
    """The folder with the driver, or None if it has to be fetched. Does not import Playwright."""
    if packaged():
        folder = data / f"playwright-{source()['version']}" / "driver"
    else:
        spec = util.find_spec("playwright")
        if spec is None or spec.origin is None:
            return None
        folder = Path(spec.origin).parent / "driver"
    return folder if (folder / _NODE).is_file() else None


def source() -> dict[str, str]:
    """Where a packaged program gets the driver: `version`, `url` and `sha256`."""
    found: dict[str, str] = json.loads((resources.files(__package__) / SOURCE).read_text("utf-8"))
    return found


def fetch_driver(data: Path, progress: Callable[[float], None] = lambda part: None) -> None:
    """Download the driver, check it and unpack it. Takes a while, so call it in a thread."""
    import httpx2  # loads slowly

    wanted = source()
    target = data / f"playwright-{wanted['version']}"
    archive = data / f"driver.{os.getpid()}.tmp"
    unpacked = data / f"driver.{os.getpid()}"
    try:
        data.mkdir(parents=True, exist_ok=True)
        digest, done = hashlib.sha256(), 0
        with (
            httpx2.stream("GET", wanted["url"], follow_redirects=True, timeout=60) as response,
            archive.open("wb") as file,
        ):
            response.raise_for_status()
            size = int(response.headers.get("content-length") or 0)
            for block in response.iter_bytes(1 << 16):
                file.write(block)
                digest.update(block)
                done += len(block)
                progress(done / size if size else 0)
        if digest.hexdigest() != wanted["sha256"]:
            raise BrowserError("The download is damaged or was changed, so it was not used.")
        with zipfile.ZipFile(archive) as package:
            names = [n for n in package.namelist() if n.startswith(_INSIDE)]
            package.extractall(unpacked, names)
        (unpacked / _INSIDE / _NODE).chmod(0o755)
        shutil.rmtree(target, ignore_errors=True)
        (unpacked / "playwright").rename(target)
    except (httpx2.HTTPError, OSError, zipfile.BadZipFile) as exc:
        raise BrowserError(f"The browser part could not be fetched: {exc}") from exc
    finally:
        with contextlib.suppress(OSError):
            archive.unlink(missing_ok=True)
        shutil.rmtree(unpacked, ignore_errors=True)


def use_driver(folder: Path) -> None:
    """Make Playwright use this driver. It looks for `driver` next to its own `__init__.py`."""
    if packaged():
        import playwright
        from playwright._impl import transport

        playwright.__file__ = str(folder.parent / "__init__.py")
        # On Linux the driver would load the program's own libraries, which are not made for it.
        transport.get_driver_env = clean_env  # type: ignore[attr-defined]


# --- browsers ---


def find_browser(
    data: Path, *, system: str = sys.platform, env: Mapping[str, str] = os.environ
) -> Path | None:
    """A Chrome, Edge, Brave or Chromium of this computer, or the one that Dalal installed."""
    return next((path for path in _places(data, system, env) if path.is_file()), None)


def _places(data: Path, system: str, env: Mapping[str, str]) -> Iterator[Path]:
    if system == "win32":
        for program in (
            r"Google\Chrome\Application\chrome.exe",
            r"Microsoft\Edge\Application\msedge.exe",
            r"BraveSoftware\Brave-Browser\Application\brave.exe",
        ):
            for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
                if base := env.get(name):
                    yield Path(base) / program
    elif system == "darwin":
        for app in ("Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium"):
            for base in ("/Applications", f"{env.get('HOME', '')}/Applications"):
                yield Path(base) / f"{app}.app" / "Contents" / "MacOS" / app
    else:
        for name in (
            *("google-chrome-stable", "google-chrome", "microsoft-edge-stable", "microsoft-edge"),
            *("brave-browser", "chromium", "chromium-browser"),
        ):
            if found := shutil.which(name, path=env.get("PATH")):
                yield Path(found)
    own = data / "browsers"
    for pattern in (
        "chrome-win*/chrome.exe",
        "chrome-linux*/chrome",
        "chrome-mac*/*.app/**/MacOS/*",
    ):
        yield from sorted(own.glob(f"chromium-*/{pattern}"), reverse=True)


def install_browser(data: Path) -> None:
    """Download Chromium with Playwright's own installer. Takes a while, so call it in a thread."""
    folder = driver_folder(data)
    if folder is None:
        raise BrowserError("The browser part is missing.")
    env = clean_env() | {"PLAYWRIGHT_BROWSERS_PATH": str(data / "browsers")}
    command = [str(folder / _NODE), str(folder / "package" / "cli.js")]
    try:
        done = subprocess.run(
            [*command, "install", "--no-shell", "chromium"],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_INSTALL_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BrowserError(f"Chromium could not be installed: {exc}") from exc
    if done.returncode or find_browser(data) is None:
        said = (done.stderr or done.stdout).strip()[-400:]
        raise BrowserError(f"Chromium could not be installed. {said}")
