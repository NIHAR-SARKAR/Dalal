# Checks and releases
[Back to the README](../README.md)

All three phases of the [specification](SPEC.md) are built.

## Check it
```
uv run pytest
uv run ruff check .
uv run mypy src tests examples/dalal-hello/src
uv run lint-imports
```

Tests make no real API calls. They run on Windows, Linux (x64 and ARM) and macOS for every push to GitHub. Those
of the browser use a local website, and are skipped where there is no browser. By hand, Dalal was used with a model on Azure and with several MCP servers, on Windows. Not tested: live model
servers of the other providers, the chat in a macOS terminal, a real phone or Raspberry Pi (the settings were only seen in a Windows console with 42 columns), Dalal Connect with a real account of Telegram, Discord, WhatsApp, LINE or IRC
(its tests use the real libraries with small servers on this computer), web pages on
macOS and on ARM, a search with a key of Exa, mail through a real mail server, a real
`brew install` or `winget install`, a research with other models or with more than 3 rounds, and scheduled tasks over several days or while a computer sleeps.

## Release it
1. Set the same version in `pyproject.toml` and `src/dalal/__init__.py`. A test compares them.
2. Write the release notes in `docs/releases/TAG.md`, such as `docs/releases/v0.5.0.md`.
3. Push a tag such as `v0.5.0`. It must start with `v` and match the version. The
   release workflow then tests, builds and publishes each system by itself: Windows, Linux x64, Linux
   ARM and macOS on Intel. If one fails or waits, the others are published anyway. Open the run under
   "Actions" and choose "Re-run failed jobs" to add the missing one later. The winget files come with
   Windows, and the Homebrew formula when all Linux and macOS programs are there. Until a system is
   published, its install command says that the program is missing.
4. Homebrew: copy `dalal.rb` from the release to `Formula/` in a repository of yours called
   `homebrew-tap`. People then run `brew install NIHAR-SARKAR/tap/dalal`.
5. winget: put the three `.yaml` files in a folder, run `winget validate FOLDER`, and send them to
   `microsoft/winget-pkgs` as a pull request.
6. PyPI: run `uv build`, then `uv publish`. People need this version to use plugins:
   `uv tool install dalal-agent --with PLUGIN`.

The programs are not signed, so Windows and macOS may warn about them.

To build one yourself: `uv run --group release python scripts/build_binary.py`.
