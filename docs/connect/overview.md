# Dalal Connect
[Back to the README](../../README.md)

Write to Dalal from Telegram, Discord, WhatsApp, LINE or IRC. It is the same agent as in the console: the same
model, tools, MCP servers, skills and saved chats, and the same questions before it changes something. It runs on your
computer, in a folder that you choose.

| App | How it connects | Needs an address on the internet | Buttons | Changes messages while it works | Files from Dalal |
| --- | --- | --- | --- | --- | --- |
| [Telegram](telegram.md) | long polling | no | yes | yes | yes |
| [Discord](discord.md) | a connection that stays open | no | yes | yes | yes |
| [WhatsApp](whatsapp.md) | webhook of Meta, or a bridge of yours | yes, or a bridge | yes | no | yes |
| [LINE](line.md) | webhook | yes | yes | no | pictures only |
| [IRC](irc.md) | a connection that stays open | no | no, you type | no | no |

Telegram is the easiest to start with.

## Install
With the program from the install command (`curl` or `irm`), there is nothing to install: it has all chat apps since version 0.8.1. The rest is for Dalal installed
with `uv` or `pip`.

There, each app needs a few extra packages. You do not have to install them yourself: when you add a connector, Dalal asks once and
gets them. This needs `uv` or `pip`, and an installation of Dalal with one of them. After `uv tool upgrade` or a new
installation Dalal may ask again.

To have them from the start, name the app when you install Dalal:

```
uv tool install --force "dalal-agent[telegram] @ git+https://github.com/NIHAR-SARKAR/Dalal"
```

`connect-all` takes all of them. From a folder with the source: `uv tool install --force --editable ".[connect-all]"`.

## Set it up in the settings
Run `dalal configure`, or type `/configure` in a chat, and open the tab **Connectors** (in a small window: Apps):

| Row | What it does |
| --- | --- |
| Active connector | Enter goes through the apps you have set up, and "off". **Only one is active at a time.** Esc saves |
| Listening | starts Dalal Connect in the background for the current folder, connects again, or stops it |
| Telegram, Discord, ... | opens one: make it active, who may use it, groups, how it behaves, token and connection, a test, delete |
| Add a connector | asks for all that a new one needs |

The first connector you add becomes the active one. For each later one Dalal asks whether to switch to it. The others keep
their tokens and settings. If Dalal Connect is running, it follows at once. You can set up each app once.

## Start with commands
```
dalal connect add telegram      # asks for the token and who may use it, and tries it
dalal connect start             # in the folder that Dalal is to work in
```

Now write to your bot. **Nobody can use it until you have added them.** If you do not know your id, write to the bot
first. Then `dalal connect users` shows who was turned away, and the line that lets them in.

## Commands on your computer
| Command | What it does |
| --- | --- |
| `dalal connect start` | listens until Ctrl+C. `--background` goes on after the terminal closes, `--only telegram` starts one app |
| `dalal connect stop` | stops it, also in the background. Work is ended cleanly and chats are saved |
| `dalal connect restart [NAME]` | reads the settings again and connects again |
| `dalal connect status` | which apps are connected, and what is wrong with the others |
| `dalal connect use NAME` | makes this app the active one |
| `dalal connect add NAME` | asks for all settings of an app, or changes them |
| `dalal connect remove NAME` | forgets its settings and tokens |
| `dalal connect test NAME` | checks the token. Sends no message |
| `dalal connect users` | who may use Dalal and who was turned away |
| `dalal connect users allow NAME ID` | lets somebody in. Also `deny`, `allow-group` and `deny-group` |
| `dalal connect logs` | who used it, what was approved, what went wrong. `-n 100` shows more |

The background process ends when the computer restarts. Nothing is installed in your system.

## Commands in the chat
With `/` in front, on IRC with `!`:

| Command | What it does |
| --- | --- |
| `/help`, `/start` | the list of commands |
| `/status` | what Dalal is doing |
| `/new` | starts a new chat |
| `/history`, `/resume [ID]` | the last messages, and going back to an earlier chat of yours |
| `/cancel` | stops the work and forgets what was waiting |
| `/approve ID`, `/reject ID` | answers a question. The buttons do the same |
| `/model [NAME]` | shows or changes the model, among those you saved with `dalal profile` or `/model` in the console |
| `/mode [MODE]` | shows or changes what runs without asking, up to what the owner allows |
| `/tools`, `/mcp`, `/skills` | what there is |
| `/task` or `/scheduler` | all scheduled tasks. `/task NAME` shows the last answer, `/task on`, `off` or `delete NAME` changes one, `/task add every day at 9 summarise the news` plans one |

- While Dalal works, you can send up to three more messages. They are answered in order.
- You can also ask in your own words: "show all my scheduled tasks", "remind me every Monday at 9", "turn the backup off",
  "remember that I like short answers", "research solar power". Dalal shows each change and waits for your Approve.
- `/task add` plans tasks that only read. Ask in words for one that uses other tools: the question names those that act,
  because nobody is asked when the task runs. The answer comes to the chat where the task was planned.
- The [owner](security.md) sees all tasks, also those of the terminal. Other people see only their own.
- Files you send go to `.dalal/inbox` in the working folder. Short text files are also given to the model directly.
  The model cannot see pictures or hear voice messages, unless one of your tools reads them.

## More
[Configuration](configuration.md) · [Security](security.md) · [How it is built](architecture.md)

## When something does not work
| What you see | What to do |
| --- | --- |
| `needs more packages` | add the connector in `/settings`, or run `dalal connect add NAME`, and say yes to the packages |
| `The packages could not be installed` | the message has the reason, and the command to try by hand |
| `needs: bot token (DALAL_...)` | run `dalal connect add NAME`, or set the variable where you start Dalal |
| `Dalal Connect runs already` | `dalal connect status` shows where. `dalal connect stop` ends it |
| the bot says "I only talk to people my owner has added" | `dalal connect users`, then the line it shows |
| no answer in a group | allow the group, and mention the bot. See the page of your app |
| `The web server could not start` | another program uses the port. Change it, see [Configuration](configuration.md) |
| WhatsApp or LINE say that the webhook fails | check that the https address leads to Dalal, and that `dalal connect status` says connected |
| `The model is not set up properly` | `dalal doctor` |
| anything else | `dalal connect logs` |

An app that loses its connection connects again by itself, with growing pauses of up to 5 minutes. A wrong token is not
tried again: correct it, then `dalal connect restart NAME`.
