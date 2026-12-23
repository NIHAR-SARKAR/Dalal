<p align="center">
  <img src="assets/dalal-logo.png" width="140" alt="The Dalal logo: a green arrow in the shape of a D, with a terminal prompt">
</p>

<h1 align="center">Dalal(agent)</h1>

<p align="center">An AI agent for your terminal, which asks before it acts.</p>




> **Why "Dalal"?** *Dalal* (दलाल) is the Hindi word for an agent: the person who knows a guy, who knows
> a guy, who can get it done by Tuesday. Ours works the same way, only the guys are language models and
> MCP servers. It makes the calls, handles the paperwork and shows you the deal before you sign.
> Unlike the traditional kind, it asks before it changes anything, writes down everything it did, and
> has never once said "trust me, my friend, special price". Its commission is paid in tokens.


<p align="center">
  <img src="assets/demo.gif" alt="Dalal asks before it uses a tool of an MCP server, answers, then runs a scheduled task and shows all tasks">
</p>

A console AI agent in Python. It reads and edits files, searches and runs commands in the
current folder, and asks before it changes anything. You can extend it with MCP servers, skills,
recipes and plugins. All three phases of `docs/SPEC.md` are built.

The pictures show the real program with a real model, Mistral-Large-3 on Azure, and an MCP server called
valet.

## Install it
These download the latest release and check its checksum. There are programs for Windows,
Linux (x64 and ARM) and Macs with an Intel processor. Linux on ARM, such as a Raspberry Pi, must be a
64-bit system with glibc 2.35 or newer: Raspberry Pi OS 12, Ubuntu 22.04 or Debian 12. Windows on ARM
runs the x64 program. On other Macs, use `uv` as shown below.

```
curl -fsSL https://raw.githubusercontent.com/NIHAR-SARKAR/Dalal/master/scripts/install.sh | sh    # Linux, macOS
irm https://raw.githubusercontent.com/NIHAR-SARKAR/Dalal/master/scripts/install.ps1 | iex         # Windows PowerShell
```

