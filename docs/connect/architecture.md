# How Dalal Connect is built
[Overview](overview.md)

It is one more front end, next to the console, `dalal run` and scheduled tasks. It has no agent of its own: each chat is an
`Agent` of `dalal.core` with the usual events, permission rules, tools and saved sessions.

```
chat app -> adapter -> Gateway.deliver -> access, limits, duplicates
                                       -> command?  Commands
                                       -> message?  Conversations -> Agent.run
chat app <- adapter <- Outlet <- Responder <- events of the agent
                              <- Approvals <- questions of the agent
```

| File in `src/dalal/connect` | What it does |
| --- | --- |
| `config.py` | the settings, and what they need |
| `models.py` | messages, files and buttons in the same form for all apps |
| `adapter.py` | `BaseChannelAdapter`, what every app must be able to do |
| `channels/` | one adapter for each app |
| `registry.py` | finds an adapter, and says what to install |
| `gateway.py` | `Keeper` keeps one app connected. `Gateway` runs all, checks each message, and stops cleanly |
| `webhooks.py` | the one web server (FastAPI) that WhatsApp and LINE share |
| `access.py` | who may do what, and how fast. Which chat a message belongs to |
| `conversations.py` | one agent for each chat, waiting messages, limits |
| `approvals.py` | questions, and who may answer them |
| `commands.py` | the commands, the same in every app |
| `responder.py`, `outlet.py`, `text.py` | show the work, send and try again, split and format |
| `media.py` | files in both directions |
| `store.py`, `audit.py` | `connect.db` and `connect.log` |

`cli/connecting.py` prepares the runtime like a chat does, and `cli/commands/connect_app.py` has the commands.

## Rules
- `dalal.connect` does not import `dalal.cli`. It gets what it needs in a `Backend`. `lint-imports` checks this.
- An adapter only translates. It decides nothing about permissions, and never calls the agent.
- What an app can do is in `capabilities`. Everything else raises `UnsupportedError`, and the caller has another way.
- `SetupError` means that trying again is useless. After any other failure, the `Keeper` connects again.
- The gateway writes a sign of life to `connect.db` every second and reads orders there. This is how `status`, `stop` and
  `restart` work from another terminal on every system.
- A chat waits for an approval without taking one of the places of `max_concurrent_tasks`.

## Another app
1. Add its settings to `config.py`, and its library to `registry.py` and `pyproject.toml`.
2. Write `channels/NAME.py` with a subclass of `BaseChannelAdapter`, and `ADAPTER = ...` at the end.
3. Test it against a small server on your computer, as in `tests/test_connect_telegram.py`. No test calls a real service.
