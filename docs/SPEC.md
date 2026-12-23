# Dalal(agent) specification

## Names
Product "Dalal(agent)". Command `dalal`. Import `dalal`. PyPI package `dalal-agent`
(`dalal` is already taken on PyPI).

## Stack
Typer, prompt_toolkit, Rich, Pydantic v2, anthropic, openai, `mcp>=2.3,<3`, PyYAML,
platformdirs, keyring, sqlite3. Tooling: uv (commit `uv.lock`), ruff, mypy, pytest,
import-linter, PyInstaller (release only).

## Layout
```
src/dalal/
  core/       agent.py events.py messages.py permissions.py context.py ports.py
  providers/  anthropic.py openai_compat.py openai_responses.py azure.py bedrock.py
  tools/      registry.py files.py shell.py search.py
  mcp/        manager.py adapter.py
  skills/     loader.py tool.py
  plugins/    api.py loader.py tools.py
  recipes.py
  storage/    config.py project.py secrets.py sessions.py
  cli/        app.py startup.py headless.py repl.py render.py theme.py animations.py commands/
tests/
scripts/      install.sh install.ps1 build_binary.py build_manifests.py
examples/     dalal-hello/ (a plugin package)
```

## Core contracts
```python
class Provider(Protocol):
    def stream(self, system: str, messages: list[Message], tools: list[ToolSpec],
               *, allow_tools: bool = True) -> AsyncIterator[ProviderEvent]: ...

class ToolSource(Protocol):
    async def list_tools(self) -> list[ToolSpec]: ...
    async def check(self, name: str, args: dict) -> ToolCheck: ...
    async def call(self, name: str, args: dict, *,
                   allowed_paths: frozenset[Path] = frozenset()) -> ToolResult: ...

class Approver(Protocol):
    async def approve(self, request: ToolRequest) -> Decision: ...

class Agent:
    def run(self, session: Session, user_input: str) -> AsyncIterator[AgentEvent]: ...
    def compact(self, session: Session) -> AsyncIterator[AgentEvent]: ...
    def cancel(self) -> None: ...
```
- `check` validates a call and returns its risk, exact preview and any paths outside the
  working folder, without side effects. `call` resolves paths again and refuses any
  outside path not in `allowed_paths`.
- `OpaqueBlock` carries provider data that must be sent back unchanged (Claude thinking
  blocks). Other providers skip it.
- History is append-only, and the system prompt and tool list stay fixed for a session:
  editing them invalidates Claude's thinking blocks. So chat mode still declares the tools
  and passes `allow_tools=False`, which becomes `tool_choice: none`.

Events (Pydantic, JSON serialisable): TurnStarted, TextDelta, ToolRequested, ToolStarted,
ToolFinished, UsageUpdated, Compacted, Error, TurnFinished.
Messages are provider neutral; each provider adapter converts them.

## Agent loop
1. Send system prompt, history and tool specs; stream the reply.
2. For each tool call, check permission, run it, append the result.
3. Repeat until no tool calls or `max_turns` (40).
- Unknown tools, bad arguments, denials and tool failures return to the model as results.
- Esc or Ctrl+C cancels the turn and leaves history valid (no tool call without a result).
- A refused or cut-off reply is an error: none of its tool calls run, and only its text is kept.
- At 80% of `context_window`, and on `/compact`, replace the whole history with a summary plus
  the latest request, word for word. Nothing older is kept, because Claude's thinking blocks
  are not valid after a partial edit. With no known window, only `/compact` does this.

## Providers
`anthropic`, and `openai_compat` with a configurable `base_url` (OpenAI, OpenRouter,
Ollama, Groq and others), `azure` and `bedrock`. Model ids come from config, never from logic.
- `api` says which API to use where a server has several, because a model or deployment name
  does not. `openai_compat`: `chat`, or `responses` (the default for OpenAI itself, whose newest
  models use tools only there). `azure`: `responses` (default), `chat` for other vendors'
  models, `messages` for Claude.
