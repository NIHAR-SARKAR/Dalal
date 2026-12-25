<p align="center">
  <img src="assets/dalal-logo.png" width="140" alt="The Dalal logo: a green arrow in the shape of a D, with a terminal prompt">
</p>

<h1 align="center">Dalal(agent)</h1>

<p align="center"><b>The MCP client that lives in your console.</b><br>
One command to install. The same on Windows, Linux and macOS.</p>

<p align="center">
  <a href="#install">Install</a> ·
  <a href="#start-in-two-minutes">Start</a> ·
  <a href="docs/mcp.md">MCP guide</a> ·
  <a href="#scheduled-jobs">Scheduled jobs</a> ·
  <a href="#agentic-tasks">Agentic tasks</a> ·
  <a href="#guides">All guides</a>
</p>

> **Why "Dalal"?** *Dalal* (दलाल) is the Hindi word for an agent: the person who knows a guy, who knows
> a guy, who can get it done by Tuesday. Ours works the same way, only the guys are language models and
> MCP servers. It makes the calls, handles the paperwork and shows you the deal before you sign.
> Unlike the traditional kind, it asks before it changes anything, writes down everything it did, and
> has never once said "trust me, my friend, special price". Its commission is paid in tokens.

<p align="center">
  <img src="assets/demo.gif" alt="Dalal asks before it uses a tool of an MCP server, asks before it runs a console command and answers with the result, researches a question on the web and sums it up, then schedules a weekly research, runs a task and shows all tasks">
</p>

