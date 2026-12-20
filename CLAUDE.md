# Dalal(agent)

Console AI agent and MCP client in Python, similar in behaviour to Goose. Full spec: @docs/SPEC.md

## Hard rules
- `dalal.core` never prints, reads input, or imports `dalal.cli`, Rich or prompt_toolkit.
- Front ends talk to the core only through its events and the `Approver` interface.
- Python 3.11+, fully typed, asyncio. Must work on macOS, Linux and Windows.
- No LiteLLM, no LangChain. Ask before adding any dependency not listed in the spec.
- MCP SDK is 2.x, which differs from 1.x. Read the installed package before writing MCP code.
- Write original code; do not copy Goose source.
- Never write secrets to code, logs, sessions or test fixtures. Tests make no real API calls.

## Commands (create these in Phase 1)
- `uv sync`
- `uv run pytest`
- `uv run ruff check .` and `uv run ruff format .`
- `uv run mypy src`
- `uv run lint-imports`

## How to work
- Do only the current phase. Plan first, define interfaces, then implement in small steps.
- Add tests with each module. A step is done when tests, ruff, mypy and lint-imports pass.
- Say what you could not verify (for example, Windows behaviour on a Linux machine).
- Record design changes in `docs/SPEC.md`.
