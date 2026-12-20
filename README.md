# Dalal(agent)

A console AI agent in Python. It reads and edits files, searches and runs commands in the
current folder, and asks before it changes anything. Phase 1 of `docs/SPEC.md` is built.

## Run it
You need [uv](https://docs.astral.sh/uv/) and Python 3.11 or later.

```
uv sync
uv run dalal configure     # choose a provider, store a key, pick a model
uv run dalal               # chat in the current folder
uv run dalal info          # versions, paths and settings
```

To use it in another folder, run `uv tool install .` here once, then `dalal` there.

Options: `--provider`, `--model`, `--mode`, `--theme`, `--no-anim`. In the chat, type `/help`.
Esc or Ctrl+C cancels a turn.

| Mode | Behaviour |
| --- | --- |
| `smart` (default) | reads freely, asks before writing or running commands |
| `approve` | asks before every tool |
| `auto` | runs everything, but still asks about files outside the folder |
| `chat` | no tools |

In `auto`, shell commands can reach anything your account can. Use it only where that is fine.

Keys come from the environment (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, or the variable named by
`api_key_env`), then the system keyring. They are never written to a file, and commands the
agent runs do not see them.

## Check it
```
uv run pytest
uv run ruff check .
uv run mypy src
uv run lint-imports
```

Tests make no real API calls. Not tested: macOS, and live Anthropic or OpenAI servers.

## Develop it with Claude Code

### Use it
1. Unzip, then open a terminal in the `dalal-starter` folder (rename it to `dalal-agent` if you like).
2. Install Git, uv and Claude Code.
3. Run `git init`, commit these files, then run `claude`.
4. Press Shift+Tab until plan mode is on, then run `/phase-1`. Read the plan before you approve it.
5. When it stops, try the app yourself, then run `/verify`.
6. Commit, run `/clear`, then `/phase-2`. Later, `/phase-3`.

### What is inside
- `CLAUDE.md`: rules Claude Code reads every session
- `docs/SPEC.md`: what to build
- `.claude/skills/`: `/phase-1`, `/phase-2`, `/phase-3`, `/verify`
- `.claude/settings.json`: pre-approves test and lint commands

Running tests executes project code without a prompt. Remove those lines from
`settings.json` if you want to approve each run.

### When something goes wrong
- A failure: paste the full error and say "reproduce this with a test, then fix it".
- Drift from the design: "compare the code with docs/SPEC.md and list differences; do not edit yet".
- Scope creep: "that is outside the current phase; revert it".
- A new decision: ask it to update `docs/SPEC.md` first, then the code.
