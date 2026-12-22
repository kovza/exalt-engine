<p align="center"><img src="https://raw.githubusercontent.com/kovza/exalt-engine/main/docs/img/banner.jpg" alt="Exalt Engine: an open-source AI theorycrafter for Path of Exile 2" width="100%"></p>
<!-- mcp-name: io.github.kovza/exalt-engine -->

# Exalt Engine

An open-source AI theorycrafter for Path of Exile 2. Exalt Engine gives your AI a build lab for
Path of Exile 2. It tries ideas, tunes gear and passives, and ranks the builds, keeping only the
ones that hold up in Path of Building's own calculations.

**Nothing here touches the game client: no mods, no injection, no memory reading.**

<sub>Unofficial fan project. Exalt Engine is not affiliated with, endorsed by, or sponsored by
Grinding Gear Games. Path of Exile is a trademark of Grinding Gear Games.</sub>

## How it works

<p align="center"><img src="https://raw.githubusercontent.com/kovza/exalt-engine/main/docs/img/how-it-works.svg" alt="You ask your AI app for a build, and it comes up with 4 or 5 ideas. Exalt Engine, on your computer, scores every idea, then tests up to 200,000 passive, gear and gem variations a run to tune the best two, with every number from Path of Building. The winner comes back to you as a build card and its Path of Building code, with the runners-up, to open in the interactive build viewer and keep in My Saved Builds." width="100%"></p>

Your AI comes up with the ideas; Exalt Engine checks each one with
[Path of Building](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2), the community's
build calculator, tunes the most promising, and keeps the strongest. **It runs on your computer with
the AI app you already have: no API keys, no accounts, and it never sees your AI account.**

## What you get

- **A build card in the chat** (in AI apps that show them): class, skills, Boss DPS, life, energy
  shield and resistances, with buttons to open the build, copy its Path of Building code, make it
  survivable, or save it. Each runner-up opens the same way, to compare with the answer or tune
  further.
- **A Path of Building code** to import into Path of Building and check for yourself.
- **The viewer**: the build's gems, gear, passive tree and stats in your browser, a side-by-side
  compare with another build, and a share image.
- **Honest numbers**: when Path of Building doesn't count something a build relies on, the result
  says so instead of hiding it.

## Install

