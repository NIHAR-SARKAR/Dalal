# Configuration of Dalal Connect
[Overview](overview.md)

The tab **Connectors** of `/configure` changes most of this, and `dalal connect add NAME` asks for what is needed. Everything is in the section `connect` of your own `config.yaml`
(`dalal info` shows where). A project cannot change any of it. This shows all settings with their usual
values. `enabled` says which app is active. Only one may be, or `dalal connect start` stops with a message:

```yaml
connect:
  enabled: true
  defaults:
    permission_mode: smart        # chat, approve, smart or auto. Never admin
    session_scope: user_chat      # who shares a chat, see below
    max_concurrent_tasks: 3       # answers in the works at once
  webhook:                        # only for WhatsApp and LINE
    host: 127.0.0.1
    port: 8787
  approval_minutes: 10            # after that, a question counts as "no"
  messages_per_minute: 20         # for each person in each chat
  max_file_mb: 20
  channels:
    telegram:
      enabled: true
      allowed_users: ["123456789"]
      owner: ""                     # who sees all tasks. Empty: the first of allowed_users
      allowed_groups: ["-1001234567890"]
      token_env: DALAL_TELEGRAM_TOKEN
    discord:
      enabled: false
      allowed_users: ["123456789012345678"]
      allowed_guilds: ["234567890123456789"]   # servers
      allowed_groups: []                       # or single channels
      token_env: DALAL_DISCORD_TOKEN
    whatsapp:
      enabled: false
      allowed_users: ["491701234567"]
      backend: cloud_api                       # or bridge
      access_token_env: DALAL_WHATSAPP_TOKEN
      phone_number_id_env: DALAL_WHATSAPP_PHONE_ID
      app_secret_env: DALAL_WHATSAPP_APP_SECRET
      verify_token_env: DALAL_WHATSAPP_VERIFY_TOKEN
      api_version: v23.0
      webhook_path: /webhooks/whatsapp
      template: ""
      template_language: en_US
      bridge_url: ""
      bridge_secret_env: DALAL_WHATSAPP_BRIDGE_SECRET
    line:
      enabled: false
      allowed_users: ["U0123456789abcdef0123456789abcdef"]
      allowed_groups: []
      channel_access_token_env: DALAL_LINE_ACCESS_TOKEN
      channel_secret_env: DALAL_LINE_CHANNEL_SECRET
      webhook_path: /webhooks/line
      allow_push: true
      public_url: ""
    irc:
      enabled: false
      allowed_users: ["ann"]
      server: irc.libera.chat
      port: 6697
      tls: true
      nickname: DalalBot
      username: dalal
      channels: ["#my-team"]
      sasl: true
      trust_nicknames: false
      password_env: DALAL_IRC_PASSWORD
      server_password_env: DALAL_IRC_SERVER_PASSWORD
```

After changing the file, run `dalal connect restart`. `dalal connect users` changes a running Dalal at once.

## For every app
| Setting | Meaning |
| --- | --- |
| `group_trigger` | `mention_only` answers in groups only when mentioned, `all` answers every message of allowed people |
| `command_prefix` | what commands start with: `/`, on IRC `!` |
| `permission_mode`, `session_scope` | instead of the ones under `defaults` |
| `user_modes` | the most that one person may choose, such as `{"123456789": auto}` |
| `user_commands` | the only commands that one person may use, such as `{"123456789": [status, new]}` |

## Tokens
The settings hold only the **names** of variables. Dalal looks for the variable first, and then for what you typed in
`dalal connect add`, which is kept in the keyring of your system like the key of your model
([where keys are kept](../models.md#where-your-api-keys-are-kept)). There is no place in the file for a token.

## Who shares a chat
| `session_scope` | A chat belongs to |
| --- | --- |
| `user_chat` | one person in one place, also in each thread. This is the safest |
| `user` | one person, wherever in that app they write |
| `thread` | everybody in a thread |
| `chat` | everybody in a group |

With `chat` and `thread`, all allowed people in the group see and steer the same chat. Only the person who asked can
answer the questions that follow. Different apps never share a chat.