- Responses requests set `store: false`, and encrypted reasoning is kept as opaque blocks.
- `azure` accepts any address the portal shows. It cannot list deployments.
- `bedrock` uses the Converse API for every model, with a Bedrock API key, or AWS credentials when
  `openai[bedrock]` is also installed (not a dependency of Dalal). A model that rejects cache
  points or streamed tool use is asked again without them. Converse cannot switch tools off, so
  with `allow_tools=False` the request says so in words and that reply's reasoning is dropped.

## Built-in tools
read_file, write_file, edit_file (exact find and replace), list_dir, search, shell
(PowerShell on Windows, bash or zsh elsewhere). Timeouts and output caps on all.
Each tool declares risk: read, write or execute.

## Permission modes
- auto: run everything
- approve: ask for every tool
- smart (default): run read, ask for write and execute
- chat: no tools

Paths outside the working folder are asked about in every mode, including auto, one call at
a time. "Always this session" covers the exact command for shell, and the whole tool
otherwise. Shell commands cannot be confined to the folder.
MCP tools count as execute unless the user marked the server trusted and the tool
declares itself read-only. Non-interactive runs deny anything that needs approval.

## Config
`base_url`, `api`, `api_key_env`, `max_tokens` and `context_window` are optional and describe the
chosen provider: a layer that picks another provider drops them. There is no default model.
Environment settings are named `DALAL_MODEL`, `DALAL_MODE` and so on.

`config.yaml` in the platformdirs user config folder (called `<config>` below).
Precedence: CLI flags, environment, project `.dalal/config.yaml`, user config.
```yaml
provider: anthropic
model: <model-id>
mode: smart
max_turns: 40
theme: auto
extensions:
  memory:
    type: stdio
    command: npx
    args: ["-y", "@modelcontextprotocol/server-memory"]
    enabled: true
    timeout: 60
  docs:
    type: http
    url: https://example.com/mcp
    headers: {Authorization: "Bearer ${DOCS_TOKEN}"}
```
API keys: environment variable first, then keyring. Never a file. Keyring entries include the
server address, and the usual variables (such as `ANTHROPIC_API_KEY`) apply only to the
official servers (for Azure and AWS, their host names over https), so a changed `base_url` never receives another server's key.

## MCP
stdio and Streamable HTTP, env expansion, per-server timeout, tool names `server__tool`.
A server that fails to start only warns.
Servers start in parallel before the first message, and their tool list is fixed for the chat.
They receive only basic environment variables plus their `env`. `trusted: true` lets tools
that a server marks read-only run without asking. Names use up to 31 letters, digits, dashes
and single underscores.

## Skills
Folder with `SKILL.md` (YAML frontmatter `name`, `description`). Search order, first wins:
`./.dalal/skills`, `./.agents/skills`, `<config>/skills`, `~/.agents/skills`.
Only name and description go in the system prompt. A `load_skill(name)` tool returns the
body. `/skills <name>` sends one along with the next message.

## Context files
`<config>/DALAL.md`, then `AGENTS.md` and `DALAL.md` from project root to working folder.
The closer file wins. The project root is the nearest folder with `.git`. Links that lead
outside the project are ignored.

## Sessions
One SQLite file in the platformdirs user data folder, saved after every turn, keys redacted.
Resuming works from the chat's own folder. If the system prompt or tools have changed since,
opaque blocks are dropped and the text is kept.

## Headless run
`dalal run` never asks: what needs approval is refused, and untrusted project files and
unapproved project servers are left out with a warning. `-t -` reads stdin. The answer goes to
stdout as UTF-8 and progress to stderr. Exit codes: 0 done, 1 failed, 2 bad setup, 130 stopped.

