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
  scheduler/  when.py store.py permission.py runner.py tool.py
  recipes.py loading.py
  storage/    config.py project.py secrets.py keyfile.py unlock.py sessions.py
  cli/        app.py startup.py headless.py repl.py home.py prompts.py mentions.py render.py
              scheduled.py schedule_view.py
              theme.py animations.py commands/
assets/       dalal-logo.png and the pictures in README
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
`profiles` holds saved models by name, each with the settings that describe a provider. They are read
only from the user's own config. Choosing a model saves one; switching copies it over those settings.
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
API keys: environment variable first, then keyring. Where no keyring takes a key, the user is asked
once whether to save it in `<config>/secrets.yaml` (`storage/keyfile.py`): plain text, mode 0600, one
line per server. After a no, it is kept until Dalal closes. `key_storage: file`, only in the user's own
config, always uses that file. A key is in one place only: saving it in the keyring removes it from
the file, so the file is read first and needs no keyring password. The file tools, search and `@`
refuse the file under any name, and all keys in it are redacted. Shell commands could still read it.
Keys are never put in `config.yaml` or a project. If a chat finds no key it asks. On Linux without a desktop nothing
opens the GNOME keyring, so the terminal asks for its password and passes it to
`gnome-keyring-daemon --unlock` (`storage/unlock.py`). Without a terminal, a locked keyring is an error. Keyring entries include the
server address, and the usual variables (such as `ANTHROPIC_API_KEY`) apply only to the
official servers (for Azure and AWS, their host names over https), so a changed `base_url` never receives another server's key.

## MCP
stdio and Streamable HTTP, env expansion, per-server timeout, tool names `server__tool`.
A server that fails to start only warns.
Servers start in parallel, in the background: the prompt is usable at once, and the first message
waits for them. Their tool list is then fixed for the chat, unless the user changes it with `/mcp`
or `/configure`: then opaque blocks are dropped, which the question says, and only that server
starts or stops. A server that is started again is asked about again ("always" is forgotten).
Tool descriptions go with every request, so schemas are shortened (`core/schema.py`), and a server
whose descriptions are long is not described at all: the model gets two tools instead (`mcp/lookup.py`).
`mcp_tools` lists the names and returns details when asked, and `mcp_call` runs a tool. Checks,
approvals and labels are those of the real tool. `tool_details` of a server is `auto` (over 2,000
characters), `always` or `on_demand`, and `/mcp` changes it.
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

## Mentioned files
`@path` in a typed message adds the text of that file, with keys redacted: up to 50,000 characters
for one and 100,000 for all. Only files inside the working folder, after links are followed. Text
from recipes and plugins cannot do this. Words that name no file are left alone. While typing, a
list offers matching files, without folders such as `.git` and `node_modules`.

## Scheduled tasks
A task is a request, a plan, the tools it may use and a folder, in `schedule.db` in the user data
folder, keys redacted. Plans are once, every so often, daily (on some days, every n weeks) or monthly.
- `scheduler/when.py` reads the time from ordinary words without the model, so `/scheduler add` costs
  no tokens. It says which part is missing and only that is asked. A time that has passed is refused.
- The model has one small tool, `scheduler`, which only proposes. The front end completes the task and
  the user confirms, in every mode, starting on Cancel. It is absent where nobody can confirm.
- Tasks run while a chat or `dalal scheduler run` is open. Nothing is installed in the system. Several
  open Dalals share the file, and a transaction gives each run to one of them. A task never overlaps
  itself, and at most three run at once from one Dalal.
- A run is its own hidden process, `dalal scheduler exec ID`, so it outlives the chat that started it.
  It ends after 30 minutes. It starts only the MCP servers it may use, and saves its chat.
- Nobody is there to approve, so `Chosen` answers instead: chosen tools run (`server__*` is all of a
  server), others are not offered to the model or are refused, and so is any path outside the folder.
  Untrusted project files are left out, as in `run`.
- A run more than 90 seconds late is missed. In an open Dalal it is only told about. At the start, the
  user is asked which missed tasks to run.
- The last 20 results of a task are kept.

## Undo
`/undo` puts back the files that the last turn changed with `write_file` and `edit_file`, byte for
byte, and removes files and folders it made (`tools/undo.py`). It lists them and asks first, and asks
again about a file that changed since. Kept in memory, up to 100 MB, until Dalal closes. It names
other tools the turn used, because what they changed is not undone. History never changes, so the
model is told in a note with the next message.