Connect [MCP](https://modelcontextprotocol.io) servers to the AI model of your choice, and use their
tools by asking in ordinary words. No desktop app, no configuration file to write by hand.

- **MCP client first.** Local and remote servers, added in one line or by answering a few questions, and
  switched on and off in the middle of a chat.
- **Scheduled jobs.** "Every weekday at 9, ..." runs a request with exactly the tools you ticked, or one
  tool with inputs you filled in, without the model.
- **Agentic tasks.** It reads and edits files, runs commands and uses several servers until the job is done.
- **Search and browser.** It looks things up on the web, reads pages, and clicks and types when you agree.
- **Research.** `/research` searches in rounds, compares websites, checks each quote and writes a report with
  its sources. You can stop it and go on later.
- **From your phone.** Write to it from Telegram, Discord, WhatsApp, LINE or IRC. Only people you add get an answer.
- **Knows you.** Your name, address and preferences, saved once, in every chat and job.
- **Few tokens.** Only the tools that most chats need are described to the model. `/configure` shows about what each
  tool costs, and you turn off those you do not want.
- **You stay in charge.** It shows the exact call, change or command and waits for your yes. It also looks for
  hidden orders in web pages, mails and files, and for dangerous commands.

## Install

**Linux and macOS**
```
curl -fsSL https://raw.githubusercontent.com/NIHAR-SARKAR/Dalal/master/scripts/install.sh | sh
```

**Windows PowerShell**
```
irm https://raw.githubusercontent.com/NIHAR-SARKAR/Dalal/master/scripts/install.ps1 | iex
```

That is one program file. Dalal itself needs no Python, Node.js or Docker, and the download is checked
against its checksum.

| System | How |
| --- | --- |
| Windows | the PowerShell command |
| Linux on x64 | the `curl` command |
| Linux on ARM, such as a 64-bit Raspberry Pi | the `curl` command |
| WSL, containers and servers over SSH | the `curl` command. No desktop is needed |
| Mac with an Intel processor | the `curl` command |
| Mac with an Apple processor | `uv tool install git+https://github.com/NIHAR-SARKAR/Dalal` |
| Android phone | the `curl` command, inside Kali, Ubuntu or Debian in Termux |

The [installation guide](docs/install.md) has the details, updating, removing, and running from source.

## Start in two minutes
**1. Open it.** The first start asks which service runs your model, and for its key.
```
dalal
```

**2. Add an MCP server.** This one searches Microsoft's documentation and needs no key or other program:
```
dalal mcp add mslearn --url https://learn.microsoft.com/api/mcp
```

**3. Ask.** Start `dalal` again and type:
```
use mslearn to explain what Azure Functions costs, in three lines
```

Dalal shows the tool it wants to use. Choose Yes, and the answer follows.

## The MCP client
![Dalal shows the call to an MCP server, asks, and then answers](assets/mcp.png)

| Feature | What it does |
| --- | --- |
| **Local and remote** | starts servers with `npx`, `uvx`, `docker` or any command, and connects to Streamable HTTP addresses |
| **Tested when you add it** | the questions in `/mcp` start the server once and show its tools before saving it |
| **Live control** | `/mcp` adds, restarts and switches servers without ending the chat |
| **Asks first** | unless you choose otherwise, each call waits for your yes, with its exact values on screen |
| **Fewer tokens** | for a large server the model gets only the names of the tools, and looks up what it needs |
| **Keys stay out** | the settings hold the name of a variable, never the key |
| **Quick start** | servers start in the background, all at once. One that fails does not stop the others |
| **Safe with projects** | a server that a project brings starts only after you have seen its command and agreed |
| **Finds problems** | `/doctor` checks every server and says how to fix it |

A few servers to try. The same line works in PowerShell, Bash and Zsh:

```
dalal mcp add memory   -- npx -y @modelcontextprotocol/server-memory
dalal mcp add fetch    -- uvx mcp-server-fetch
dalal mcp add time     -- uvx mcp-server-time
dalal mcp add context7 --url https://mcp.context7.com/mcp
```

Rather answer questions? Run `dalal mcp add`, or type `/mcp` in a chat. The
**[MCP guide](docs/mcp.md)** covers keys, trust, all settings, projects, and what is not supported.

## Scheduled jobs
Write the time in ordinary words. Dalal works it out by itself, without spending tokens on it:

```
/scheduler add weekdays at 9 use mslearn to look for news about Azure Functions
/scheduler add every 2 hours check that the website answers
/scheduler add on the 1st of every month at 10 list the invoices in this folder
```

![A list of tools. One tool of an MCP server is ticked](assets/tools.png)

You tick the tools a job may use, from Dalal and from each MCP server. Everything else is refused, because
nobody is there to say yes. `/scheduler` shows what comes next and what the last runs answered:

![The answer of a task, and all tasks with the next 24 hours](assets/scheduler.png)

Jobs run while a chat is open, or without one while `dalal scheduler run` is open in a terminal. Nothing is
installed in your system. More in the [scheduler guide](docs/scheduler.md).

## Agentic tasks
Give it a goal instead of a step. Dalal lets the model read, search, edit, run commands and use your MCP
servers, look at each result, and go on until the goal is reached:

```
the tests fail, find out why and fix it
compare our API with the current documentation in context7 and list what is outdated
```

![Dalal shows the exact change and asks. The answer starts on No](assets/approval.png)

- **Four modes:** `smart` asks before writing and running, `approve` always asks, `auto` runs tools
  but still asks about commands and files outside the folder, and `chat` uses no tools.
- **Commands for your system:** ask in ordinary words, such as "how much space is left on this disk?". The model
  knows your system and writes the command for PowerShell, `cmd`, bash or zsh. Dalal shows it and asks before it
  runs, in every mode.
- **Admin mode:** `dalal -admin` runs every tool and asks at most once about each, but still about each command.
- **`/undo`** puts back the files that the last request changed.
- **In scripts:** `dalal run -t "..."` answers once and ends, with `--json` for other programs.
- **Reusable:** save a request with parameters as a recipe, and add your own instructions as skills.

More in the guide to [using Dalal](docs/guide.md).

## Search, browser and what it knows about you
```
what is new in the latest Python version? two sentences, with the source
remember that I like short answers
/scheduler add weekdays at 8 search the web for news about solar energy and mail me a summary
```

- **Search** needs no key and no browser. The words of a search go to DuckDuckGo, or to Exa if that fails.
- **Pages** open in the Chrome, Edge, Brave or Chromium you have, through the open source Playwright. Dalal
  asks before it clicks or types. `/browser` opens a window where you sign in yourself.
- **`/profile`** keeps your details, preferences and what to remember, in plain text files on your computer.
- **Mail** goes out through an MCP server of yours that has a tool for sending.

More in the guides to [search and browser](docs/browser.md) and [your profile](docs/profile.md).

## Research a topic
```
/research are sodium batteries ready for cars?
```

Dalal plans questions, searches, reads pages from different websites, compares them, looks for gaps and searches
again. A fact counts only if its quote really is on the page, and as confirmed only if two websites say it. You get
a `.md` or `.txt` report with all sources, and a log of every step. Esc pauses it, and `/research resume` goes on.
It also works at a set time: `/scheduler add every monday at 9 research news about solar energy`.
It uses the tokens of your model, and you set how many rounds it may take. At the end you see what it took and
found:

![The card at the end of a research, with tokens, tool calls, sources and statements](assets/research-summary.png)

More in the [research guide](docs/research.md).

## From Telegram, Discord, WhatsApp, LINE and IRC
```
uv tool install --force "dalal-agent[telegram] @ git+https://github.com/NIHAR-SARKAR/Dalal"
dalal connect add telegram
dalal connect start
```

**Dalal Connect** answers in your chat app with the same model, tools and MCP servers, from a folder on your computer.
`/configure` has a tab **Connectors** to add several apps and choose the active one. Nobody can use it until you add them. It asks before it changes something, with buttons where the app has them, and only
the person who asked can say yes. The single program file has no chat apps, so this needs [uv](https://docs.astral.sh/uv/).

More in the guide to [Dalal Connect](docs/connect/overview.md).

## Your model, your choice
Anthropic, OpenAI, Azure, Amazon Bedrock, Google Gemini, OpenRouter, Mistral, DeepSeek, xAI, Groq,
Together AI, Hugging Face, and any other OpenAI-compatible server. With **Ollama** or **LM Studio** the
model runs on your own computer. `/model` switches between the ones you saved. The model must be able to
use tools.

![The first start asks which service runs your model](assets/setup.png)

Keys go into your system's encrypted keyring where there is one. The guide to
[models, settings and keys](docs/models.md) says what happens where there is none.

## Guides
| Guide | What is in it |
| --- | --- |
| [Installation](docs/install.md) | each system, Android, updating, removing, from source |
| [MCP servers](docs/mcp.md) | adding, keys, permissions, all settings, problems |
| [Scheduled tasks](docs/scheduler.md) | planning, tools, missed runs |
| [Search and browser](docs/browser.md) | searching, sign-ins, web pages in tasks, privacy |
| [Research](docs/research.md) | how it works, what "confirmed" means, reports, settings, costs |
| [Dalal Connect](docs/connect/overview.md) | Telegram, Discord, WhatsApp, LINE and IRC: setup, settings, security |
| [Security check](docs/security.md) | hidden orders in web pages and files, dangerous commands |
| [About you](docs/profile.md) | your details, how Dalal talks, its memory |
| [Using Dalal](docs/guide.md) | keys and commands, files, undo, tokens, permissions, saved chats |
| [Models, settings and keys](docs/models.md) | each service, Azure, Bedrock, where keys are kept |
| [Skills, recipes and plugins](docs/extend.md) | your own instructions, saved requests, Python tools |
| [Checks and releases](docs/development.md) | tests, what is untested, how to publish a version |
| [Specification](docs/SPEC.md) | how it is built |

The pictures show the real program with a real model, Mistral-Large-3 on Azure. The animation leaves out most of
the waiting. The MCP servers in them are one of our own, called valet, and mslearn from Microsoft.

Found a problem? [Tell us](https://github.com/NIHAR-SARKAR/Dalal/issues), with what `dalal doctor` says.

## License
MIT, see [LICENSE](LICENSE).
