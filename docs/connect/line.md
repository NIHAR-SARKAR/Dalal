# LINE
[Overview](overview.md)

You need an https address that leads to your computer.

## Set it up
1. Create a **LINE Official Account** and turn on the **Messaging API** for it. The channel is then on
   <https://developers.line.biz>.
2. Copy the **Channel secret** from the page Basic settings, and issue a **Channel access token (long-lived)** on the page
   Messaging API.
3. `dalal connect add line`, and enter both. Leave the users empty.
4. Let an https address lead to `http://127.0.0.1:8787`, for example with `cloudflared tunnel --url http://127.0.0.1:8787`.
5. `dalal connect start`, in the folder that Dalal is to work in.
6. On the page Messaging API, enter `https://YOUR-ADDRESS/webhooks/line`, turn on **Use webhook**, and press Verify. In the
   LINE Official Account Manager, turn off the automatic answers.
7. Write to the account. `dalal connect users` then shows your id, which starts with `U`, and the line that allows it.

## Groups
Allow the account to join groups (page Messaging API), and invite it. Then allow the group:
`dalal connect users allow-group line C...`. In groups, mention the account, or start with a command such as `/help`.

## Good to know
- **What it costs:** replies are free, but LINE allows one per message, and only for about a minute. Later answers are
  push messages, which count towards your monthly quota. With `allow_push: false` they are not sent, and
  neither are the answers of scheduled tasks. An approval takes a push, too: the question uses up the reply.
- Dalal does not say "still working" here, because each such message would count.
- LINE accepts no files from bots. JPEG and PNG pictures up to 1 MB work if you set `public_url` to your https address.
  LINE then fetches them from `/files/`, at an address that nobody can guess and that ends after 10 minutes.
- The buttons of a question are above the keyboard, and only on phones. Typing `/approve ID` works everywhere.
