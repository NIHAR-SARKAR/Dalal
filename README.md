# Dalal(agent)

A console AI agent in Python. It reads and edits files, searches and runs commands in the
current folder, and asks before it changes anything. You can extend it with MCP servers, skills,
recipes and plugins. All three phases of `docs/SPEC.md` are built.

## Install it
These work once the repository is public and has a release. They check the download's checksum.

```
curl -fsSL https://raw.githubusercontent.com/NIHAR-SARKAR/Dalal/master/scripts/install.sh | sh    # Linux, macOS
irm https://raw.githubusercontent.com/NIHAR-SARKAR/Dalal/master/scripts/install.ps1 | iex         # Windows PowerShell
```

## Run it from source
```
git clone https://github.com/NIHAR-SARKAR/Dalal
cd Dalal
```

You need [uv](https://docs.astral.sh/uv/) and Python 3.11 or later.

```
uv sync
uv run dalal configure     # choose a provider, store a key, pick a model
uv run dalal               # chat in the current folder
uv run dalal info          # versions, paths and settings
```

To use it in another folder, run `uv tool install .` here once, then `dalal` there.

Commands: `dalal`, `run`, `session`, `configure`, `mcp`, `skills`, `recipe`, `plugins` and `info`.
Add `--help` to any of them. Options: `--provider`, `--model`, `--mode`, `--theme`, `--no-anim`. In the chat, type `/help`.
Esc or Ctrl+C cancels a turn.

| Mode | Behaviour |
| --- | --- |
| `smart` (default) | reads freely, asks before writing or running commands |
| `approve` | asks before every tool |
| `auto` | runs everything, but still asks about files outside the folder |
| `chat` | no tools |

In `auto`, shell commands can reach anything your account can. Use it only where that is fine.

Keys come from the environment (the variables below, or the one named by `api_key_env`), then the
system keyring. They are never written to a file, and commands the
agent runs do not see them.

## Models
`dalal configure` asks for everything below and writes it to your config file.

| Provider | Models | Key variable |
| --- | --- | --- |
| `anthropic` | Claude | `ANTHROPIC_API_KEY` |
| `openai_compat` | OpenAI, OpenRouter, Groq, Ollama and other compatible servers | `OPENAI_API_KEY` (OpenAI only) |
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
`uv tool install . --with "openai[bedrock]"`. The packaged program supports only the key.

The model has to be able to use tools. Models for images, speech or embeddings do not work here.

## Add tools and instructions
**MCP servers.** Variables written as `${NAME}` are filled in when the server starts, so secrets
stay out of the file. Quote them, or your shell will fill them in first.

```
dalal mcp add memory -- npx -y @modelcontextprotocol/server-memory
dalal mcp add docs --url https://example.com/mcp --header 'Authorization=Bearer ${DOCS_TOKEN}'
dalal mcp list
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
uv tool install . --with ./examples/dalal-hello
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
dalal session resume            # the latest one, or give an id
dalal session export ID -o chat.md
dalal run -t "Explain this project"
dalal run -t - --json < request.txt
```

Chats are saved as plain text with keys removed, in the file that `dalal info` shows. `run` never
asks questions: it refuses anything that needs approval unless you pass `--mode auto`.

## Release it
1. Set the version in `pyproject.toml` and `src/dalal/__init__.py`.
2. Push a tag such as `v0.1.0`. The release workflow runs the tests, builds the programs and
   publishes them with checksums, a Homebrew formula and winget manifests.
3. Homebrew: copy `dalal.rb` from the release to `Formula/` in a repository of yours called
   `homebrew-tap`. People then run `brew install NIHAR-SARKAR/tap/dalal`.
4. winget: put the three `.yaml` files in a folder, run `winget validate FOLDER`, and send them to
   `microsoft/winget-pkgs` as a pull request.
5. PyPI: run `uv build`, then `uv publish`. People need this version to use plugins:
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

Tests make no real API calls. Not tested: macOS, live model servers of any provider, a real
`brew install`, and the GitHub workflows, which have only been checked with actionlint.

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
