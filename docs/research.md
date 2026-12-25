# Research
[Back to the README](../README.md)

Dalal searches the web in several rounds, reads the pages, compares what they say, looks for what is missing,
and writes a report with its sources. You start it and can go and have a coffee.

```
/research are sodium batteries ready for cars?
```

Or ask in the chat: "research the best heat pumps for an old house and write a report". Dalal shows what it
will do, and starts after your yes. Without a chat: `dalal research start "your topic"`.

## What happens
1. **Plan.** The model turns your topic into up to 6 questions and the first searches.
2. **Search and read.** Up to 4 searches and 6 new pages in each round, from different websites.
3. **Take out facts.** Each fact needs a quote. Dalal checks that the quote really is on the page, and drops the
   fact if it is not.
4. **Compare and check.** Which statements say the same, and which contradict each other? In a second step, each
   quote is held against the statement once more.
5. **Look for gaps.** What is missing or stands on one website only decides the next searches.
6. **Again,** until every question has a good answer, nothing new comes, or the limit of rounds is reached.
7. **Report.** With a summary, the questions, key findings, details, verified facts with quotes, what sources
   disagree about, conclusions and all sources.

The AI plans, understands and writes. The program counts rounds, checks quotes and saves everything.

| Word | What it means |
| --- | --- |
| confirmed | at least two websites of different owners say it, in different words |
| single | only one website says it |
| disputed | another page contradicts it |

Confirmed does not mean true: two websites can repeat the same mistake or the same press release. For
anything important, open the sources.

## While it runs
Each line is a search, a page or a check. The small squares are the statements: bright ones are confirmed, dim
ones stand on one website, red ones are disputed. A round takes about a minute, depending on your model.

![A research at work, with its searches, pages and what is still missing](../assets/research.png)

**Esc pauses it.** Everything is saved after each step, so `/research resume` goes on without reading a page
twice. That also works after a lost connection, or when the computer went off.

## The summary at the end
When the report is ready, a card counts up what the research took and found: tokens in and out, tool calls
(searches and pages opened), requests to the model, time, sources, and how many statements are confirmed. It
covers all runs of this research, so after a pause a line below it says what this run alone took. Pauses do not
count as time. `/research show NAME` has the same numbers later. The squares show how a number is made up, in the
colours of the words beside them.

![The card at the end, with tokens, tool calls, sources and statements](../assets/research-summary.png)

## Commands
| In a chat | In a shell | What it does |
| --- | --- | --- |
| `/research` | `dalal research` | a menu for everything here |
| `/research TOPIC` | `dalal research start "TOPIC"` | starts one. The shell does not ask first |
| `/research list` | `dalal research list` | all researches with their status |
| `/research resume` | `dalal research resume NAME` | goes on with one that stopped |
| `/research show NAME` | `dalal research show NAME` | the report. In the chat also save, go deeper, archive, delete |
| `/research log NAME` | `dalal research log NAME` | every search, page, fact and check |
| `/research settings` | `dalal research settings` | format, rounds and length for new ones |
| in the menu | `dalal research export NAME --format txt` | saves the report again, without the model |
| in the menu | `dalal research archive NAME` | puts it in the archive. `--undo` takes it out |
| in the menu | `dalal research delete NAME` | deletes it for good |

`NAME` is a part of the topic, or the id from the list. `start` takes `--about "what you want to know"`,
`--rounds 2`, `--words 800` and `--format txt`.

The status is pending, running, completed, failed or cancelled. "Interrupted" means that Dalal was closed in the
middle: it can go on too.

## At a set time
Research is also a tool for [scheduled tasks](scheduler.md):

```
/scheduler add every monday at 9 research news about solar energy
```

![A new task for a weekly research, with its next run and what it costs](../assets/task.png)

Dalal ticks `research` for you when the request asks for one. Or choose `/scheduler add`, **Run a tool**, Dalal,
`research`, and type the topic yourself. Then it is the same research every time, and only the research uses tokens.

- Nobody is asked when it runs, because you agreed when you saved the task.
- Each run is a new research with a new report. The answer of the task has the key findings, where the report is,
  and what it took: tokens, tool calls, time.
- It uses your settings for rounds, words and format, unless your request names others: "research ... in 2 rounds,
  800 words, as txt".
- A task ends after 30 minutes. After 15 minutes no new round starts, so that the report is still written.
- If it fails, the answer says why. What was found is saved, and `/research resume` goes on with it.
- Every run uses tokens, so look at how often it runs.

## Settings
| Setting | Start value | Possible |
| --- | --- | --- |
| Format | `.md` | `.md` or `.txt` |
| Rounds at most | 3 | 1 to 10 |
| Words in the report | 1,500 | 200 to 10,000, without the list of sources |

They are for new researches, and you can change them for each one before it starts. Choose them in the tab Chat of
`/configure`, with `/research settings`, or in `config.yaml`:

```yaml
research: {format: md, rounds: 3, words: 1500}
```

A finished one can **go deeper** with more rounds. Another format or a shorter report needs no model, because the
report is put together from what is saved.

## What it costs
Tokens of your model: roughly 20,000 to 25,000 for each round, in and out together. Long pages do not cost
more, because only the passages that fit your questions are sent. The program shows the tokens while it runs, and
in the summary at the end. Fewer rounds are cheaper. The free search has a limit; your own key raises it, see
[Search and browser](browser.md).

## Where things are
- Reports: `.dalal/research` in your home folder. If you change a report, Dalal does not write over it.
- Researches with pages and logs: `research.db` on your computer, next to the saved chats.
- Your topic and the pages go to your model. The words of a search go to the search service.

## What it does not do
- It says what it is and respects what websites do not want programs to read (`robots.txt`). If a website refuses,
  Dalal uses only the extract that the search showed, and says so in the list of sources.
- It does not read PDF files, videos, or pages where you have to sign in.
- Pages cannot give it orders. The model has no tools while it researches, and passages that look like orders are
  left out, see [Security check](security.md). A page can still contain wrong facts.
- `dalal run` does not offer it to the model. Use `dalal research start` there.
