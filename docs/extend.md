# Skills, recipes and plugins
[Back to the README](../README.md)

To add tools from MCP servers, see [MCP servers](mcp.md).

## Skills and instructions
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
uv tool install --force --editable . --with ./examples/dalal-hello
dalal plugins list
```

- **A plugin runs with all your rights and can read your keys.** Install only those you trust.
- To turn one off, add `disabled_plugins: [hello]` to your config file.
- Plugins should not print. Use `context.print` in a command, or return text from a tool.
- The packaged program from a release, Homebrew or winget cannot use plugins.

The full interface, with comments, is in `src/dalal/plugins/api.py`.
