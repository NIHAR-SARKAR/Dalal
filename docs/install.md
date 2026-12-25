# Install Dalal(agent)
[Back to the README](../README.md)

## The program
These commands download the latest release and check its checksum. There are programs for Windows,
Linux (x64 and ARM) and Macs with an Intel processor. Linux on ARM, such as a Raspberry Pi, must be a
64-bit system with glibc 2.35 or newer: Raspberry Pi OS 12, Ubuntu 22.04 or Debian 12. Windows on ARM
runs the x64 program. On other Macs, use `uv` as shown below.

Afterwards, run `dalal` in any folder.

```
curl -fsSL https://raw.githubusercontent.com/NIHAR-SARKAR/Dalal/master/scripts/install.sh | sh    # Linux, macOS
irm https://raw.githubusercontent.com/NIHAR-SARKAR/Dalal/master/scripts/install.ps1 | iex         # Windows PowerShell
```

With [uv](https://docs.astral.sh/uv/) and Git you need no release. This installs the newest code:

```
uv tool install git+https://github.com/NIHAR-SARKAR/Dalal
```

**On an Android phone,** install Kali, Ubuntu or Debian in Termux, open it, and use the first command
above. Do not use `uv` there: it stops with "failed to copy file ... No such file or directory",
because Android does not allow hard links and Termux can only imitate them. The program needs none.
If `dalal` is not found afterwards, run `export PATH="$HOME/.local/bin:$PATH"`, and add that line to
`~/.bashrc` or `~/.zshrc`. Tasks and chats stop when Android closes Termux.

### Chat apps
The program has no chat apps. To use Dalal from Telegram, Discord, WhatsApp, LINE or IRC, install it with
[uv](https://docs.astral.sh/uv/) and the packages of your app:

```
uv tool install --force "dalal-agent[telegram] @ git+https://github.com/NIHAR-SARKAR/Dalal"
```

`connect-all` instead of `telegram` takes all of them. More in the guide to [Dalal Connect](connect/overview.md).

### Update and remove
To update, run the same install command again. Your settings, keys, chats and tasks stay.

To remove Dalal, delete the program: `%LOCALAPPDATA%\Programs\dalal` on Windows, `~/.local/bin/dalal`
elsewhere. With uv, run `uv tool uninstall dalal-agent`. `dalal info` shows the folders of your settings
and chats, so run it first if you want to delete those too.

## From source
```
git clone https://github.com/NIHAR-SARKAR/Dalal
cd Dalal
```

You need [uv](https://docs.astral.sh/uv/) and Python 3.11 or later.

```
uv sync
uv run dalal configure     # choose a model, add MCP servers, change settings
uv run dalal               # chat in the current folder
uv run dalal info          # versions, paths and settings
uv run dalal doctor        # finds problems with the setup and says how to fix them
```

### Use `dalal` in every folder
Install the command once from this folder. There are two ways:

```
uv tool install --editable .      # linked: follows every change in this folder
uv tool install .                 # a copy: stays as it is until you install again
```

- **Linked** suits working on Dalal itself. If you move or delete the folder, `dalal` stops working.
- **If `dalal` shows an older version than `uv run dalal`,** it is a copy. Run
  `uv tool install --force --editable .` to replace it with a linked one.
- Run that same command again when the dependencies in `pyproject.toml` change.