With [uv](https://docs.astral.sh/uv/) and Git you need no release. This installs the newest code:

```
uv tool install git+https://github.com/NIHAR-SARKAR/Dalal
```

**On an Android phone,** install Kali, Ubuntu or Debian in Termux, open it, and use the first command
above. Do not use `uv` there: it stops with "failed to copy file ... No such file or directory",
because Android does not allow hard links and Termux can only imitate them. The program needs none.
If `dalal` is not found afterwards, run `export PATH="$HOME/.local/bin:$PATH"`, and add that line to
`~/.bashrc` or `~/.zshrc`. Tasks and chats stop when Android closes Termux.

## Run it from source
```
git clone https://github.com/NIHAR-SARKAR/Dalal
cd Dalal
```

You need [uv](https://docs.astral.sh/uv/) and Python 3.11 or later.

```
uv sync
uv run dalal configure     # choose a model, add MCP servers, change settings
uv run dalal               # chat in the current folder
uv run dalal info          # versions, paths and settings
uv run dalal doctor        # finds problems with the setup and says how to fix them
```

### Use `dalal` in every folder
Install the command once from this folder. There are two ways:

```
uv tool install --editable .      # linked: follows every change in this folder
uv tool install .                 # a copy: stays as it is until you install again
```

- **Linked** suits working on Dalal itself. If you move or delete the folder, `dalal` stops working.
- **If `dalal` shows an older version than `uv run dalal`,** it is a copy. Run
  `uv tool install --force --editable .` to replace it with a linked one.
- Run that same command again when the dependencies in `pyproject.toml` change.

## First start
The first `dalal` asks for a model, then opens the chat. Later starts go straight to the chat, which
begins with the model, the folder, the chat's id, the mode and what is loaded. MCP servers start in
the background, so you can type at once: the first message waits for them, and a line says when
they are ready.

![The first start asks which service runs your model](assets/setup.png)

![The start of a chat, with the model, the folder and the mode](assets/home.png)

The bar at the bottom shows how full the model's context is, then the model, the mode and the
folder. The gauge turns amber at 60% and red at 80%, when Dalal summarises the chat to make room.
It needs to know the context window, which `dalal configure` asks for if the server does not say.

| Key | What it does |
| --- | --- |
| Enter | sends the message, or chooses in a list |
| Alt+Enter | starts a new line |
| Up and Down | move in a list |
| Letters | search a long list, or jump to a choice, such as `y` for yes |
| Space | ticks a row where you can choose several |
| Esc or Ctrl+C | cancels the turn or the question |
| Ctrl+D | leaves the chat |

In the chat, type `/` for commands:

| Command | What it does |
| --- | --- |
| `/configure` | changes any setting without leaving the chat |
| `/profile` | switches to another saved model, such as from Azure to Ollama |
| `/model` | another model of the same service |
| `/mode`, `/theme` | when to ask, and the colours |
| `/mcp` | shows MCP servers: see their tools, restart, turn on or off, add one |
| `/tools`, `/skills`, `/recipe` | what the model can use |
| `/scheduler` | plans tasks for later and shows them, see [Scheduled tasks](#scheduled-tasks) |
| `/undo` | puts back the files that the last request changed |
| `/doctor` | looks for problems with the setup |
| `/status` | settings and token use |
| `/compact` | shortens the conversation to a summary |
| `/resume` | goes on with an earlier chat of this folder |
| `/cls`, or just `cls` | clears the screen, shows the start view again and keeps the conversation |
| `/clear` | starts a new conversation |
| `/help`, `/exit` | all commands and keys, and leaving |

When you choose from a list, Dalal asks whether the change is for this chat only or also for new
ones. With a value, such as `/mode auto` or `/profile Azure`, it is for this chat only.

In the terminal: `dalal`, `run`, `session`, `scheduler`, `configure`, `mcp`, `skills`, `recipe`, `plugins`,
`info` and `doctor`. Add `--help` to any of them. Options for a chat: `--provider`, `--model`, `--mode`, `--theme`
and `--no-anim`, which turns the animation off. Setting `NO_COLOR` turns the colours off.

**Files.** Type `@` and part of a name, and press Enter to take the first match: `explain @src/app.py`.
Dalal sends the file's text with your message, so the model does not have to look for it. This works
for text files inside the folder. Put quotes around a name with spaces: `@"my notes.txt"`.

**Undo.** `/undo` lists the files that your last request changed and puts them back once you agree.
Use it again to go back one request further. It asks separately about a file that changed again
since. It cannot undo what shell commands, MCP servers or plugins did, and it forgets everything
when you leave Dalal, so keep using Git for work that matters.

**Tokens.** A line after each reply says how many tokens went in and out. Every tool the model uses
sends the conversation again, so the first number can be much larger than your message. The part
"from cache" usually costs less. Dalal does not show money, because it does not know your prices.

**Fewer tokens.** Every message carries the descriptions of all tools. To keep that small, Dalal sends
only the names of a large MCP server's tools, and the model looks up the ones it needs. The first use
of a tool then takes one more step. If your model does not find its tools, choose the server in `/mcp`
and then "Send tool details every time". Turning off servers you do not need helps too.

**When something does not work,** run `/doctor`, or `dalal doctor` if the chat does not open. It
checks the key, the address, the model and each MCP server, and says how to fix what is wrong. It
asks before it sends a test message.

## Permissions
![Dalal shows the exact change and asks. The answer starts on No](assets/approval.png)

Before Dalal writes a file or runs a command, it shows the exact change or command and asks:

- **Yes** allows it once.
- **No** refuses it, and the model carries on without it. The question starts here, so pressing
  Enter by accident allows nothing.
- **Always** allows that exact command, or that tool, until you leave or clear the chat. Not offered
  for files outside the folder.

The mode decides what is asked about. Change it with `/mode`, or for good in `dalal configure`:

| Mode | Behaviour |
| --- | --- |
| `smart` (default) | reads freely, asks before writing or running commands |
| `approve` | asks before every tool |
| `auto` | runs everything, but still asks about files outside the folder |
| `chat` | no tools |

In `auto`, shell commands can reach anything your account can. Use it only where that is fine.

## Where your API keys are kept
Dalal looks in this order: the environment (the variables below, or the one named by `api_key_env`),
then where it saved the key you typed.

- **Windows, macOS and Linux with a desktop:** in the system's keyring, encrypted.
- **Linux without a keyring** (WSL, servers, containers): Dalal asks once whether to save the key in
  `~/.config/dalal/secrets.yaml`. Only your account can read that file, but it is **not encrypted**,
  so do not share or commit it. If you say no, the key is forgotten when you leave Dalal.

To use the file even where there is a keyring, add `key_storage: file` to your own `config.yaml`.
To remove a key from the file, delete its line.

The agent's file tools refuse to open `secrets.yaml`, and known keys are hidden from what the agent
sees. Commands it runs do not get your keys as variables, but a command can read any file that you
can, so look at a command before you allow it.

To keep keys encrypted on Linux without a desktop, install a keyring instead (`sudo apt install
--no-install-recommends gnome-keyring`) and enter the key again. Dalal then asks for the keyring's
password once after each restart.

## Set it up
![The setup menu, opened inside a chat with /configure](assets/configure.png)

`dalal configure`, or `/configure` in a chat, opens a menu:

- **Model and provider:** choose a service, enter its key, and pick a model from its list. Each one
  you set up is saved under a name, so you can switch between them.
- **Switch to a saved model,** or forget one.
- **Add an MCP server,** and once you have one, turn servers on or off or remove them.
- **Chat settings:** the permission mode and the colours.

Run it again at any time. Your current values are filled in, so Enter keeps them, and Esc leaves a
step without saving it. Before it saves a model it can send a short test message, which costs a few
tokens and shows whether the key, the address and tool use all work.

In a chat, changes work from your next message and the conversation goes on. After a change of
service, key or MCP servers the model no longer has its private reasoning from before, but it still
sees everything that was said. If a project's own settings win over yours, `/configure` says so.

## Models
These can be chosen by name: Anthropic, OpenAI, Azure, Amazon Bedrock, Google Gemini, OpenRouter,
Mistral, DeepSeek, xAI, Groq, Together AI, Hugging Face, Ollama and LM Studio. "Another server" takes
the address of any other OpenAI-compatible one. If a service's usual key variable is set, such as
`GEMINI_API_KEY` or `OPENROUTER_API_KEY`, setup uses it.

In the config file they come down to four providers:

| Provider | Models | Key variable |
| --- | --- | --- |
| `anthropic` | Claude | `ANTHROPIC_API_KEY` |
| `openai_compat` | OpenAI and all compatible servers | `OPENAI_API_KEY` (OpenAI only) |
| `azure` | GPT, Claude, DeepSeek, Grok, Llama, Mistral and others you have deployed | `AZURE_OPENAI_API_KEY` |
| `bedrock` | Claude, Nova, Llama, Mistral, GPT and other chat models on AWS | `AWS_BEARER_TOKEN_BEDROCK` |

**Azure** covers Azure OpenAI, Azure AI Foundry and Azure AI (Cognitive) Services. `model` is the
name of your deployment, and `api` is the kind of model behind it:

```yaml
provider: azure
base_url: https://my-resource.services.ai.azure.com   # any address the portal shows
api: responses        # GPT. For Claude: messages. For all others: chat
model: my-deployment
```

Claude needs the `services.ai.azure.com` address. Sign-in is by key only, not Entra ID.

**Bedrock** takes a Bedrock API key, which you create in the AWS console:

```yaml
provider: bedrock
base_url: https://bedrock-runtime.us-east-1.amazonaws.com   # your region
model: global.anthropic.claude-opus-5-6                     # /model lists what is available
```

To use an AWS profile, SSO or role instead of a key, install with
`uv tool install --force --editable . --with "openai[bedrock]"`. The packaged program supports only
the key.

The model has to be able to use tools. Models for images, speech or embeddings do not work here.

## Add tools and instructions
![An MCP server lists a folder, after Dalal has asked](assets/mcp.png)

**MCP servers.** The easy way is `dalal configure`, or `dalal mcp add` with nothing after it. Choose a
command on this computer (such as `npx`, `uvx` or `docker`) or a remote address, then give it a name
and a timeout. Dalal starts the server once, shows the tools it found, and saves it. If it fails you
can change the settings and try again. In a chat, `/mcp` does the same and can use the new server at
once. It also restarts a server that failed.

If a server needs a key, enter the *name* of the environment variable that holds it. Only the name is
stored, and the value is read when the server starts.

The same in one line, where `${NAME}` stands for a variable. Quote it, or your shell fills it in:

```
dalal mcp add memory -- npx -y @modelcontextprotocol/server-memory
dalal mcp add docs --url https://example.com/mcp --header 'Authorization=Bearer ${DOCS_TOKEN}'
dalal mcp list
dalal mcp remove docs
```

**Skills.** Put a folder with a `SKILL.md` in `~/.agents/skills`, or in `.dalal/skills` or
`.agents/skills` of a project. `dalal skills list` shows what was found.

```
---
name: release-notes
description: Write release notes from recent changes. Use when asked for a changelog.
---
Steps for the model to follow.
```

**Instructions.** `AGENTS.md` and `DALAL.md` files, from the project root down to the current
folder, are added to the system prompt. So is `DALAL.md` in the folder that `dalal info` shows
for the config file.

A project's own files are used only after you accept them, and again whenever they change. Each
MCP server that a project defines needs a separate yes.

## Scheduled tasks
A scheduled task is a request that Dalal sends at a time you choose. Write it in ordinary words:
```
/scheduler add every weekday at 9 summarise my unread mail
/scheduler add in 20 minutes remind me to call the office
/scheduler add on the 1st of every month at 10 list the invoices in this folder
/scheduler add every 2 hours check that the website answers
```

Dalal asks for what is missing, such as the time. It then asks which tools the task may use, shows
the finished task and saves it after your yes. You can also ask in the chat: "remind me tomorrow at 9
to send the report". The model then fills in the task, and you still confirm it.

| Command | What it does |
| --- | --- |
| `/scheduler` | shows the tasks and a menu |
| `/scheduler viewall` | shows all tasks and the next 24 hours |
| `/scheduler active` or `inactive` | shows the tasks that are on or off. With a name, turns that one on or off |
| `/scheduler add` | plans a task. Without words, it asks step by step |
| `/scheduler update NAME` | changes the time, the request, the tools or the name |
| `/scheduler delete NAME` | removes a task, after asking |
| `/scheduler run NAME` | runs it now |
| `/scheduler log NAME` | shows its last answers |

Part of a name is enough. Without a name, you choose from a list.

![A new task, with its next run and the tools it may use](assets/task.png)

![The answer of a task, and all tasks with the next 24 hours](assets/scheduler.png)

**When tasks run.** Tasks run while a Dalal chat is open, in any folder. To run them without a chat,
leave `dalal scheduler run` open in a terminal. Nothing is installed in Windows or Linux, so no task
runs while Dalal is closed or the computer sleeps. At the next start, Dalal lists what was missed and
asks what to run. A task runs in its own process, so you can go on typing, and its answer appears in
the chat. `/resume` can go on from that answer.

**What tasks may do.** Nobody is there to say yes, so a task uses only the tools you ticked, from
Dalal, plugins or MCP servers, and these run without asking. Everything else is refused, and so are
files outside the task's folder. Tick `shell` and `write_file` with care. A task stops after 30 minutes.

**Good to know.** Every run uses tokens, so "every minute" can get expensive. Tasks use your saved
model, not one chosen for a single chat. The API key must be saved or in an environment variable.

In the terminal there are `dalal scheduler`, `dalal scheduler list`, `add` and `run`.

## Recipes
A recipe is a saved request with parameters. Put this in `recipes/review.yaml`, next to the config
file that `dalal info` shows, or in `.dalal/recipes/` of a project:

```yaml
name: review
description: Review one file
parameters:
  file: {description: File to review}
  depth: {type: choice, choices: [quick, full], default: quick}
instructions: Be specific and cite line numbers.
prompt: Do a {{ depth }} review of {{ file }}.
```

```
dalal recipe list
dalal recipe show review        # read somebody else's recipe before you run it
dalal run --recipe review -p file=src/app.py
dalal run --recipe ./review.yaml -p file=src/app.py -p depth=full
```

In the chat, `/recipe review` asks for the values you leave out. Types are `string`, `number`,
`boolean` and `choice`. A recipe only writes the message: it cannot change the mode, the server or
the tools.

## Plugins
A plugin is a Python package that adds tools, slash commands, model providers or event watchers.
`examples/dalal-hello` is a complete one:

```python
from dalal.plugins import PluginApi, Risk

def count_words(text: str) -> str:
    """Count the words in a text."""
    return f"{len(text.split())} words"

def register(api: PluginApi) -> None:
    api.add_tool(count_words, risk=Risk.READ)   # without `risk`, Dalal asks before each call
```

```toml
[project.entry-points."dalal.plugins"]
hello = "dalal_hello:register"
```

Install plugins together with Dalal, then check them:

```
uv tool install --force --editable . --with ./examples/dalal-hello
dalal plugins list
```

- **A plugin runs with all your rights and can read your keys.** Install only those you trust.
- To turn one off, add `disabled_plugins: [hello]` to your config file.
- Plugins should not print. Use `context.print` in a command, or return text from a tool.
- The packaged program from a release, Homebrew or winget cannot use plugins.

The full interface, with comments, is in `src/dalal/plugins/api.py`.

## Saved chats and scripts
```
dalal session list              # chats from this folder; --all for every folder
dalal session resume            # the latest one, or give an id; in a chat: /resume
dalal session export ID -o chat.md
dalal run -t "Explain this project"
dalal run -t - --json < request.txt
```

Chats are saved as plain text with keys removed, in the file that `dalal info` shows. `run` never
asks questions: it refuses anything that needs approval unless you pass `--mode auto`.

## Release it
1. Set the same version in `pyproject.toml` and `src/dalal/__init__.py`. A test compares them.
2. Write the release notes in `docs/releases/TAG.md`, such as `docs/releases/v0.4.1.md`.
3. Push a tag such as `v0.4.1`. It must start with `v` and match the version. The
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

## Check it
```
uv run pytest
uv run ruff check .
uv run mypy src tests examples/dalal-hello/src
uv run lint-imports
```

Tests make no real API calls. They run on Windows, Linux (x64 and ARM) and macOS for every push to GitHub. Not
tested: live model servers of any provider, the chat in a macOS terminal, a real `brew install` or
`winget install`, the release workflow, and
scheduled tasks over several days or while a computer sleeps.

## License
MIT, see `LICENSE`.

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