Works on Windows, macOS 11 or newer and Linux. You don't need Path of Building or the game. Find your
AI app below and follow its main way. The "Or" line is another way, if the main one doesn't suit
you. Use one way, not both: with both, your app may list every tool twice. Then quit your AI app
fully, open it again, and try one of the [prompts below](#example-prompts).

### Claude Desktop

- **Main way:** download [exalt-engine.mcpb](https://github.com/kovza/exalt-engine/releases/latest/download/exalt-engine.mcpb).
  In Claude Desktop, go to **Settings** > **Desktop app** > **Extensions** and drop the file onto
  "Drag .MCPB or .DXT files here to install", or click **Advanced settings** > **Install Extension…**
  and pick the file. Then click **Install**. (Double-clicking the file may not open Claude Desktop on
  Windows.) You don't need uv. To update, turn Exalt Engine off and on in Settings > Extensions.
- **Or:** add it to Claude Desktop's settings file (needs [uv](#installing-uv);
  [how](https://github.com/kovza/exalt-engine/blob/main/docs/AI-APPS.md#claude-desktop)).

### The ChatGPT desktop app and Codex

[Install uv](#installing-uv) first, then pick one of these ways. ChatGPT and Codex share their
settings, so one install covers both. Exalt Engine works in threads that run on your computer.
Tested in the ChatGPT app on Mac and Windows.

- **Main way:** the plugin, in the ChatGPT desktop app. Go to **Settings** > **Plugins** > **Add** >
  **Add a marketplace**. Enter `kovza/exalt-engine` as the source and `release` as the Git ref, leave
  Sparse paths empty, and click **Add marketplace**. Then install **exalt-engine** from the
  **Personal** list (the **+** button) and start a new thread. The plugin gives Exalt Engine 60
  seconds to start, enough for the download on its first start.
- **Or:** add it as a server, in the ChatGPT desktop app. First run `uvx exalt-engine@latest --version`
  in a terminal: it downloads Exalt Engine, so its first start is quick (this form has no time limit
  setting). Then go to **Settings** > **Plugins** > **Add** > **Add MCP server**. Name it
  `exalt-engine`, choose **STDIO**, set Command to launch to `uvx` and Arguments to
  `exalt-engine@latest`, leave the rest empty, click **Save** and start a new thread.
- **Or:** the plugin, with the `codex` command. In a terminal:

  ```bash
  codex plugin marketplace add kovza/exalt-engine --ref release
  ```

  Then install **exalt-engine** from `/plugins` in Codex and start a new thread.

Using Codex's VS Code extension (it takes no plugins), or want to edit Codex's settings file
yourself? See the [other ways](https://exaltengine.com/setup.html#chatgpt-title).

### Claude Code

- **Main way:** [install uv](#installing-uv), then type this in Claude Code:

  ```
  /plugin install exalt-engine --marketplace kovza/exalt-engine#release
  ```

- **Or:** the [setup command](#setup-command).

### Cursor (now Grok Build), VS Code, Devin Desktop (formerly Windsurf) and Antigravity

- **Main way:** the [setup command](#setup-command).
- **Or:** add it by hand ([how](https://github.com/kovza/exalt-engine/blob/main/docs/AI-APPS.md)).

### Any other app that takes MCP servers

Zed, [Gemini CLI](https://github.com/kovza/exalt-engine/blob/main/docs/AI-APPS.md#gemini-cli) and others: [install uv](#installing-uv), then run this.
It prints the settings to paste into your app ([details](https://github.com/kovza/exalt-engine/blob/main/docs/AI-APPS.md)):

```bash
uvx exalt-engine setup --print-config
```

### Not supported: ChatGPT on the web or on phones

It can only use servers on the internet, and Exalt Engine runs on your computer. Use the ChatGPT
desktop app instead.

### Installing uv

[uv](https://docs.astral.sh/uv/) is a small, free tool that downloads and runs Exalt Engine. You only
install it once. Open a terminal and paste the line for your computer:

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
```

```powershell
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Then close the terminal and open a new one.

### Setup command

For Cursor, VS Code, Devin Desktop and Antigravity, or as Claude Code's other way. Skip it if your
app is already set up its own way above. It sets up every app it finds: if you use the Claude Code
plugin, install the plugin first, and setup then leaves Claude Code alone.

1. [Install uv](#installing-uv), if you haven't.
2. In a new terminal, run:

   ```bash
   uvx exalt-engine setup
   ```

   It finds the AI apps on your computer, adds Exalt Engine to each (keeping a backup of every
   settings file it changes), and checks that it starts.
3. Quit your AI app fully, open it again, and try one of the prompts below.

### Updates

Updates are automatic: each restart gets the newest version, with the newest Path of Building
data. The plugins are the exception: they update when the plugin does (`/plugin` in Claude Code,
`codex plugin marketplace upgrade` for Codex and the ChatGPT desktop app). Each
app in detail: [docs/AI-APPS.md](https://github.com/kovza/exalt-engine/blob/main/docs/AI-APPS.md). Setup options: [docs/SETUP.md](https://github.com/kovza/exalt-engine/blob/main/docs/SETUP.md).

## Example prompts

```text
Use exalt-engine to make me a strong Path of Exile 2 build, and give me the Path of Building code.
```

```text
Use exalt-engine to make an off-meta Witch build that few people play.
```

```text
Use exalt-engine to build around Spark on a Stormweaver. Try a few ideas and tune the best one.
```

```text
Use exalt-engine to improve my build. Keep my main skill. Here's my PoB code: ...
```

```text
Use exalt-engine to build around Atziri's Disdain.
```

```text
Use exalt-engine to surprise me with an unusual but strong build.
```

Not sure what to ask? Send this, and the AI opens the Start wizard: four short steps (buttons on a
card in apps that show one, questions in the chat elsewhere):

```text
Use exalt-engine to help me start a build.
```

<p align="center"><img src="https://raw.githubusercontent.com/kovza/exalt-engine/main/docs/img/start-wizard-step-1.png" alt="A Claude chat: the message Use exalt-engine to help me start a build, and below it the Start wizard's card at step 1 of 4: Make a new build, Improve my build or Surprise me, then Next."></p>

<p align="center"><img src="https://raw.githubusercontent.com/kovza/exalt-engine/main/docs/img/start-wizard-step-2.png" alt="The same card at step 2 of 4: Duelist picked as the class and Master at Arms as the ascendancy, with Back and Next buttons." width="734"></p>

Or use the viewer's **New Build** page (Start a build): pick a class, an ascendancy, a skill and the
kind of build, and copy the request it writes. AI apps that show MCP prompts (the "+" menu
in Claude Desktop, for example) also get ready-made starters.

<p align="center"><img src="https://raw.githubusercontent.com/kovza/exalt-engine/main/docs/img/new-build-page.png" alt="The viewer's New Build page: Duelist and Master at Arms picked, and beside them the prompt it writes, with a Copy prompt button." width="100%"></p>

## Kinds of build

- **Open** (the default): the strongest build, popular or not.
- **Off-meta**: something few players run. Popular skill and ascendancy pairs are refused, and the
  AI gets lists of under-used skills and cheap, rarely used uniques.
- **Refine-meta**: start from the most popular build that fits your request and report how much
  better the tuned version is, measured like-for-like.
- **Improve**: your own build, from its PoB code or a description. It's tuned like-for-like and
  shown beside the improved version; if nothing beats it, yours stays the answer. You choose
  whether the main skill may change. If your build uses skills from both weapon sets, Path of
  Building's Full DPS of both sets is shown beside Boss DPS as an estimate.
- **Surprise me**: the AI chooses the class, ascendancy and skill, for an unusual but strong build.

Off-meta and refine-meta need weekly statistics from [poe.ninja](https://poe.ninja). Until those are
available, those runs are open builds, and the AI tells you so before it starts and with the
result. Details: [docs/META.md](https://github.com/kovza/exalt-engine/blob/main/docs/META.md).

## FAQ

**Does it cost anything?** No. Exalt Engine is free and open source. It uses the AI app you already
have and never pays for, or sees, your AI usage.

**Is it safe for my account?** It never touches the game: no mods, no injection, no reading the
game's memory. It only works with build data and Path of Building.

**How accurate are the numbers?** Every number is Path of Building's, from its own calculations,
against a Pinnacle boss with Path of Building's default settings. Path of Building doesn't model
every mechanic, so the results flag what it doesn't count (a skill that spends charges, a support
with a condition, damage that's likely higher than shown). Check a build in Path of Building before
you spend currency on it. The full list: [docs/LIMITATIONS.md](https://github.com/kovza/exalt-engine/blob/main/docs/LIMITATIONS.md).

**What does a run look like?** Your AI proposes 4 or 5 ideas, Exalt Engine scores them, keeps the
best two, and tunes them over a few rounds. A run takes about 2 to 3 minutes plus your AI's thinking
time. How a run works, and the rules every build follows: [docs/HOW-IT-WORKS.md](https://github.com/kovza/exalt-engine/blob/main/docs/HOW-IT-WORKS.md).

**Does anything leave my computer?** No: your builds and runs stay in Exalt Engine's data folder.
Exalt Engine downloads Path of Building's class portraits and skill icons onto your computer once
(you can switch that off), reads the official patch notes when your AI asks for them, and uv checks
for a new version when your AI app starts it.

**Where are the class pictures and skill icons from?** They're Path of Exile art, © Grinding Gear
Games, and are never part of Exalt Engine itself: they're downloaded from Path of Building's GitHub
onto your computer and checked first. The public site shows initials and plain dots instead.

**My AI app wasn't found, or something isn't working.** The first command shows which apps were
found, and the second prints the settings to add to your app by hand:

```bash
uvx exalt-engine setup --list
uvx exalt-engine setup --print-config
```

This checks that Exalt Engine starts on your computer:

```bash
uvx exalt-engine check
```

**How do I remove it?**

```bash
uvx exalt-engine setup --remove
```

**Can I use it without an AI?** The viewer works on its own: paste any Path of Building code to see
the build. Developers can also score builds from the command line ([docs/DEVELOPMENT.md](https://github.com/kovza/exalt-engine/blob/main/docs/DEVELOPMENT.md)).

## More

- [docs/AI-APPS.md](https://github.com/kovza/exalt-engine/blob/main/docs/AI-APPS.md): setting it up in each AI app, and what app store listings need
- [docs/SETUP.md](https://github.com/kovza/exalt-engine/blob/main/docs/SETUP.md): setup options, setting it up by hand, MCP prompts, settings
- [docs/HOW-IT-WORKS.md](https://github.com/kovza/exalt-engine/blob/main/docs/HOW-IT-WORKS.md): tuning runs, the build card, the rules builds follow
- [docs/TOOLS.md](https://github.com/kovza/exalt-engine/blob/main/docs/TOOLS.md): the MCP tools and the build format
- [docs/VIEWER.md](https://github.com/kovza/exalt-engine/blob/main/docs/VIEWER.md): the viewer, portraits and skill icons
- [docs/META.md](https://github.com/kovza/exalt-engine/blob/main/docs/META.md): meta data from poe.ninja and the test set
- [docs/LIMITATIONS.md](https://github.com/kovza/exalt-engine/blob/main/docs/LIMITATIONS.md): what Path of Building and Exalt Engine don't cover yet
- [docs/DEVELOPMENT.md](https://github.com/kovza/exalt-engine/blob/main/docs/DEVELOPMENT.md): working on Exalt Engine itself

Found a build that looks wrong? See [CONTRIBUTING.md](https://github.com/kovza/exalt-engine/blob/main/CONTRIBUTING.md) for what to send.
Security issues: [SECURITY.md](https://github.com/kovza/exalt-engine/blob/main/SECURITY.md).

## License and credits

Exalt Engine's code is MIT, see [LICENSE](https://github.com/kovza/exalt-engine/blob/main/LICENSE). Path of Building Community and LuaJIT are
MIT-licensed. This repository doesn't contain them; release wheels include unmodified copies with
their licenses, including one small LGPL-2.0 file from Path of Building (`base64.lua`). Game data
and art are © Grinding Gear Games. Meta statistics are credited to poe.ninja; Exalt Engine is not
affiliated with poe.ninja. Details in [NOTICE.md](https://github.com/kovza/exalt-engine/blob/main/NOTICE.md).
