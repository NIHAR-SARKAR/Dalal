# About you
[Back to the README](../README.md)

Tell Dalal once who you are and what you like. It then knows it in every chat, in `dalal run` and in
scheduled tasks. "Mail it to me" works, because it knows the address.

Type `/profile` in a chat, or run `dalal profile`. The tab You of `/configure` has the same details, memory, tone and
rules:

| Command | What it does |
| --- | --- |
| `/profile` | the menu, with suggestions such as name, email, language and links |
| `/profile show` | everything Dalal knows |
| `/profile set Email: me@example.com` | saves or changes one detail |
| `/profile remember I work in the mornings` | adds a line to its memory |
| `/profile forget mornings` | finds that line and removes it |

![The menu of /profile, with the saved details](../assets/profile.png)

You can also just say it in a chat:

| You say | What happens |
| --- | --- |
| "save my info for next time", or "who am I?" while nothing is saved | Dalal asks for your name, email, language and so on. Enter skips a question, Esc ends |
| "my name is Asha and my email is ..., remember it" | saved in `USER.md` |
| "always answer in short sentences, also in later chats" | saved in `SOUL.md` or `MEMORY.md` |
| "remember that my team meets on Mondays" | saved in `MEMORY.md` |
| "forget my email" | removed |

What the model wants to save or remove is shown to you first, and happens only after your yes. The model
chooses the file, so look at the lines before you agree.

## The files
They are in `.dalal/workspace` in your home folder. They are plain text, so you can also change them
with any editor.

| File | What is in it | How much is sent |
| --- | --- | --- |
| `USER.md` | your details, one per line: `- Name: Asha` | 4,000 characters |
| `SOUL.md` | how Dalal should talk | 4,000 |
| `AGENT.md` | your rules for its work | 8,000 |
| `memory/MEMORY.md` | what it should remember. The newest lines count | 6,000 |

A file that does not exist costs nothing. What is in them is sent with every message, so short files save
tokens. A change counts for new chats, and the open chat hears of it with your next message.

**What not to write there:** passwords, PINs and keys. The texts go to the service that runs your model.
Dalal refuses lines that look like a secret, but it cannot recognise all of them.

Rules for one project belong in an `AGENTS.md` or `DALAL.md` in that project, see
[Skills, recipes and plugins](extend.md).

Looking for saved models? They are in `/model`.
