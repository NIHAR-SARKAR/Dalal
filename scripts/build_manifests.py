"""Write the winget manifests (needs the Windows program) and the Homebrew formula (all others).

python scripts/build_manifests.py --repo OWNER/REPO --tag v0.1.0 --sums SUMS --out OUT
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

DESCRIPTION = "Console AI agent and MCP client"
WINGET_SCHEMA = "1.10.0"

FORMULA = """\
class Dalal < Formula
  desc "{description}"
  homepage "https://github.com/{repo}"
  version "{version}"
  license "MIT"

  on_macos do
    on_arm do
      url "{url}/dalal-macos-arm64"
      sha256 "{macos_arm64}"
    end
    on_intel do
      url "{url}/dalal-macos-x64"
      sha256 "{macos_x64}"
    end
  end

  on_linux do
    on_arm do
      url "{url}/dalal-linux-arm64"
      sha256 "{linux_arm64}"
    end
    on_intel do
      url "{url}/dalal-linux-x64"
      sha256 "{linux_x64}"
    end
  end

  def install
    bin.install Dir["dalal-*"].first => "dalal"
  end

  test do
    assert_match version.to_s, shell_output("#{{bin}}/dalal info")
  end
end
"""

WINGET = {
    "": """\
# yaml-language-server: $schema=https://aka.ms/winget-manifest.version.{schema}.schema.json

PackageIdentifier: {package}
PackageVersion: {version}
DefaultLocale: en-US
ManifestType: version
ManifestVersion: {schema}
""",
    ".installer": """\
# yaml-language-server: $schema=https://aka.ms/winget-manifest.installer.{schema}.schema.json

PackageIdentifier: {package}
PackageVersion: {version}
InstallerType: portable
Commands:
- dalal
Installers:
- Architecture: x64
  InstallerUrl: {url}/dalal-windows-x64.exe
  InstallerSha256: {windows_x64}
ManifestType: installer
ManifestVersion: {schema}
""",
    ".locale.en-US": """\
# yaml-language-server: $schema=https://aka.ms/winget-manifest.defaultLocale.{schema}.schema.json

PackageIdentifier: {package}
PackageVersion: {version}
PackageLocale: en-US
Publisher: {owner}
PackageName: Dalal(agent)
PackageUrl: https://github.com/{repo}
License: MIT
LicenseUrl: https://github.com/{repo}/blob/{tag}/LICENSE
ShortDescription: {description}
Moniker: dalal
Tags:
- agent
- ai
- cli
- mcp
ManifestType: defaultLocale
ManifestVersion: {schema}
""",
}


def build(repo: str, tag: str, sums: str) -> dict[str, str]:
    """File names and contents, of what the listed programs allow: each platform is built alone."""
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", repo):
        raise SystemExit(f"not a GitHub repository: {repo}")
    if not re.fullmatch(r"v\d+(\.\d+)*[A-Za-z0-9.-]*", tag):
        raise SystemExit(f"not a version tag: {tag}")
    hashes = {}
    for line in sums.splitlines():
        found = re.fullmatch(r"([0-9a-f]{64})\s+\*?dalal-([a-z0-9-]+)(?:\.exe)?", line.strip())
        if found:
            hashes[found[2].replace("-", "_")] = found[1]
    if not hashes:
        raise SystemExit("the checksums list no program of Dalal")
    owner = repo.split("/")[0]
    package = f"{owner}.Dalal"
    values = {
        **hashes,
        "repo": repo,
        "tag": tag,
        "version": tag.removeprefix("v"),
        "url": f"https://github.com/{repo}/releases/download/{tag}",
        "owner": owner,
        "package": package,
        "description": DESCRIPTION,
        "schema": WINGET_SCHEMA,
    }
    files = {}
    if "windows_x64" in hashes:
        values["windows_x64"] = values["windows_x64"].upper()
        files = {f"{package}{part}.yaml": text.format(**values) for part, text in WINGET.items()}
    if {"macos_arm64", "macos_x64", "linux_arm64", "linux_x64"} <= set(hashes):
        files["dalal.rb"] = FORMULA.format(**values)
    return files


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--sums", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    options = parser.parse_args()
    files = build(options.repo, options.tag, options.sums.read_text(encoding="utf-8"))
    options.out.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (options.out / name).write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
