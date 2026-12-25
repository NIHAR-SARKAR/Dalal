# Using Dalal(agent)
[Back to the README](../README.md)

## First start
The first `dalal` asks for a model, then opens the chat. Later starts go straight to the chat, which
begins with the model, the folder, the mode and what is loaded. MCP servers start in
the background, so you can type at once: the first message waits for them, and a line says when
they are ready.

![The first start asks which service runs your model](../assets/setup.png)

![The start of a chat, with the model, the folder and the mode](../assets/home.png)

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
| `/configure` or `/settings` | all settings in five tabs, see [Set it up](models.md#set-it-up) |
| `/profile` | what Dalal knows about you, and how it talks, see [About you](profile.md) |
| `/security` | the check for attacks and dangerous commands, see [Security check](security.md) |
| `/browser` | sets up web pages, signs in, searches, see [Search and browser](browser.md) |
| `/research` | researches a topic in rounds and writes a report, see [Research](research.md) |
| `/model` | another model, or one you saved, such as from Azure to Ollama |
| `/mode`, `/theme` | when to ask, and the colours |
| `/tokens` | `low` tells the model less about its tools, so each message costs less |
| `/mcp` | shows [MCP servers](mcp.md): see their tools, restart, turn on or off, add one |
| `/tools` | the tools of the model. `/tools choose` turns built-in ones on or off, see below |
| `/skills`, `/recipe` | instructions and saved requests |
| `/scheduler` | plans tasks for later and shows them, see [Scheduled tasks](scheduler.md) |
| `/undo` | puts back the files that the last request changed |
| `/doctor` | looks for problems with the setup |
| `/status` | settings and token use |
| `/compact` | shortens the conversation to a summary |
| `/resume` | goes on with an earlier chat of this folder |
| `/cls`, or just `cls` | clears the screen, shows the start view again and keeps the conversation |
| `/clear` | starts a new conversation |
| `/help`, `/exit` | all commands and keys, and leaving |

When you choose from a list, Dalal asks whether the change is for this chat only or also for new
ones. With a value, such as `/mode auto` or `/model Azure`, it is for this chat only.

In the terminal: `dalal`, `run`, `session`, `scheduler`, `configure`, `mcp`, `skills`, `recipe`, `plugins`,
`profile`, `browser`, `info` and `doctor`. Add `--help` to any of them. Options for a chat: `--provider`, `--model`, `--mode`, `--theme`
and `--no-anim`, which turns all animation off. To keep it off, use the tab Chat of `/configure`, or `animations: false`
in your `config.yaml`. Setting `NO_COLOR` turns the colours off.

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

**Fewer tokens.** The model remembers nothing between requests, so even a "hi" carries the instructions and the
descriptions of the tools. To keep that small, Dalal only names the tools that few chats need: clicking and typing
on web pages, the scheduler, research, what to remember about you, and those of a large MCP server. The model looks
up the ones it needs, which you see as a line such as "look up scheduler". The first use of a tool then takes one
more step. `/tools` shows which are only named. If your model does not find the tools of a server, choose it in `/mcp`
and then "Send tool details every time". Turning off servers you do not need helps too.

The tab Tools of `/configure` shows about how many tokens go with every request, and how many each tool adds. The number
changes while you turn things on and off, so you see what it saves before you save it.

`/tokens low`, or Token use in the tab Chat of `/configure`, shortens the descriptions of the other tools as well, which suits questions and small tasks. The model
then gets less advice, so go back to `/tokens normal` if it makes mistakes. Your permissions stay the same.

**Turn off tools you do not want.** The tab Tools of `/configure` has a switch for each built-in tool, and one for all
file tools or all web tools together. `/tools choose` lists them to tick. `/tools off shell` and `/tools on shell` do it for this chat only. In your `config.yaml` it is
`disabled_tools: [shell, web_act]`. It counts for chats, `dalal run` and scheduled tasks, and each tool less saves tokens.
Commands that you type, such as `/research` or `/browser search`, still work. Turning off `web_search` does not keep
the model off the internet if it may still run commands or open pages.

**When something does not work,** run `/doctor`, or `dalal doctor` if the chat does not open. It
checks the key, the address, the model and each MCP server, and says how to fix what is wrong. It
asks before it sends a test message.

## Permissions
![Dalal shows the exact change and asks. The answer starts on No](../assets/approval.png)

Before Dalal writes a file or runs a command, it shows the exact change or command and asks:

- **Yes** allows it once.
- **No** refuses it, and the model carries on without it. The question starts here, so pressing
  Enter by accident allows nothing.
- **Always** allows that exact command, or that tool, until you leave or clear the chat. Not offered
  for files outside the folder.

The mode decides what is asked about. Change it with `/mode`, or for good in `dalal configure`:

| Mode | Behaviour |
| --- | --- |
| `smart` (default) | reads and searches freely, asks before writing, running commands or using a web page |
| `approve` | asks before every tool |
| `auto` | runs tools, but still asks about commands and about files outside the folder |
| `chat` | no tools |

### Commands on your computer
Dalal cannot click in windows and menus, but it can use the console. Ask in ordinary words:

```
how much space is left on this disk?
which programs start with this computer?
install git
```

The model is told your system, such as "Windows 11" or "Kali GNU/Linux", the shell with its version, and what
installs programs there. So it writes `Get-ChildItem` or `dir` on Windows and `ls` on Linux. It uses PowerShell on
Windows and bash or zsh elsewhere, and can choose `cmd` or `sh` where a command needs it. The result goes back to
the model, which answers with it.

- **Dalal shows each command and asks before it runs, in every mode, also in `auto` and admin mode.** A command can
  do anything your account can, also outside the folder.
- "Always" covers that exact command until you leave or clear the chat. There is no "Always" for all commands.
- Commands get no keyboard input, so one that asks for a password, such as `sudo`, fails. They stop after 2 minutes,
  or up to 10 if the model asks for more time.
- Nobody can answer in a scheduled task or in `dalal run`. A task runs commands only if you ticked `shell` for it, and
  `dalal run` only with `--mode auto`.

### Admin mode
For work where questions are in the way, such as your own MCP server with many tools:

```
dalal -admin
```

`/admin` does the same inside a chat, and `/admin off` ends it. Reading in the folder runs without a question.
The first time the model uses any other tool, you choose:

| Answer | What it allows |
| --- | --- |
| Yes | this call |
| No | nothing |
| Always | this tool from now on, with any arguments and in any folder, also after a restart |
| Everything | every tool, until Dalal closes |

**Commands are the exception.** Dalal asks about each one, whatever you answered before.

- The model is told to do the work instead of asking for permission in words.
- "Always" holds only in admin mode. `/admin list` shows these tools, and `/admin forget NAME` asks again.
- For an MCP tool it belongs to that server. If its address or command changes, you are asked again.
- A website or the output of a tool can mislead a model, so use admin
  mode only for targets and computers where any mistake is acceptable.
- No file can turn it on, and scheduled tasks and `dalal run` do not have it.

Admin mode removes the questions of Dalal. What a model itself declines to do, or a filter of its provider, stays
as it is. If you do security tests with permission, write what you may test in `/profile`, under your rules, so
that the model knows it in every chat.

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
