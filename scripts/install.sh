#!/bin/sh
# Installs the dalal program for Linux or macOS into ~/.local/bin.
#
#   DALAL_VERSION       a tag such as v0.1.0 (default: the latest release)
#   DALAL_INSTALL_DIR   where to put it
#   DALAL_INSTALL_URL   folder to download from, instead of GitHub
set -eu

REPO="NIHAR-SARKAR/Dalal"

fail() {
    printf 'install: %s\n' "$1" >&2
    exit 1
}

main() {
    case "$(uname -s)" in
    Linux) system=linux ;;
    Darwin) system=macos ;;
    *) fail "no build for $(uname -s). On Windows, use install.ps1." ;;
    esac
    case "$(uname -m)" in
    x86_64 | amd64) cpu=x64 ;;
    arm64 | aarch64) cpu=arm64 ;;
    armv*) fail "Dalal needs a 64-bit system, and this one is 32-bit ($(uname -m))" ;;
    *) fail "no build for $(uname -m)" ;;
    esac
    if [ "$system-$cpu" = macos-arm64 ]; then
        fail "no build for this Mac. Install it with uv: uv tool install git+https://github.com/$REPO"
    fi
    if [ "$system" = linux ]; then
        [ "$(uname -o 2>/dev/null)" != Android ] ||
            fail "no build for Android itself. In Termux, run this inside a Linux system, such as Kali or Ubuntu"
        # A Raspberry Pi can have a 64-bit kernel with a 32-bit system on top.
        [ "$(getconf LONG_BIT 2>/dev/null || echo 64)" = 64 ] ||
            fail "Dalal needs a 64-bit system, and this one is 32-bit"
    fi
    name="dalal-$system-$cpu"

    if [ -n "${DALAL_INSTALL_URL:-}" ]; then
        url=$DALAL_INSTALL_URL
    elif [ -n "${DALAL_VERSION:-}" ]; then
        url="https://github.com/$REPO/releases/download/$DALAL_VERSION"
    else
        url="https://github.com/$REPO/releases/latest/download"
    fi

    folder=${DALAL_INSTALL_DIR:-$HOME/.local/bin}
    work=$(mktemp -d)
    trap 'rm -rf "$work"' EXIT
    trap 'exit 1' INT TERM

    printf 'Downloading %s\n' "$name"
    download "$url/$name" "$work/$name" ||
        fail "could not download $url/$name. Check your network, and that the release lists this file. Each system is added when its program is ready, so it can be missing in a new release."
    # Releases up to 0.3.0 have one list of checksums instead of one file for each program.
    download "$url/$name.sha256" "$work/sums" 2>/dev/null ||
        download "$url/SHA256SUMS" "$work/sums" || fail "could not download the checksum of $name"

    expected=$(awk -v name="$name" '$2 == name || $2 == "*" name { print $1 }' "$work/sums")
    [ -n "$expected" ] || fail "the release has no checksum for $name"
    [ "$(checksum "$work/$name")" = "$expected" ] ||
        fail "the checksum does not match, so nothing was installed"

    mkdir -p "$folder"
    chmod 755 "$work/$name"
    # Move into place in one step, so that a running copy is not overwritten.
    cp "$work/$name" "$folder/.dalal.new"
    mv -f "$folder/.dalal.new" "$folder/dalal"
    printf 'Installed %s\n' "$folder/dalal"
    case ":$PATH:" in
    *":$folder:"*) printf 'Next: dalal configure\n' ;;
    *) printf 'Add %s to your PATH, then run: dalal configure\n' "$folder" ;;
    esac
}

download() {
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL --retry 2 -o "$2" "$1"
    elif command -v wget >/dev/null 2>&1; then
        wget -q -O "$2" "$1"
    else
        fail "curl or wget is needed"
    fi
}

checksum() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | cut -d ' ' -f 1
    else
        shasum -a 256 "$1" | cut -d ' ' -f 1
    fi
}

# Called last, so that a partly downloaded script does nothing.
main
