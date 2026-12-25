# IRC
[Overview](overview.md)

## Set it up
1. Choose a nickname for the bot. If the network has accounts, register it with NickServ, so that nobody else can take it.
2. `dalal connect add irc`, and enter the server, the nickname, the channels and the password of the bot's account.
3. `dalal connect start`, in the folder that Dalal is to work in.
4. Sign in to your own account on that network, and write to the bot: `/msg DalalBot hello`.

## Who may use it
Anybody can take a free nickname. So Dalal asks the server which **account** a person is signed in to (WHOIS), and the list
of users holds accounts. People without an account get no answer.

If your server has no accounts, `trust_nicknames: true` uses nicknames instead. Then everybody who takes the nickname gets
in. Do this only on a private server.

## Channels
Dalal answers in the channels it joins, when a message starts with its nickname (`DalalBot: hello`) or with a command
(`!help`). It ignores everything else.

- Commands start with `!`, because IRC programs keep `/` for themselves.
- There are no buttons. Dalal shows the question, and you type `!approve ID`.
- In a channel everybody can read the question and the answer. Use private messages for anything else.

## Settings
- `tls: true` encrypts, and checks the certificate. With `tls: false` the password is sent openly.
- `sasl: true` signs in while connecting. If your server does not know SASL, `sasl: false` tells NickServ the password.
- `server_password_env` is for servers with a password of their own, or a bouncer.

## Good to know
Answers are plain text in short lines, about one a second, because servers throw out who sends faster. Very long answers
are cut, with a note. Files are not possible.
