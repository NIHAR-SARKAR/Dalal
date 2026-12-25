# Security of Dalal Connect
[Overview](overview.md)

Whoever may write to your bot can have your computer read files, and with an approval change them and run commands. So
add only people you would let sit at your keyboard, and start Dalal in a folder made for this.

## What protects you
- **Nobody is allowed at first.** Each app has its own list, with ids that cannot be taken over: numbers for Telegram and
  Discord, the phone number for WhatsApp, the account for IRC. A name is never enough. In a group, both the group and
  the person must be allowed.
- **It asks first.** The same rules as in the console decide. In mode `smart`, writing and MCP tools are asked about.
  Commands, and files outside the folder, are asked about in every mode, also `auto`. Admin mode does not exist here.
- **An answer fits one question only.** Each has a random number and belongs to one exact call, one person, one chat and
  one time. Nobody else can answer it, not even in the same group. It ends after 10 minutes, when it is answered, or when
  the work is cancelled. There is no "always". Buttons can only say yes or no to a question. They cannot carry a command.
- **You see all of it.** A call that is too long to show whole is refused, not cut. Hidden characters are made visible.
  Where there are no buttons, you type `/approve ID`. Nothing runs without asking because an app has none.
- **Senders are checked.** Webhooks of Meta and LINE need a valid signature over the exact bytes. Without it, nothing is
  read. Every message is used once, also if it is sent again.
- **Chats are kept apart.** People do not see each other's chats, tasks or web pages, unless you choose to share.
- **One person is the owner**: the one named by `owner`, or else the first in `allowed_users`. Only the owner sees and changes
  all scheduled tasks, also those of the terminal, gives a task tools that change something, and changes what Dalal remembers.
  Each change is shown whole and asked about, in every mode. In a group, the others can read what the owner asks for.
- **Little gets out.** You see which tool ran and whether it worked, not what it returned. Errors say only that something
  went wrong. The details are in `dalal connect logs`. Known keys and tokens are blacked out everywhere.
- **Commands do not get the tokens** of your apps or the key of your model.
- **The [security check](../security.md)** looks at tool results, sent files and commands here too.

Taking somebody off the list (`dalal connect users deny telegram ID`) stops their work and their open questions at once.

## What to keep in mind
- The operators of the apps can read the messages: Telegram, Discord, Meta, LINE, and everybody in an IRC channel.
- Dalal can send files from the working folder to the chat without asking. In a group, the group sees them.
- An MCP server is shared by all chats. If it remembers things, one person may see what another one stored.
- Your profile (`/profile`) is part of every chat, so people you allow can ask about it.
- `messages_per_minute` limits how fast one person can use up tokens. It does not limit the costs of one request.
- `trust_nicknames` on IRC lets in everybody who takes the nickname. Use it only on a server of your own.

## Webhooks
The web server listens only on this computer (`127.0.0.1`). Something that speaks https has to pass messages on, such as
Caddy, nginx, Cloudflare Tunnel or ngrok. Let it pass on only the paths under `/webhooks/`, and `/files/` if LINE is to
get pictures. Do not set `host` to `0.0.0.0` on a computer that is open to the internet: that would be without encryption.

## The log
`dalal connect logs` reads `connect.log` in Dalal's data folder. It says who wrote, who was refused, what was asked and
how it was answered, and what failed. It never contains messages.
