# Scheduled tasks
[Back to the README](../README.md)

A scheduled task is a request that Dalal sends at a time you choose. Write it in ordinary words:
```
/scheduler add every weekday at 9 summarise my unread mail
/scheduler add in 20 minutes remind me to call the office
/scheduler add on the 1st of every month at 10 list the invoices in this folder
/scheduler add every 2 hours check that the website answers
/scheduler add weekdays at 8 search the web for news about solar energy and mail me a summary
```

To get a thorough report with sources, tick `research`: `/scheduler add every monday at 9 research news about solar
energy`. See [Research](research.md).

For the web, see [Search and browser](browser.md). To send mail, a task needs an MCP server with a tool for
sending. Dalal looks for one and suggests it, and warns if there is none.

Dalal asks for what is missing, such as the time. It then asks which tools the task may use, shows
the finished task and saves it after your yes. You can also ask in the chat: "remind me tomorrow at 9
to send the report". The model then fills in the task, and you still confirm it.

## Two kinds of task

`/scheduler add` without words asks what the task should do:

| | Something you describe | Run a tool |
| --- | --- | --- |
| You give | a sentence, and the tools the model may use | one tool, and a value for each of its inputs |
| Who fills in the inputs | the model, from your sentence, at each run | you, once. They are the same at each run |
| Tokens | yes | none, unless you give the result to the model |

**Run a tool** works with every tool: Dalal's own, those of plugins and those of any MCP server. Each tool
says which inputs it needs, and Dalal asks for exactly those. A web search asks for `query`, another tool for
an address and a port:

```
✓ What should it do?  Run a tool
✓ A tool of  calc
✓ Which tool?  add
✓ a  20
✓ b  22
```

- Inputs that are required are asked first. The others are in a list, and you tick those you want to set.
- Yes or no, and fixed choices, are lists. Several values are separated by commas. Data with parts of its own
  is asked part by part, or typed as JSON.
- A value that does not fit is refused at once, for example a word where a number belongs.
- Then you choose: **show me the result**, **give the result to the model** ("summarise it and mail it to
  me"), or **run another tool**.
- Tools run in order, and all of them run, also if one fails. The answer starts with a list that Dalal makes
  itself, so you see what really ran, whatever the model says:

  ```
  • valet__gmail_list_messages: failed. Google API credentials error
  • web_search: done
  ```

  If one failed, the task is marked with a cross. If all failed, the model is not asked.
- `/scheduler update NAME` changes the inputs later, or adds a tool run to a task that has only a sentence.

Inputs are saved as you typed them, so do not type a password there.

## Choosing tools for the model

Each MCP server is one row. Open it to choose single tools:

![The server mslearn is open, and one of its three tools is ticked](../assets/tools.png)

| Key | What it does |
| --- | --- |
| `→` and `←` | open and close a row. Enter opens one too, if nothing in it is ticked |
| Space | ticks a tool, or on a server all its tools, also those it gets later |
| typing | searches the tools of all servers |
| Enter | done |

## Commands

| Command | What it does |
| --- | --- |
| `/scheduler` | shows the tasks and a menu |
| `/scheduler viewall` | shows all tasks and the next 24 hours |
| `/scheduler active` or `inactive` | shows the tasks that are on or off. With a name, turns that one on or off |
| `/scheduler add` | plans a task. Without words, it asks step by step |
| `/scheduler update NAME` | changes the time, the request, the tools and their inputs, or the name |
| `/scheduler delete NAME` | removes a task, after asking |
| `/scheduler run NAME` | runs it now |
| `/scheduler log NAME` | shows its last answers |

Part of a name is enough. Without a name, you choose from a list.

![A new task, with its next run and the tools it may use](../assets/task.png)

![The answer of a task, and all tasks with the next 24 hours](../assets/scheduler.png)

## Good to know

**When tasks run.** Tasks run while a Dalal chat is open, in any folder. To run them without a chat,
leave `dalal scheduler run` open in a terminal. Nothing is installed in Windows or Linux, so no task
runs while Dalal is closed or the computer sleeps. At the next start, Dalal lists what was missed and
asks what to run. A task runs in its own process, so you can go on typing, and its answer appears in
the chat. `/resume` can go on from that answer.

**What tasks may do.** Nobody is there to say yes, so the model uses only the tools you ticked, from
Dalal, plugins or MCP servers, and these run without asking. A tool that you filled in yourself runs with
those inputs only, and the model may not use it unless you also tick it. Everything else is refused, and so are
files outside the task's folder. Tick `shell` and `write_file` with care. A task stops after 30 minutes.

**What it costs.** Every run of the model uses tokens, so "every minute" can get expensive. Tasks use your saved
model, not one chosen for a single chat. The API key must be saved or in an environment variable.

In the terminal there are `dalal scheduler`, `dalal scheduler list`, `add` and `run`. There, Dalal starts
your MCP servers for a moment to see which tools they have.
