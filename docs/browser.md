# Search and browser
[Back to the README](../README.md)

Dalal can look things up on the web, read pages, and use them: click, choose and type. You need no
account and no key.

```
what changed in the newest Python version? summarise it with the source
open https://example.com/prices and list everything under 20 euros
on the open page, choose "Large" and show me the total
```

## What it can do
| Step | Does it ask? | Needs a browser |
| --- | --- | --- |
| Search the web | no | no |
| Open a page from a search, from another page, or that you typed | no | yes |
| Open any other address | yes | yes |
| Click, type or choose on a page | yes, with the exact step | yes |

"Always" allows the steps on that one website until you leave the chat. An address on your own computer
or network is always asked about, unless you typed it yourself.

**Searching** uses [DuckDuckGo](https://duckduckgo.com), which is free and needs no key. The words of the search go
there, and nothing else of the chat. Dalal says who it is, and does not get around it if the page wants proof that a
person is searching. Then, for long searches, or if DuckDuckGo does not answer, it asks the public search service of
[Exa](https://exa.ai) for the next ten minutes. That one has a small free limit, which your own key in the variable
`EXA_API_KEY` raises.

![A question, the search, and an answer with its source](../assets/search.png)

**Pages** open in a browser that you already have: Chrome, Edge, Brave or Chromium. Dalal controls it with
[Playwright](https://playwright.dev), which is free and open source. It never touches your own windows,
tabs or profile.

## Set it up
Type `/browser` in a chat, or run `dalal browser`. If something is missing, Dalal offers to fetch it:

- The program from the install command first needs the browser part, about 50 MB, once.
- If there is no browser on the computer, Dalal can fetch Chromium, about 200 MB. On Linux you can also
  install it yourself: `sudo apt install chromium`.

| Command | What it does |
| --- | --- |
| `/browser` | the menu |
| `/browser open github.com` | opens a window for you, to sign in or look |
| `/browser search WORDS` | searches at once, without the model and without tokens |
| `/browser on`, `/browser off` | allows web pages in chats and tasks, or not |
| `/browser forget` | deletes all sign-ins |

The same words work after `dalal browser` in a terminal.

## Websites with a sign-in
`/browser open` shows a window. Sign in there yourself, then choose "I am finished". What you type in that
window does not go to the model. Chats and scheduled tasks can then use the site as you.

The sign-ins are in one file on your computer that only your account can read. Dalal's file tools
refuse to open it. Whoever has that file is signed in as you, so treat it like a password. For
important accounts, such as your bank, do not sign in here.

"Show the window while Dalal works" in the menu lets you watch and take over at any time.

## In scheduled tasks
```
/scheduler add every weekday at 8 search the web for news about solar energy and mail me a summary
```

Dalal suggests the tools for searching, reading and, if one of your MCP servers has it, sending mail. See [Scheduled tasks](scheduler.md) for the rest. For a thorough search with a report, see [Research](research.md). A task:

- works out of sight, and never opens a window;
- opens only addresses from a search, from a page, or from your request;
- clicks and types only if you ticked `web_act`, and then without asking.

**To send mail** you need an MCP server that has a tool for *sending*. Reading a mailbox is not enough:
look at the tools of your server with `/mcp`. "Me" is the address you saved with
[`/profile`](profile.md).

## Good to know
- Pages can contain text that tries to give the model orders. Dalal marks it as data, asks before each
  step on a page, and opens no invented addresses by itself. No protection is perfect, so read what you allow.
- If the model writes a mail or a file before it has seen what the search found, Dalal does not run that
  step, and the model has to write it again with the real result.
- Dalal does not get around tests that check whether you are human. Some websites turn automated browsers
  away. Open them with `/browser open` and look yourself.
- Files are not downloaded.
- Where Linux does not allow the browser's sandbox, such as in containers or as the root user, the browser
  runs without it. Open only websites you trust there.

## Settings
In the tab Tools of `/configure`, or in your own `config.yaml`. A project cannot change them.
```yaml
browser:
  enabled: true
  visible: false       # true shows the window while Dalal works
  search_url: ""       # your own search page, such as https://searx.example.com/search?q={}
```

With `search_url`, searches go to that page and not to Exa or DuckDuckGo, for example to your own
[SearXNG](https://docs.searxng.org). Large public search pages do not work here: they give automated
browsers wrong results or none.
