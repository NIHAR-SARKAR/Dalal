# Discord
[Overview](overview.md)

## Set it up
1. On <https://discord.com/developers/applications>, choose **New Application**, then the page **Bot**, then **Reset
   Token**. Copy the token.
2. On the page **OAuth2**, tick `bot` and `applications.commands`, and then the permissions View Channels, Send Messages,
   Send Messages in Threads, Embed Links, Attach Files and Read Message History. Open the address it shows, and add the
   bot to your server.
3. `dalal connect add discord`, and paste the token. For the ids, turn on **Settings > Advanced > Developer Mode** in
   Discord. Then a right click on a person offers **Copy User ID**.
4. `dalal connect start`, in the folder that Dalal is to work in, and send your bot a direct message.

## Servers and channels
Right-click the server and choose **Copy Server ID**. Put it under `allowed_guilds` in
[config.yaml](configuration.md). For a single channel instead:
`dalal connect users allow-group discord CHANNEL_ID`. Other members of the server still cannot use it: each person must
be on the list of users.

- Mention the bot or reply to it. Each thread is a chat of its own.
- The commands are also in Discord's own menu that opens with `/`. Everybody sees them, and only allowed people can use
  them. It can take a while until they appear.
- With `group_trigger: all` the bot reads all messages. For this, turn on **Message Content Intent** on the page Bot.

## Good to know
- Questions come in a box with buttons. Answers appear while they are written.
- How large a file may be depends on your Discord server.