## Plugins
Entry point group `dalal.plugins`. `register(api)` offers add_tool, add_command,
add_provider, on(event, handler). Built-in slash commands use the same registry.
- `dalal.plugins` exports what a plugin needs. A plugin's command gets a `CommandContext`
  (folder, print, send), not the REPL. Tool arguments come from the function's type hints.
- Plugin tools count as execute unless the plugin declares a lower risk. Event handlers watch
  and cannot change anything; one that fails or takes over 5 seconds is dropped.
- A plugin that fails to load, or takes a name in use, is skipped whole with a warning.
- Installing a plugin is the act of trust: it runs with the user's rights. `disabled_plugins`
  in the user's config turns one off. A project's config cannot affect plugins.
- The packaged program cannot see installed packages, so it has no plugins.

## Recipes
YAML with `name`, `description`, `parameters`, `instructions` and `prompt`, and nothing else: a
recipe cannot set the mode, the server or MCP servers. Parameters have `description`, `default`
and a `type` of string, number, boolean or choice (with `choices`). One without a default is
required. `{{ name }}` is replaced as plain text, once. Instructions and prompt are sent
together as one message, because the system prompt is fixed for a chat.
Search order, first wins: `./.dalal/recipes` (part of the trust question), `<config>/recipes`.
A name ending in .yaml or .yml is a path. `run` stops if a value is missing; the chat asks.

## Package managers
`scripts/build_manifests.py` writes a Homebrew formula (for your own tap) and winget manifests
from a release's checksums. The release workflow attaches them. The license is MIT.

## Commands
Shell: `dalal`, `dalal session [list|resume|export]`, `dalal run (-t TEXT | --recipe NAME [-p KEY=VALUE]) [--json]`,
`dalal configure`, `dalal mcp [add|list|remove]`, `dalal skills list`,
`dalal recipe [list|show]`, `dalal plugins list`, `dalal info`.
Chat: /help /model /mode /tools /mcp /skills /recipe /compact /status /clear /theme /exit.

## Console design
Scrolling transcript, not full screen. All colours live in `cli/theme.py`.

| Token | Dark | Light |
| --- | --- | --- |
| primary | #229977 | #1A7A5F |
| muted | #7A8A85 | #5F6F6A |
| warning | #D9A441 | #8A6100 |
| error | #E0605A | #B3261E |

- "DALAL" wordmark reveals with a green gradient, under 0.6 s
- Braille spinner, rotating verb, elapsed seconds, "Esc to cancel"
- Live Markdown, about 12 redraws a second at most
- One line per tool: spinner, then tick or cross with duration
- Approval panel with the exact command or diff: yes, no, always this session
- Status bar: model, mode, context %, folder
- `--no-anim`, `NO_COLOR`, no animation when piped, ASCII fallback

## Security
- Treat file contents, tool output and cloned repos as untrusted.
- Ask to trust a folder before loading its config, skills or context files. Trust covers the
  exact content, so changed settings are shown again.
- Never start a project-defined MCP server without showing its command and getting approval.
  Approval covers the exact definition, and a project cannot mark its own server trusted.
- File tools stay inside the working folder unless approved (resolve symlinks).
- Redact keys from logs, sessions and tool output. Shell commands do not inherit Dalal's keys.
- Show control and invisible characters from the model or tools as escapes.

## Phases
1. Core, two providers, built-in tools, four modes, themed REPL, `configure`.
   Done when: it can fix a failing test in a sample project.
   Status: built. See README for what is untested.
2. MCP, skills, context files, sessions, compaction, `run`, install scripts, release CI
   (3 OS test matrix, PyInstaller binaries with SHA-256 checksums on tags).
   Done when: a third-party MCP server and a custom skill work with no code change.
   Status: built. The repository is https://github.com/NIHAR-SARKAR/Dalal.
3. Plugins, YAML recipes with parameters, Homebrew and winget manifests.
   Done when: an outside package adds a tool and a command.
   Status: built. See README for what is untested.
