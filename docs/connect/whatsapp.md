# WhatsApp
[Overview](overview.md)

There are two ways. Both are for direct chats. The official one is recommended.

## The Cloud API of Meta
You need a Meta developer account and an https address that leads to your computer.

1. On <https://developers.facebook.com>, create an app of the type Business and add **WhatsApp**. Under **API Setup** you
   find a test number, its **Phone number ID**, and an access token. That token ends after a day. For a lasting one,
   create a system user in the Business settings, with the permission `whatsapp_business_messaging`.
2. Copy the **App secret** from **App settings > Basic**, and make up a long text as the **verify token**.
3. `dalal connect add whatsapp`, and enter these four. Users are phone numbers with the country code, such as
   `491701234567`.
4. Let an https address lead to `http://127.0.0.1:8787`, for example with `cloudflared tunnel --url http://127.0.0.1:8787`.
5. `dalal connect start`, in the folder that Dalal is to work in.
6. In the app of Meta, open **WhatsApp > Configuration**. Enter `https://YOUR-ADDRESS/webhooks/whatsapp` and the verify
   token. Dalal must be running for this. Then subscribe to **messages**.

- **24 hours:** Meta allows ordinary messages only until 24 hours after the last one from the user. This matters for the
  answers of scheduled tasks. If you have an approved template, put its name under `template`. Dalal then sends it, and
  the user has to write before the next answer can come. The late answer itself is not sent, only logged as undelivered.
- Messages cannot be changed afterwards, so during long work you get "Still working" now and then.
- Meta may charge for messages.

## A bridge of your own
If you have another program that speaks WhatsApp, Dalal can talk to it. Dalal contains no such program. Unofficial ones
break the terms of WhatsApp, and your number can be blocked.

Choose "A bridge of your own" in `dalal connect add whatsapp`. Both sides know one secret and sign each request:

```
X-Dalal-Timestamp: seconds since 1970, at most 5 minutes old
X-Dalal-Signature: sha256=HMAC-SHA256(secret, timestamp + "." + body), as hex
```

**The bridge sends** a message as `POST /webhooks/whatsapp` to Dalal's web server:

```json
{"id": "unique", "from": "491701234567", "chat_id": "491701234567", "name": "Ann", "text": "hello", "timestamp": 1767225600,
 "reply_to": "", "is_group": false, "mentioned": false,
 "attachments": [{"id": "m1", "kind": "document", "name": "a.pdf", "mime": "application/pdf", "size": 1000}]}
```

`id` and `from` are needed. For a group set `is_group`, the group's `chat_id`, and `mentioned` if the bot was. The group
must be allowed: `dalal connect users allow-group whatsapp CHAT_ID`.

**The bridge answers** these requests:

| Request | What it does |
| --- | --- |
| `GET /health` | 200, with `{"account": "name"}`. 401 or 403 if the signature is wrong |
| `POST /messages` | sends `{"chat_id", "text", "reply_to"}`, and returns `{"id": "..."}` |
| `POST /files?chat_id=&name=&caption=` | sends the file in the body. The address is not part of the signature |
| `GET /media/ID` | returns the bytes of an attachment |

After 429 or a 5xx, Dalal tries again.
