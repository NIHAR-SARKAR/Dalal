# Telegram
[Overview](overview.md)

## Set it up
1. In Telegram, open a chat with **@BotFather** and send `/newbot`. Choose a name. You get a token such as
   `123456:ABC...`. Keep it secret.
2. `dalal connect add telegram`, and paste the token. Leave the users empty if you do not know your number.
3. `dalal connect start`, in the folder that Dalal is to work in.
4. Write to your bot. It tells you your number. Then run `dalal connect users allow telegram NUMBER`.

No address has to be open to the internet: Dalal asks Telegram for new messages.

## Groups
Add the bot to the group and mention it. `dalal connect users` then shows the line that allows the group, such as
`dalal connect users allow-group telegram -1001234567890`. The bot answers when you mention it, reply to it or use a
command. If it does not react to a mention, or if you want `group_trigger: all`, send `/setprivacy` to @BotFather, choose
Disable, and add the bot to the group again. Topics are separate chats.

## Good to know
- Answers appear while they are written. Long ones come in parts.
- Questions have buttons. They disappear only when you answer in time, but an old button does nothing.
- Telegram lets bots fetch files up to 20 MB.
- `Conflict` in `dalal connect logs` means that another program uses the same token.