## Doctor
`/doctor` and `dalal doctor` check the installation, saved chats, model, key, server, model list and
MCP servers, and give a fix for each problem. A test message is sent only after a yes, and never
without a terminal. Exit code 1 if something that is needed fails. It starts no unapproved server.

## Starting quickly
The model and MCP libraries take seconds to load, so `loading.py` imports them in the background, one
at a time, and only when they are needed. Nothing imports them, `keyring` or `rich.markdown` at the
top of a module that `dalal.cli.app` loads (`tests/test_loading.py`).

## Sessions
One SQLite file in the platformdirs user data folder, saved after every turn, keys redacted.
Resuming works from the chat's own folder, with `dalal session resume` or `/resume` in a chat. If the
system prompt, the tools or the server have changed since, opaque blocks are dropped and the text is
kept. "Always" answers belong to the chat they were given in.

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
from the checksums of the programs. The release workflow tests, builds and publishes each platform by
itself (`platform.yml`), each program with its own `.sha256`, so one that fails or waits stops no other.
The release is hidden until it has a program. The formula comes last, because it names three programs. There is no build for Macs with an ARM processor. The license is MIT.

## Commands
Shell: `dalal`, `dalal session [list|resume|export]`, `dalal scheduler [list|add|run]`, `dalal run (-t TEXT | --recipe NAME [-p KEY=VALUE]) [--json]`,
`dalal configure`, `dalal mcp [add|list|remove]`, `dalal skills list`,
`dalal recipe [list|show]`, `dalal plugins list`, `dalal info`, `dalal doctor`.
`dalal configure` is a menu: model and provider, add, switch or remove MCP servers, chat settings.
It offers services by name (`cli/commands/services.py`); most are `openai_compat` with a known
address. It can send a test message with a tool, and starts a new MCP server once before saving it.
For MCP servers it stores the names of variables, never their values. `dalal mcp add` without
arguments asks the same questions. The first `dalal` goes straight to choosing a model.
Chat: /help /configure /profile /model /mode /tools /mcp /skills /recipe /resume /scheduler /undo /compact /status /doctor
/clear /cls /theme /exit.
`/configure` is the same menu inside a chat (`Setup.chat`), and changes apply to it at once. The user
says whether each is for this chat only or also for new ones, and is told if the project's settings or
the environment win over it. A command with a value, such as `/mode auto`, is for this chat only.
On a change of server or key, opaque blocks are dropped and the text is kept. `/mcp` shows, adds,
restarts and switches servers; a project's own are changed for the chat only. `/cls` clears the
screen and scrollback and shows the home screen again, and `/clear` starts a new conversation.

## Console design
Scrolling transcript, not full screen. All colours live in `cli/theme.py`.

| Token | Dark | Light |
| --- | --- | --- |
| primary | #229977 | #1A7A5F |
| muted | #7A8A85 | #5F6F6A |
| warning | #D9A441 | #8A6100 |
| error | #E0605A | #B3261E |

- Home screen: a small robot and the "DALAL" wordmark in a green gradient, then model, folder,
  chat, mode and what is loaded. The letters flip into place in 0.9 s, and the robot blinks
- While working: one plain line with a small spinning circle, what is running or "Thinking", seconds, "Esc to cancel"
- Questions are lists to move through with the arrow keys, or lines to type (`cli/prompts.py`).
  Long lists can be searched. A question that is answered shrinks to one line. Esc cancels
- Effects are pure functions of the time (`cli/animations.py`), so they never add delay
- Live Markdown, about 12 redraws a second at most
- One line per tool: spinner, then tick or cross with duration
- After a turn, its tokens in and out, without prices because these differ by contract
- Approval panel with the exact command or diff: yes, no, always this session. It starts on no,
  so a stray Enter allows nothing
- Status bar: context gauge (amber from 60%, red from 80%), model, mode, servers starting, the task
  that runs or comes next, folder
- Scheduler: a sweep over the next 24 hours lights up each run, and the rows flip into place in 0.9 s.
  A small bar per task shows how close its next run is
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
   (test matrix of 3 systems, with Linux on x64 and ARM, PyInstaller binaries with SHA-256 checksums on tags).
   Done when: a third-party MCP server and a custom skill work with no code change.
   Status: built. The repository is https://github.com/NIHAR-SARKAR/Dalal.
3. Plugins, YAML recipes with parameters, Homebrew and winget manifests.
   Done when: an outside package adds a tool and a command.
   Status: built. See README for what is untested.
