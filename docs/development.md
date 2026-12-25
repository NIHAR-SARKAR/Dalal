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

Tests make no real API calls. They run on Windows and Linux (x64 and ARM) for every push to GitHub. Those
of the browser use a local website, and are skipped where there is no browser. By hand, Dalal was used with a model on Azure and with several MCP servers, on Windows. Not tested: live model
servers of the other providers, a real phone or Raspberry Pi (the settings were only seen in a Windows console with 42 columns), Dalal Connect with a real account of Discord, WhatsApp, LINE or IRC
(its tests use the real libraries with small servers on this computer), web pages on ARM, a search with a key of Exa, mail through a real mail server, a real
`winget install`, a research with other models or with more than 3 rounds, and scheduled tasks over several days or while a computer sleeps.

## Release it
1. Set the same version in `pyproject.toml` and `src/dalal/__init__.py`, then run `uv lock`. A test compares them, and the
   workflows refuse a lockfile that does not fit.
2. Write the release notes in `docs/releases/TAG.md`, such as `docs/releases/v0.5.0.md`.
3. Push a tag such as `v0.5.0`. It must start with `v` and match the version. The
   release workflow then tests, builds and publishes each system by itself: Windows, Linux x64 and
   Linux ARM. If one fails or waits, the others are published anyway. Open the run under
   "Actions" and choose "Re-run failed jobs" to add the missing one later. The winget files come with
   Windows. Until a system is
   published, its install command says that the program is missing.
4. winget: put the three `.yaml` files in a folder, run `winget validate FOLDER`, and send them to
   `microsoft/winget-pkgs` as a pull request.
5. PyPI: run `uv build`, then `uv publish`. People need this version to use plugins:
   `uv tool install dalal-agent --with PLUGIN`.

The programs are not signed, so Windows may warn about them.

To build one yourself: `uv run --group release python scripts/build_binary.py`.
