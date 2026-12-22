# Exalt Engine for Claude Code, Codex and the ChatGPT desktop app

**Install uv first.** Exalt Engine runs with [uv](https://docs.astral.sh/uv/), a small, free tool
that downloads it. Without uv, your app can't start it (in Claude Code, `/mcp` shows Exalt Engine as
failed). Open a terminal and paste the line for your computer, then restart your app:

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
```

```powershell
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Then install the plugin. **In Claude Code:**

```
/plugin install exalt-engine --marketplace kovza/exalt-engine#release
```

**In Codex and the ChatGPT desktop app** (one install covers both), in a terminal:

```bash
codex plugin marketplace add kovza/exalt-engine --ref release
```

then install **exalt-engine** from `/plugins` in Codex, or from the Plugins tab in the ChatGPT desktop
app, and start a new thread. In the ChatGPT desktop app, it works in threads that run on your
computer. The plugin gives Exalt Engine 60 seconds to start, enough for the download on its first
start.

Exalt Engine gives your AI a build lab for Path of Exile 2. It tries ideas, tunes gear and passives,
and ranks the builds, keeping only the ones that hold up in Path of Building's own calculations. Ask
for a strong build, an off-meta one, or an upgrade to your own, and get a build card, a Path of
Building code and a viewer link. It runs on your computer: no API keys and no accounts. Unofficial fan
project, not affiliated with Grinding Gear Games.

Try: "Use exalt-engine to make me a strong Path of Exile 2 build, and give me the Path of Building code."

**One route at a time.** With two routes in one app, it has every tool twice. In Claude Code, this
plugin and `uvx exalt-engine setup` both add Exalt Engine: `setup` leaves Claude Code alone when it
finds this plugin; to take out an entry an earlier `setup` added, run
`uvx exalt-engine setup --remove --client claude-code`. In Codex, use this plugin or a
`codex mcp add` entry, not both (`codex mcp remove exalt-engine` takes the entry out).

**Updates.** The plugin starts one exact version of Exalt Engine. When a newer one is out, Exalt
Engine says so; the plugin brings it once the plugin's update is out (run `/plugin` in Claude Code
and update Exalt Engine, or `codex plugin marketplace upgrade` for Codex and the ChatGPT desktop app,
then start a new thread).

**What it uses:** builds stay on your computer. It downloads class portraits and skill icons from
Path of Building's GitHub, reads the official patch notes, and once a day asks PyPI for the newest
version number. More: [exaltengine.com](https://exaltengine.com) and the
[project page](https://github.com/kovza/exalt-engine).
