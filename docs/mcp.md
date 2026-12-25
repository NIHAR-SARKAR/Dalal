# MCP servers
[Back to the README](../README.md)

[MCP](https://modelcontextprotocol.io) is a standard way to give an AI model tools: your files, a
database, a calendar, a cloud account. An MCP *server* offers the tools. Dalal is the *client*: it
starts or reaches the servers, tells your model which tools there are, asks you before one is used, and
shows the result. It does this in a terminal, in the same way on Windows, Linux and macOS.

- [Add your first server](#add-your-first-server)
- [Servers to try](#servers-to-try)
- [Servers that need a key](#servers-that-need-a-key)
- [Use the tools](#use-the-tools)
- [Manage servers during a chat](#manage-servers-during-a-chat)
- [Decide what runs without asking](#decide-what-runs-without-asking)
- [Use fewer tokens](#use-fewer-tokens)
- [MCP in scheduled tasks and scripts](#mcp-in-scheduled-tasks-and-scripts)
- [All settings](#all-settings)
- [Servers of a project](#servers-of-a-project)
- [When a server does not work](#when-a-server-does-not-work)
- [What is not supported](#what-is-not-supported)

## Add your first server
There are two kinds:

- **A command on this computer,** such as `npx`, `uvx`, `docker` or `python`. Dalal starts it and stops
  it again (MCP calls this *stdio*).
- **A remote address,** such as `https://example.com/mcp`, or a server that already runs on your
  computer, such as `http://127.0.0.1:9000/mcp` (MCP calls this *Streamable HTTP*).

**With questions.** Type `/mcp` in a chat and choose "Add an MCP server", or run `dalal mcp add` in a
terminal. The tab Tools of `/configure` has a switch for each server, and adds and removes them too. Dalal asks for the command or address, a name and a timeout. It then starts the server once,
shows the tools it found, and saves it. If that fails, you can change the settings and try again. In a
chat you can use the new server at once.

**In one line.** This is the same in PowerShell, Bash and Zsh:

```
dalal mcp add memory -- npx -y @modelcontextprotocol/server-memory
dalal mcp add docs --url https://learn.microsoft.com/api/mcp
dalal mcp list
dalal mcp remove docs
```

Everything after `--` is the server's own command. This way does not test the server, and it starts with
your next chat. `dalal doctor` checks it.

## Servers to try
Each of these was started with Dalal 0.4.1 on Windows, and answered with its tools. The first four
need [Node.js](https://nodejs.org) (`npx`) or [uv](https://docs.astral.sh/uv/) (`uvx`). None needs a key.

| Server | Gives the model | Add it |
| --- | --- | --- |
| Memory | notes it can find again in later chats | `dalal mcp add memory -- npx -y @modelcontextprotocol/server-memory` |
| Filesystem | the files of one folder you name | `dalal mcp add files -- npx -y @modelcontextprotocol/server-filesystem FOLDER` |
| Fetch | the text of web pages | `dalal mcp add fetch -- uvx mcp-server-fetch` |
| Time | the time, in any time zone | `dalal mcp add time -- uvx mcp-server-time` |
| Microsoft Learn | Microsoft's documentation | `dalal mcp add mslearn --url https://learn.microsoft.com/api/mcp` |
| Context7 | documentation of programming libraries | `dalal mcp add context7 --url https://mcp.context7.com/mcp` |

A server is a program that runs with your rights, and what it returns goes to your model. Add only
servers you trust.

## Servers that need a key
Dalal stores the *name* of an environment variable, never the key. Write `${NAME}` and put it in
single quotes, or your shell fills it in:

```
dalal mcp add github --url https://api.githubcopilot.com/mcp/ --header 'Authorization=Bearer ${GITHUB_TOKEN}'
dalal mcp add notes --env 'NOTES_TOKEN=${NOTES_TOKEN}' -- npx -y my-notes-server
```

Set the variable before you start Dalal:

| System | Command |
| --- | --- |
| Linux, macOS | `export GITHUB_TOKEN=...` (add it to `~/.bashrc` or `~/.zshrc` to keep it) |
| Windows | `setx GITHUB_TOKEN "..."`, then open a new terminal |

A server on your computer does not see your other variables. It gets basic ones, such as `PATH`, and
those you name with `--env`. Values whose names look like a key or token are hidden from the chat and
from saved chats.

## Use the tools
Ask in ordinary words. Naming the server helps when several could do the job:

```
use valet to list D:\PUBLIC\Dalal\assets and say in one line what it is for
```

![Dalal shows the tool call, asks, and then answers](../assets/mcp.png)

The yellow box shows the server, the tool and the exact values it would get. **Yes** allows it once,
**No** refuses it and the model goes on without it, and **Always** allows that tool until you leave or
clear the chat. The question starts on No.

A tool is called `server__tool`, such as `valet__fs_list_directory`. You see that name in `/tools`, in
scheduled tasks and in the lines above the answer.

You can combine servers in one request: "find the newest Azure Functions limits with mslearn and put
them in limits.md". Dalal's own tools for files, search and the shell work next to them.

## Manage servers during a chat
`/mcp` shows every server with its number of tools, or what went wrong. Choose one to:

- see its tools,
- restart it, which helps after you changed or updated it,
- turn it on or off,
- choose when the model gets the details of its tools.

The conversation goes on. After a change, the model no longer has its private reasoning from before, but
it still sees everything that was said. "Always" answers for a restarted server are forgotten.

Servers start in the background and all at once, so you can type straight away. Your first message waits
until they are ready. A server that fails shows a warning and does not stop the chat.

## Decide what runs without asking
Dalal treats every MCP tool as one that can change things, so in the usual mode, `smart`, it asks each
time. To be asked less:

- Answer **Always** for one tool in one chat.
- Add the server with `--trusted`. Tools that the server itself marks as read-only then run without
  asking, and all others still ask. Use this only for servers you trust to be honest.
- Start with `dalal -admin` and answer **Always** once per tool. That is kept for later chats in
  [admin mode](guide.md#admin-mode).
- `/mode auto` runs all MCP tools in this chat without a question. `/mode approve` asks for everything.

## Use fewer tokens
The descriptions of all tools normally go with every message, and a large server can add thousands of
tokens. Dalal keeps this small:

- It shortens the descriptions of the arguments.
- If a server's descriptions are longer than 2,000 characters, the model gets only the names of its
  tools. It looks up the ones it needs, which you see as a line such as "look up
  valet__fs_list_directory". The first use of a tool then takes one more step.

If a small model has trouble finding tools, choose the server in `/mcp` and then "Send tool details
every time". Turning off servers you do not need helps too.

## MCP in scheduled tasks and scripts
**Scheduled tasks** can use your servers. You open a server and tick single tools, or tick all of
it. Or choose one tool and fill in its inputs, and it runs without the model. A task starts only the servers it needs. See [Scheduled tasks](scheduler.md).

```
/scheduler add weekdays at 9 use mslearn to look for news about Azure Functions
```

**Scripts** use `dalal run`, which never asks. It refuses tools that would need your yes, so either use a
`--trusted` server and its read-only tools, or allow everything:

```
dalal mcp add mslearn --url https://learn.microsoft.com/api/mcp --trusted
dalal run -t "use mslearn to explain what Azure Functions costs, in three lines"

dalal run --mode auto -t "use fetch to read https://example.com and summarise it"
```

`--mode auto` also allows writing files and running commands. Use it only where that is fine.

## All settings
Servers are kept in `config.yaml`. `dalal info` shows where that file is.

```yaml
extensions:
  memory:
    type: stdio
    command: npx
    args: ["-y", "@modelcontextprotocol/server-memory"]
  github:
    type: http
    url: https://api.githubcopilot.com/mcp/
    headers: {Authorization: "Bearer ${GITHUB_TOKEN}"}
    timeout: 120
```

| Setting | For | Meaning |
| --- | --- | --- |
| `type` | all | `stdio` for a command, `http` for an address |
| `command`, `args` | stdio | the program and its arguments |
| `env` | stdio | variables for the program |
| `url`, `headers` | http | the address, and what is sent with each request |
| `timeout` | all | seconds to start, and for each call: 60 unless you change it, at most 3600 |
| `enabled` | all | `false` keeps the server but does not start it |
| `trusted` | all | `true` lets tools marked as read-only run without asking |
| `tool_details` | all | `auto`, `always` or `on_demand`, see [Use fewer tokens](#use-fewer-tokens) |

`${NAME}` works in the command, arguments, variables, address and headers. A server's name has up to 31
letters, digits, dashes and single underscores.

## Servers of a project
A project can bring its own servers in `.dalal/config.yaml`, in the same form, so that a team shares them.
Dalal shows you the exact command or address and asks before it starts one, and asks again if it changes.
A project cannot mark its own server as trusted.

## When a server does not work
Run `/doctor`, or `dalal doctor` in a terminal. It starts each server and says what is wrong.

| Message | What to do |
| --- | --- |
| the command was not found | Install the program, such as Node.js for `npx`. Then open a new terminal |
| did not start within 60 seconds | The first start often downloads the server. Try again, or raise `timeout` |
| the variable NAME is not set | Set it, then start Dalal from a new terminal |
| anything else | It comes from the server, with the last lines of its own output |

## What is not supported
- Only *tools* are used. A server's *resources* and *prompts* are not shown, and it cannot ask you
  questions or use your model.
- There is no sign-in through the browser (OAuth). Use a key in a header.
- The older HTTP+SSE transport is not supported, only stdio and Streamable HTTP.
- Pictures and sound from a tool are not passed on, only text. Text over 50,000 characters is cut.
