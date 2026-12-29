# Setting up Exalt Engine

The quick start is in the [README](../README.md#install). This page has the rest: every `setup`
option, setting it up by hand, the ready-made prompts, and the settings you can change.

## Setup options

| Command | What it does |
|---|---|
| `uvx exalt-engine setup --list` | Show which apps were found and whether they're set up |
| `uvx exalt-engine setup --client cursor` | Set up one app, even if it wasn't detected (`claude-code`, `cursor`, `vscode`, `devin` (Windsurf's new name; `windsurf` works too), `antigravity`; `claude-desktop` checks for its extension (and takes out a settings-file entry while the extension is on); `claude-code` is left alone when it has the Exalt Engine plugin) |
| `uvx exalt-engine setup --dry-run` | Show what would change, change nothing |
| `uvx exalt-engine setup --pin` | Stay on this version instead of updating (useful offline); the update notice then says to run setup again instead of restarting. Not for Claude Desktop's extension, which always runs the newest version |
| `uvx exalt-engine setup --remove` | Take Exalt Engine out of your apps again (Claude Desktop's extension: uninstall it in Settings > Desktop app > Extensions) |
| `uvx exalt-engine setup --print-config` | Print the settings to paste into another app by hand |
| `uvx exalt-engine check` | Check that the game engine starts on this computer |

**ChatGPT Desktop and Codex** aren't done by `setup`: it says so and links to
[their steps](https://exaltengine.com/setup.html#chatgpt-title).

**Claude Desktop** is easiest with Exalt Engine's desktop extension, so `setup` doesn't write its
settings file: it says whether the extension is installed and turned on, and gives you the download
link if it isn't (the steps are in [AI-APPS.md](AI-APPS.md#claude-desktop)). Claude Desktop also runs
servers from its settings file, `claude_desktop_config.json`, so an `"exalt-engine"` entry there (from
an earlier `setup`, or added by hand) works too. `setup` leaves it alone, unless the extension is
installed and on: then the entry would run a second copy, so `setup` takes it out and keeps everything
else in the file (`--dry-run` only says it would). On Windows Claude can have more than one folder: an entry
in another folder than the extension's stays, and `setup` says where both are.

## Setting it up by hand

Exalt Engine is a standard [MCP](https://modelcontextprotocol.io) server that runs locally over
stdio, so any MCP client that can launch local servers works. They all need the same command,
`uvx exalt-engine@latest`. Use the **absolute path** to `uvx`, because desktop apps usually don't
inherit your shell's `PATH`: `uvx exalt-engine setup --print-config` prints the settings with the
right path for your computer.

**Example: Cursor (now Grok Build).** Add the server to `~/.cursor/mcp.json` (on Windows,
`%USERPROFILE%\.cursor\mcp.json`):

```json
{
  "mcpServers": {
    "exalt-engine": {
      "command": "/Users/you/.local/bin/uvx",
      "args": ["exalt-engine@latest"]
    }
  }
}
```

Then switch it on under **Customize** in the sidebar.

- **Claude Desktop:** the desktop extension is easier, but its settings file works too, with uvx's
  full path as the `command`: see [AI-APPS.md](AI-APPS.md#claude-desktop).
- **Claude Code:** `claude mcp add --scope user exalt-engine -- uvx exalt-engine@latest`
- **Codex and the ChatGPT desktop app:** the Exalt Engine plugin (`codex plugin marketplace add
  kovza/exalt-engine --ref release`), or a server entry in `~/.codex/config.toml`: see
  [AI-APPS.md](AI-APPS.md#codex-and-the-chatgpt-desktop-app).
- **Antigravity, Gemini CLI, Cursor, VS Code, Devin Desktop (Windsurf):** step by step in
  [AI-APPS.md](AI-APPS.md).
- **Zed and others:** add a server with the same `command` and `args` in that client's MCP settings.
- **Testing without an AI:** `npx @modelcontextprotocol/inspector uvx exalt-engine@latest` opens a
  page where you can call each tool by hand.

Clients that show MCP prompts (Claude Desktop's "+" menu, for example) get ready-made starters:

| Prompt | What it asks for |
|---|---|
| **Start here (guided)** | Nothing: four short steps (what you want, class or your build, main skill, kind of build), as buttons on a card in apps that show one, as questions in the chat elsewhere |
| **New build: pick a class** | Class, then ascendancy and skill (with suggestions as you type, in apps that support them) |
| **Improve my build** | Your PoB code or a description, and whether to keep your main skill |
| **Surprise me** | Nothing: the AI chooses the class, ascendancy and skill, for an unusual but strong build |
| **Build around a unique** | A unique item (with suggestions) |
| **Break the new patch** | Optionally a patch version; reads the notes and abuses the biggest buffs |
| **Theorycraft a build** | A free-form idea |

In other clients, just ask in your own words. Web-only clients that connect to remote MCP servers
by URL aren't supported yet, because the server runs on your machine.

## Settings (environment variables)

All optional. Set them in the `env` of your app's server entry.

| Variable | Default | Purpose |
|---|---|---|
| `EXALT_VIEWER_URL` | unset: the viewer the server serves on 127.0.0.1 | `off` (or empty) leaves viewer links out; an address (e.g. a hosted copy of `viewer/`) makes the build card's **Open in viewer** button use it, with the code after `#` |
| `EXALT_VIEWER_PORT` | `47615` | First port tried for the built-in viewer (the next free one of the following 10 is used if it's taken) |
| `EXALT_DATA_DIR` | `~/Library/Application Support/exalt-engine` (macOS), `%APPDATA%\exalt-engine` (Windows), `~/.local/share/exalt-engine` (Linux) | Where saved builds (`builds` folder), tuning runs (`runs` folder), recent PoB codes (`codes` folder), class portraits (`portraits` folder) and skill icons (`icons` folder) are kept; must be an absolute path |
| `EXALT_PORTRAITS` | on | `off` (or `0`, `false`, `no`) never downloads class and ascendancy portraits (about 49 MB, once, in the background); the viewer shows initials |
| `EXALT_ICONS` | on | `off` (or `0`, `false`, `no`) never downloads skill icons; the viewer shows dots |
| `EXALT_POB_DIR` | the bundled copy, else `vendor/PathOfBuilding-PoE2` | Path of Building to run |
| `EXALT_LUAJIT` | the bundled LuaJIT, else `vendor/luajit/bin/luajit`, else `luajit` | LuaJIT executable |
| `EXALT_META_DATA` | on | `off` (or `0`, `false`, `no`) ignores the meta snapshot, see [Meta data](META.md) |
| `EXALT_META_SNAPSHOT` | the shipped snapshot | Absolute path to another meta snapshot file (for testing) |
| `EXALT_UPDATE_CHECK` | on | `off` (or `0`, `false`, `no`) never checks for a newer version (see [Updating](#updating)); `pinned` says this install is pinned to its version, as `setup --pin` does; `plugin` says the Exalt Engine plugin pinned it, as its `serve --plugin` does |

## Updating

Apps set up with `uvx exalt-engine@latest` (the default) get the newest version each time they start
the server. To tell you when that's worth doing, the server checks at most once a day, in the
background, whether a newer version is out:

- It asks PyPI, `https://pypi.org/pypi/exalt-engine/json`, for the list of versions.
- Only when one is newer than yours, it reads that version's `src/exalt_engine/data/meta.json` from
  the project's GitHub repository, once, to say whether it brings a Path of Building update.

These requests send nothing but the request itself (your IP address and the `exalt-engine/...` user
agent reach PyPI and GitHub, as when `uvx` downloads the server): no builds, ids, paths or app names.
The answers are kept in `update-check.json` in the data folder. Nothing waits for the check, and
offline it says nothing and tries again the next day. `EXALT_UPDATE_CHECK=off` turns it off. A copy
run from a source checkout never checks.

When a newer version is out, the build card shows a line above the build, and the AI mentions it once
per start, with how to restart the server in your app:

- **Claude Desktop:** turn Exalt Engine off and on in Claude's Settings > Desktop app > Extensions, or quit Claude
  fully and open it again.
- **Claude Code:** run `/mcp` and reconnect exalt-engine, or start a new session.
- **VS Code:** run **MCP: List Servers** from the Command Palette, pick exalt-engine and **Restart**.
- **Cursor:** turn exalt-engine off and on in its MCP settings.
- **Other apps:** restart the app, or the server in its settings.

An install pinned to a version (`setup --pin`) doesn't change on a restart, so the line says to run
`uvx exalt-engine setup` again without `--pin` instead. The Exalt Engine plugin is pinned too: its line
says the plugin brings the new version once the plugin's update is out, and how to update it: `/plugin`
in Claude Code, or `codex plugin marketplace upgrade` in a terminal for Codex and the ChatGPT desktop
app, then a new thread.
