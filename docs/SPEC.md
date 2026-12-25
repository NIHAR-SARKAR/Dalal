# Dalal(agent) specification

## Focus
An MCP client for the console first, the same on each system and easy to install. Scheduled tasks and
agentic work build on it. The README says this in short, and `docs/` has a guide for each subject.

## Names
Product "Dalal(agent)". Command `dalal`. Import `dalal`. PyPI package `dalal-agent`
(`dalal` is already taken on PyPI).

## Stack
Typer, prompt_toolkit, Rich, Pydantic v2, anthropic, openai, `mcp>=2.3,<3`, PyYAML,
platformdirs, keyring, sqlite3, playwright. Only as extras, for Dalal Connect: python-telegram-bot, discord.py,
pydle, truststore, fastapi, uvicorn. Tooling: uv (commit `uv.lock`), ruff, mypy, pytest,
import-linter, PyInstaller (release only).

## Layout
```
src/dalal/
  core/       agent.py events.py messages.py permissions.py context.py ports.py inputs.py
              guard.py text.py
  providers/  anthropic.py openai_compat.py openai_responses.py azure.py bedrock.py
  tools/      registry.py files.py shell.py system.py search.py
  mcp/        manager.py adapter.py
  skills/     loader.py tool.py
  plugins/    api.py loader.py tools.py
  browser/    driver.py session.py search.py tools.py
  scheduler/  when.py store.py permission.py runner.py tool.py calls.py
  security/   classifier.py log.py
  research/   model.py store.py web.py researcher.py report.py tool.py
  connect/    config.py models.py adapter.py registry.py gateway.py webhooks.py access.py
              conversations.py desk.py tasks.py approvals.py commands.py responder.py outlet.py text.py media.py
              store.py audit.py channels/ (telegram discord whatsapp line irc)
  recipes.py loading.py
  storage/    config.py project.py secrets.py keyfile.py unlock.py sessions.py
              about.py admin.py
  cli/        app.py startup.py headless.py repl.py home.py prompts.py form.py mentions.py render.py
              panel.py panel_view.py
              scheduled.py schedule_view.py research_view.py connecting.py
              research_summary.py
              theme.py animations.py effects.py commands/
assets/       dalal-logo.png and the pictures in README and docs
docs/         SPEC.md, a guide for each subject, releases/ (notes)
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
ToolFinished, UsageUpdated, Compacted, SecurityAlert, Notice, Error, TurnFinished.
Messages are provider neutral; each provider adapter converts them.

## Agent loop
1. Send system prompt, history and tool specs; stream the reply.
2. For each tool call, check permission, run it, append the result.
3. Repeat until no tool calls or `max_turns` (40).
- After a result marked `is_news` (the web), later calls of the same reply that are not reads are not
  run: the model wrote them without the result, often with a guess in its place.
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
(PowerShell on Windows, bash or zsh elsewhere, or with `program` also cmd and sh). Timeouts and output caps on all.
The system prompt names the system with its version, the shell and what installs programs (`tools/system.py`).
Each tool declares risk: read, write or execute.

A note in the system prompt (`SCHEDULER_NOTE`) says that scheduled tasks and jobs mean the scheduler of Dalal: one model asked
which scheduler was meant. In a chat the prompt also names the tools that are turned off (`OFF_NOTE`), so that the model
says so and does not guess.

The first message of a chat and of each new day says the date (`day_note`), and so does the message of `run`: models do
not know it, or take the date in UTC. It is not in the system prompt, which stays the same when a chat is resumed.

What goes with every request is kept small, because the model remembers nothing between requests:
- In a chat, `web_look`, `web_act`, `scheduler`, `remember` and `research` are only named, with a few
  words about each (`tools/on_demand.py`). The model looks them up with `mcp_tools` and uses them with `mcp_call`. The
  first use costs one more request. `web_search` and `web_open` are described: with only its name, a model
  searched for a given address instead of opening it.
  A call by the name alone works too, because some models do that. The security check always gets the arguments
  of the real tool (`ToolCheck.args`).
- `tokens: low` (`/tokens`, `DALAL_TOKENS`) gives the other tools one short sentence and bare arguments (`SHORT`). They
  are not looked up: with only names, one model asked for descriptions again and again. It is for chats only.
- `dalal run` and scheduled tasks describe all their tools: nobody is there to notice one that was overlooked.
- `disabled_tools` (`/tools`, `/configure`) turns built-in tools off for chats, `run` and tasks (`tools/switches.py`). It
  is read only from the user's own config. Slash commands work either way. A task says which of its tools were off.
- Schemas leave out what only the program checks (`brief` in `core/schema.py`). Each rule is written in one place.

## Browser
- `web_search` reads DuckDuckGo's page without scripts (`browser/duckduckgo.py`), with an honest user agent. It
  needs no key and no browser. It refuses many searches at once, so they go 2 seconds apart, and long ones (84 characters and more when tried), so those over 70 go to Exa and the
  model is told to use a few words. If it fails, the public MCP server of Exa is asked for ten minutes
  (`browser/search.py`), whose free limit is small. `search_url` names a search page to use instead.
- The library `ddgs` was tried and not taken: it poses as random browsers, which "No disguise" rules out, and only
  1 of 6 searches worked.
- What a model should do after a failure stands in the error of the tool, not in the system prompt: after a failed search
  open a fitting website, after two pages that cannot be read within two minutes answer with what is there. A general rule
  in the system prompt ("do it straight away") made one model fill tables with invented flight numbers. So the prompt
  only says not to ask in words before using a tool.
- `web_open`, `web_look` and `web_act` use Playwright for Python with an installed Chrome, Edge, Brave or
  Chromium, or a Chromium that Dalal fetched. They are offered only when both parts are there.
- An address that came from the user, a search or a page is a read. Others are asked about, so that the
  model cannot carry data out in an address, and refused where nobody can answer. Private addresses that
  the user did not type are always asked about. "Always" covers one site.
- Sign-ins are cookies in one private file, not a browser profile, so a chat and a task can work at the same
  time. The file tools refuse it, as they do `secrets.yaml`. The user signs in by hand (`/browser open`).
- A website that leads to a private address is not read. Linux systems that do not allow the browser's
  sandbox run it without. A hidden browser never overwrites sign-ins that are newer than its own.
- Values of password fields are hidden. The browser gets no API keys in its environment. No downloads.
- No disguise: Dalal does not hide that the browser is automated, and does not solve human tests.
- The packaged program leaves Playwright's driver out, because it would unpack 100 MB at every start.
  `/browser` fetches it once after a yes, from the address and checksum that the build took from `uv.lock`.
- `browser: {enabled, visible, search_url}` is read only from the user's own config.

## About the user
Files in `~/.dalal/workspace` (`storage/about.py`): `USER.md` (details), `SOUL.md` (tone), `AGENT.md` (rules)
and `memory/MEMORY.md`. The first and last go in the system prompt as data, the others as instructions,
each up to a limit. They apply to chats, `run` and scheduled tasks. The `remember` tool only proposes, for any of
the four files: the user confirms the lines in every mode, and it is absent where nobody can. Its action `ask` has the
program ask the user, whose typed answers go in `USER.md`. In a chat the system prompt says when to use it. Lines that look like a password or
key are refused.

## Permission modes
- auto: run everything but commands
- approve: ask for every tool
- smart (default): run read, ask for write and execute
- chat: no tools
- admin: run read in the folder, ask about every other tool until "always"

`shell` is asked about in every mode (`ToolCheck.always_ask`), also in auto and admin, because a command can do
anything. "Always" and "Everything" of admin mode do not cover it, only "always" for the exact command in this session.
Where nobody can answer, a scheduled task runs it if the user ticked it, and `run` in auto mode (`attended=False`).

Admin mode (`cli/commands/admin.py`) comes only from `dalal --admin` (or `-admin`), `--mode admin` or `/admin`: a
config file or variable that sets it is an error, and it is never saved. "Always" covers the whole tool with any
arguments and any path, and is kept in `<config>/admin-tools.json` (`storage/admin.py`) with a digest of where the
tool comes from, so another MCP server with the same name is asked about. "Everything" ends the questions until
Dalal closes or admin mode ends. Both count only in admin mode. A note tells the model not to ask for permission
in words. It says nothing about what a model may refuse. `run` and scheduled tasks have no admin mode.

Paths outside the working folder are asked about in every other mode, including auto, one call at
a time. "Always this session" covers the exact command for shell, and the whole tool
otherwise. Shell commands cannot be confined to the folder.
MCP tools count as execute unless the user marked the server trusted and the tool
declares itself read-only. Non-interactive runs deny anything that needs approval.

## Security check
Guide: `docs/security.md`. `core/guard.py` holds patterns with a confidence each; several signs add up. It only
reads text, and every pattern is limited so that hostile text cannot make it slow.
- Before a call: commands and arguments of tools that act, and the path for file tools. From `threshold` on, the call
  gets a `Finding`: the policy asks in every mode except admin, "always" does not cover it, and unattended runs refuse.
- After a call: results are data, so orders for the model in them are a finding. Invisible Unicode tag characters are
  taken out. The model gets a warning with the text, and until the turn ends each call that is not a read is a finding.
  Results marked `is_trusted` (skills, memory) are left alone. Attached files and fixed calls of tasks are checked too.
- A service with its own filter (Azure) can refuse the conversation because of such a text, and would refuse every later
  request too. `ProviderRefused` makes the agent take the flagged results out of the history and ask again.
- Admin mode only reports, because the user asked for no limits there. For a command the question shows the finding.
- `security: {enabled, threshold, classifier_url, classifier_key_env}` is read only from the user's own config.
- The classifier is optional, takes the text classification format of Hugging Face, and judges results only. It gets
  their text, so it needs https or this computer. If it fails, the patterns decide alone.
- `SecurityAlert` events go in `<data>/security.log`, redacted. `/security` shows them.
- Tests never rely on the check to prevent harm: what they flag is harmless if it runs.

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
tokens: normal
animations: true
disabled_tools: []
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
`mcp_tools` lists the names and returns details when asked, and `mcp_call` runs a tool. In a chat they also
stand for the tools of Dalal that few chats need (see Built-in tools). Checks,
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
- A task can have `calls`: tools with inputs that the user filled in. They run first, in order, without the
  model and exactly like that. One that fails does not stop the others, but the run counts as failed. JSON with an
  `error` counts as a failure too. The answer lists what ran, written by the program because models get it wrong.
  With a request, the model gets the results as data, unless all failed. Without one, the results are the answer and no model is used. A call gives the model no right to the tool.
- `core/inputs.py` turns the JSON schema of any tool into questions and checks the answers, and `cli/form.py`
  asks them. It knows no tool by name. What it cannot turn into a question is typed as JSON.
- Tools are chosen in a list that opens: a row for each server, with its tools inside. A marked server means all
  its tools (`server__*`). To know the tools, a chat waits for its servers, and `dalal scheduler` starts them.
- The last 20 results of a task are kept.

## Research
Guide: `docs/research.md`. The program runs the loop, and the model only thinks: it gets no tools, one request at a
time without a history, and answers in JSON.
- `model.py`: `State` says what is still to do (`queries`, `pages`, `fresh`), so going on is the same as starting.
  It is saved after each step in `research.db` (tables research, pages, steps), keys redacted.
- A round: search, read, take facts out of pages, compare, check the proofs, find gaps. It ends when every question
  has an answer (not before round 2), when nothing new came, or at the limit of rounds.
- Checks by the program: a quote must be on the page word for word. `confirmed` needs two owners of websites with
  different words, `disputed` follows from quotes against it. The model never says how sure something is.
- `web.py` reads pages with httpx2, says what it is, follows `robots.txt`, refuses private addresses after each
  redirect, and uses the browser only for pages without text. A refusal is accepted, and the extract is used.
  Only the passages with the wanted words go to the model.
- `guard.py` looks at each page, and passages with orders are left out.
- `report.py` puts the report together from the model's prose and the saved facts. Format and length can change
  later without the model. The word limit covers everything but the sources. A file the user changed is not replaced.
- `Tally` in the state counts requests to the model, searches, opened pages and seconds of work, over all runs. A
  repeated one counts again. `cli/research_summary.py` draws the card at the end from it in 1.8 s. This is the one
  effect that the model of a chat waits for.
- Status: pending, running, completed, failed, cancelled. A running one whose program is silent for 90 seconds is
  shown as interrupted. Only one program works on a research.
- The `research` tool proposes one in a chat, and the user confirms, except in admin mode. It is absent in `run`.
  `/research` and `dalal research` need no model for lists, logs and exports.
- In a scheduled task it is a tool like the others (`_Research` in `cli/scheduled.py`): offered to the model if the user
  chose it, or a fixed call. Choosing it is the consent. Rounds, words and format from the
  model count only if the request names them (`only_named`), because nobody is there to see the cost. Its result is text for the user and the model, and the
  program adds the report's path and the numbers if the model leaves them out. No new round begins after half of the
  task's time, so that a report is written before the task ends.
- `research: {format, rounds, words}` is read only from the user's own config.

## Dalal Connect
Guide: `docs/connect/`. A front end for chat apps. Each chat is an `Agent` with the usual events, policy, tools and sessions.
- Adapters only translate. `Gateway.deliver` checks each message: group trigger, lists of users and groups, duplicates.
  Then come limits, commands and the agent. Nobody is allowed at first, and unknown people are told their id once an hour.
- The ids are ones that cannot be taken over. On IRC this is the account from WHOIS, not the nickname.
- `Approvals`: a random id for one exact call, person, chat and time. No "always". A call that cannot be shown whole, or
  whose question does not arrive, is refused. Buttons can only hold `approve:ID` or `reject:ID`. No admin mode.
- Each chat has its own guard and browser. MCP servers are shared. `send_file` sends files of the folder only.
- `scheduler`, `remember` and `research` (`desk.py`) have no forms here. `check` works out the exact change and shows it, with
  `always_ask`, and `call` does only what was shown. What is missing goes back to the model as an error. A list is a read.
- The owner is `owner` or the first of `allowed_users`. They see all tasks (`tasks.py`), others only their own, and only the owner
  may use `remember`, or give a task more than reading tools.
- `/task` (also `/scheduler`) lists, plans with reading tools only, turns on and off, and deletes. The gateway runs tasks like an open chat, and brings the answers back.
- Several apps can be set up and one is active, `enabled` in its settings. The tab Connectors and `dalal connect` share the steps
  in `cli/commands/connectors.py`, which keep it so. A file that names several is refused at the start, unless `--only` picks one.
- `Keeper` connects one app again with growing pauses. `SetupError` ends that until a restart. One failing app stops no other.
- `connect.db`: chats, seen messages, refused people, a heartbeat, and orders from `stop`, `restart` and `users`. One gateway
  at a time. `connect.log`: who did what, never messages.
- WhatsApp and LINE are called with httpx2 directly. The SDK of LINE was not taken: it brings many packages for a few calls.
  Signatures are checked over the raw body before it is read. pydle finds no certificates on Windows and does not notice each
  lost connection, so `channels/irc.py` brings its own TLS context and ends such a session.
- Missing packages are installed after a yes when a connector is added (`packages.py`), with uv or pip, into the Python that runs
  Dalal, outside the project's folder and without keys in the environment.
- Libraries are extras and are imported by name, so other installations do not have them. The
  packaged program has all of them (about 2 to 4 MB), because it cannot add packages and uv does not work in Termux.
  `dalal info` lists them, and the release checks that.
- `connect: {...}` is read only from the user's own config. It names variables. Typed tokens are kept like keys, as
  `connect:APP:NAME`. Shell commands do not inherit these variables.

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
`scripts/build_manifests.py` writes winget manifests from the checksum of the Windows program.
There are programs for Windows and Linux (x64 and ARM). The release workflow tests, builds and publishes each platform by
itself (`platform.yml`), each program with its own `.sha256`, so one that fails or waits stops no other.
The release is hidden until it has a program. The license is MIT.

## Commands
Shell: `dalal`, `dalal session [list|resume|export]`, `dalal scheduler [list|add|run]`, `dalal research [start|resume|list|show|log|export|archive|delete|settings]`, `dalal connect [start|stop|restart|status|add|use|remove|users|logs|test]`, `dalal run (-t TEXT | --recipe NAME [-p KEY=VALUE]) [--json]`,
`dalal configure`, `dalal mcp [add|list|remove]`, `dalal skills list`,
`dalal recipe [list|show]`, `dalal plugins list`, `dalal profile`, `dalal browser`, `dalal info`, `dalal doctor`.
`dalal configure` shows all settings in five tabs (`cli/commands/settings.py`): Model, Tools, Chat, Connectors, You. Rows are
switches, values that Enter goes through, sets of switches that open, and rows that ask questions and come back.
- `cli/panel.py` is the model: tabs, rows, search in all tabs, what was changed. It knows nothing about the terminal.
  `cli/panel_view.py` draws it for a size and a time, and `Prompts.browse` runs it.
- Changes are kept in the panel and saved together with Esc. In a chat there is then one question: this chat, also new
  ones, or nothing. Esc in it goes back with the changes. Ctrl+C saves nothing. Colours and animations show at once.
  The check for attacks, the browser and the place of keys count everywhere, so nobody is asked for how long.
- Admin mode can be left there but not entered. The security check is turned off only after a yes.
- The tab Tools shows about how many tokens go with every request (`cli/commands/costs.py`): the length of the system
  prompt and the real tool list divided by four, with the costs of each tool. A test compares what it promises with what
  a chat then sends. Without a chat, what a project adds is not counted. It does not wait for servers that start.
- `/tokens` is the row Token use in the tab Chat. The bar in the tab Tools follows it.
- `/tools`, `/tokens`, `/mode`, `/theme`, `/mcp`, `/browser`, `/security`, `/profile` and `/model` work as before.

The setup of a model offers services by name (`cli/commands/services.py`); most are `openai_compat` with a known
address. It can send a test message with a tool, and starts a new MCP server once before saving it.
For MCP servers it stores the names of variables, never their values. `dalal mcp add` without
arguments asks the same questions. The first `dalal` goes straight to choosing a model.
Chat: /help /configure (also /settings) /profile /browser /model /mode /tokens /admin /security /tools /mcp /skills /recipe /resume /scheduler /research /undo /compact /status /doctor
/clear /cls /theme /exit. `/model` also switches to a saved model.
`/configure` is the same inside a chat (`Setup.chat`), and changes apply to it at once. The user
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

- Home screen: the logo in three lines (an arrow in the shape of a D, with a prompt in it). Beside it the name in a
  green gradient with the version in muted text, the model, and the end of the folder with the mode. Below it what
  is loaded and a line of help, and the chat's id if it goes on with one. Signs fall down the screen for 1.3 s and leave all this behind, light runs over the
  logo, and its cursor blinks. Below 40 columns there is no logo. The card at the end of a research has the same logo
- While working: one plain line with a small spinning circle, what is running or "Thinking", seconds, "Esc to cancel"
- Questions are lists to move through with the arrow keys, or lines to type (`cli/prompts.py`).
  Long lists can be searched. A question that is answered shrinks to one line. Esc cancels
- Settings: tabs like folders, at most 78 columns and 24 rows, and all five tabs fit in 40 columns (Connectors is called Apps there). Below 60 columns
  the texts are shorter and the bars of the costs are left out. It opens from a line of light in the middle in 0.55 s.
  A new tab is deciphered row by row in 0.5 s while the folder glides to it. Knobs slide, new values are deciphered
  and glow, and the token bar runs to its new length. Keys count at once, also during an effect
- What Dalal prints is deciphered from signs in 0.2 s for a line and 0.5 s for more (`cli/effects.py`): headings,
  lists, answers to questions, checks, news. Warnings and errors do it in their own colour. It ends with exactly
  what would have been printed. Only the last screenful moves
- Effects are pure functions of the time (`cli/animations.py`), and none of them makes the model wait: the line of
  a finished tool moves while the next step already runs. Nothing moves while the user types a message
- Light passes over the active row of a list and over what is running. Leaving closes a beam to a point
- Live Markdown, about 12 redraws a second at most. A few signs run ahead of the text and never cover it
- One line per tool: spinner, then tick or cross with duration
- After a turn, its tokens in and out, without prices because these differ by contract
- Approval panel with the exact command or diff, complete before the question appears: yes, no, always this session. It starts on no,
  so a stray Enter allows nothing
- Status bar: context gauge (amber from 60%, red from 80%), model, mode, servers starting, the task
  that runs or comes next, folder
- Scheduler: a sweep over the next 24 hours lights up each run, and the rows flip into place in 0.9 s.
  A small bar per task shows how close its next run is
- `--no-anim`, `animations: false`, `NO_COLOR`, no animation when piped, ASCII fallback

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
   Status: built. See `docs/development.md` for what is untested.
2. MCP, skills, context files, sessions, compaction, `run`, install scripts, release CI
   (tests on Windows, and on Linux with x64 and ARM, PyInstaller binaries with SHA-256 checksums on tags).
   Done when: a third-party MCP server and a custom skill work with no code change.
   Status: built. The repository is https://github.com/NIHAR-SARKAR/Dalal.
3. Plugins, YAML recipes with parameters, winget manifests.
   Done when: an outside package adds a tool and a command.
   Status: built. See `docs/development.md` for what is untested.
