# Setting up each AI app

`uvx exalt-engine setup` sets up the apps it knows about for you (see the [README](../README.md#install)).
This page is for doing it by hand, app by app, and for apps that `setup` doesn't know yet.

> Every step below starts Exalt Engine with `uvx exalt-engine@latest`, which downloads it from PyPI.
> Each section says which of its steps were tried, where its steps come from and when that page was
> checked. AI apps change their settings often: if a step doesn't match what you see, the app's own
> page is the one to trust.

Every app needs the same two things:

- **command:** `uvx`
- **arguments:** `exalt-engine@latest` (`@latest` means each restart of your app picks up the newest
  version)

**Desktop apps and editors** often don't see the programs your terminal sees. If one says it can't
find `uvx`, put the full path to `uvx` in its place: `uvx exalt-engine setup --print-config` prints it
for your computer (for example `/Users/you/.local/bin/uvx` on a Mac).

After adding Exalt Engine, quit the app fully (not just close the window) and open it again, or
refresh its MCP list, then ask:
*"Use exalt-engine to make me a strong Path of Exile 2 build."*

## Which route for which app

| App | `setup` | Our plugin |
|---|---|---|
| Claude Code | yes | `/plugin install exalt-engine --marketplace kovza/exalt-engine#release` |
| Claude Desktop | checks for the [extension](#claude-desktop) | a last resort: Claude Desktop's own Add marketplace (`kovza/exalt-engine`, main branch only); it runs in Chat, the Code tab and Cowork on your computer |
| Codex CLI and the ChatGPT desktop app | no: [the plugin, or by hand](#codex-and-the-chatgpt-desktop-app) | the main way, tested: in the ChatGPT desktop app, Settings > Plugins > Add > Add a marketplace (`kovza/exalt-engine`, Git ref `release`); in a terminal, `codex plugin marketplace add kovza/exalt-engine --ref release` |
| Codex IDE extension | no: the same file as the CLI | no plugins in the IDE extension |
| ChatGPT on the web or phone | [not possible](#chatgpt-on-the-web-not-possible) | not possible |
| Antigravity | yes | not yet: it needs its own manifest |
| Gemini CLI | no: [add it by hand](#gemini-cli) | not yet |
| Grok Build (formerly Cursor), desktop app | yes | not yet: it needs its own manifest |
| Grok Build, terminal app | yes (it reads the same file) | `grok plugin marketplace add kovza/exalt-engine` |
| VS Code (GitHub Copilot) | yes | agent plugins (an experimental setting) |
| Devin Desktop (formerly Windsurf) | yes | `devin plugins install kovza/exalt-engine#plugins/exalt-engine` |

The plugin is the Claude Code plugin in this repository (`.claude-plugin/marketplace.json` and
`plugins/exalt-engine`); these apps read that format as it is, by their docs as checked on
21 December 2026. Codex and the ChatGPT desktop app read the plugin's `.codex-plugin/plugin.json`
first, which repeats it and adds the logo and listing they show. It starts one exact version
(`exalt-engine==X.Y.Z`), so it updates when the plugin updates, not on each restart. Use one route per
app, the plugin or `setup`: with both, the app may list every tool twice. uv is needed either way. Of
the plugin routes, Claude Code's and the ChatGPT desktop app's have been tried on a Mac and on
Windows, and the `codex` command's on a Mac; Grok Build's, VS Code's and Devin's are not tested yet.

The plugin should come from the `release` branch, which moves only once PyPI has its version. Claude
Code, Codex, the ChatGPT desktop app and VS Code can pick that branch. Grok Build's and Devin's docs
don't say how, and Claude Desktop's own **Add marketplace** turns down `kovza/exalt-engine#release`, so
they take the main branch, whose plugin can name a version that isn't on PyPI yet for a while after a
change: one more thing to check before telling players to use them.

## Claude Code

**Main way: the Exalt Engine plugin** (tried on a Mac and on Windows). [Install uv](../README.md#installing-uv),
then inside Claude Code:

```
/plugin install exalt-engine --marketplace kovza/exalt-engine#release
```

(`#release` picks the `release` branch.) It starts one exact version, so it updates when the plugin
updates (run `/plugin` to update it), not on each restart. How the plugin is released:
[RELEASING.md](RELEASING.md#the-claude-code-plugin).

**Or add it as a server:** `setup` does this for you. By hand, in a terminal:

```bash
claude mcp add --scope user exalt-engine -- uvx exalt-engine@latest
```

`--scope user` makes it available in all your projects (the default, `local`, is only the folder
you're in). The `--` separates Claude Code's own options from the command that starts Exalt Engine.
`claude mcp list` shows it, `/mcp` inside Claude Code shows its status, and
`claude mcp remove exalt-engine` takes it out.

Use one route, the plugin or the server entry: with both, Claude Code has every tool twice. `setup`
leaves Claude Code alone when it finds the plugin, and warns when its own entry is there too;
`uvx exalt-engine setup --remove --client claude-code` takes that one out.

*Sources: [code.claude.com/docs/en/mcp](https://code.claude.com/docs/en/mcp), checked 20 December 2026;
[installing plugins](https://code.claude.com/docs/en/plugins/install) and the
[plugin CLI reference](https://code.claude.com/docs/en/plugins/cli-reference), checked 21 December 2026.*

## Codex and the ChatGPT desktop app

The Codex app is now part of the ChatGPT desktop app (`codex app` opens it). The ChatGPT desktop app,
the Codex CLI and the Codex IDE extension share one settings file, so one install covers them: the
plugin covers the desktop app and the CLI, a server entry all three. `setup` doesn't do
Codex yet: it says so and links to the steps.
Every way below runs `uvx`, so [install uv](../README.md#installing-uv) first. In the ChatGPT desktop
app, Exalt Engine works only in threads that run on your computer.

**Main way: the Exalt Engine plugin, from the ChatGPT desktop app** (tested on a Mac and on Windows,
22 December 2026). Go to **Settings** > **Plugins** > **Add** > **Add a marketplace**. Enter
`kovza/exalt-engine` as the source and `release` as the Git ref, leave Sparse paths empty, and click
**Add marketplace**. Then install **exalt-engine** from the **Personal** list (the **+** button) and
start a new thread. Codex reads Claude Code's plugin format, and the plugin's own
`.codex-plugin/plugin.json` adds the logo it shows. A ChatGPT workspace admin can also import the
marketplace from GitHub for the whole workspace.

The plugin gives Exalt Engine 60 seconds to start (`startup_timeout_sec = 60` in its own `.mcp.json`,
which Codex reads). Codex's docs give a server 10 seconds by default (the Codex in the ChatGPT desktop
app, version 0.179, gave 30 in our test), and the first start downloads Exalt Engine: 4–6 seconds on a
fast connection, longer on a slow one. Each Exalt Engine tool call takes about 25–35 seconds on a
recent computer, 1 to 2 minutes with a full imported build, and adding your own build up to 3 minutes. Codex stops a call after 300 seconds
([its code](https://github.com/openai/codex/blob/main/codex-rs/codex-mcp/src/rmcp_client.rs), since June 2026; its docs
still say 60): the one in the ChatGPT desktop app, version 0.180, ran a 96-second call to the end in our
test on 30 December 2026. An older one needs `tool_timeout_sec = 300` in the server's settings. `codex plugin marketplace upgrade`
updates the plugin.

**Or add it as a server, from the ChatGPT desktop app** (tested on a Mac and on Windows, 22 December
2026). First run `uvx exalt-engine@latest --version` in a terminal: it downloads Exalt Engine, so the
first start is quick (this form has no start time setting). Then go to **Settings** > **Plugins** >
**Add** > **Add MCP server**. Name it `exalt-engine`, choose **STDIO**, set Command to launch to `uvx`
and Arguments to `exalt-engine@latest`, leave the rest empty, click **Save** and start a new thread.
This route starts `@latest`, so it updates on each restart.

**Or the plugin, with the `codex` command** (tested on a Mac, 21 December 2026). In a terminal:

```bash
codex plugin marketplace add kovza/exalt-engine --ref release
```

then `/plugins` in the Codex CLI, install **exalt-engine** and start a new thread.

**Or add it as a server by hand**, for the IDE extension (which takes no plugins). Add this to
`~/.codex/config.toml` (on Windows, `%USERPROFILE%\.codex\config.toml`; create the file if it isn't
there):

```toml
[mcp_servers.exalt-engine]
command = "uvx"
args = ["exalt-engine@latest"]
startup_timeout_sec = 60
```

Or from a terminal: `codex mcp add exalt-engine -- uvx exalt-engine@latest` (then add the
`startup_timeout_sec` line by hand). `codex mcp list` shows it, and `codex mcp remove exalt-engine`
takes it out. A server entry starts `@latest`, so it updates on each restart.

Use one way, the plugin or a server entry: with both, Codex may list every tool twice.

*Sources: [MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli), [the config reference](https://learn.chatgpt.com/docs/config-file/config-reference),
[plugins](https://learn.chatgpt.com/docs/plugins), [building plugins](https://developers.openai.com/plugins/build/plugins)
and [importing marketplaces from GitHub](https://help.openai.com/en/articles/20001504-importing-and-syncing-plugin-marketplaces-from-github)
(Codex's docs moved to learn.chatgpt.com from developers.openai.com), checked 21 December 2026.*

## ChatGPT on the web: not possible

ChatGPT on the web and on phones uses only servers on the internet ("ChatGPT web doesn't read local
Codex configuration files"). It can't start a program on your computer, and Exalt Engine is one. Use
the ChatGPT desktop app instead (above).

*Source: [MCP, ChatGPT web](https://learn.chatgpt.com/docs/extend/mcp?surface=web), checked
21 December 2026.*

## Antigravity (app, IDE and the `agy` CLI)

`setup` writes this for you. Antigravity's app, IDE and CLI share one file,
`~/.gemini/config/mcp_config.json` (or `.agents/mcp_config.json` inside one project). By hand, add:

```json
{
  "mcpServers": {
    "exalt-engine": {
      "command": "uvx",
      "args": ["exalt-engine@latest"]
    }
  }
}
```

If the file already has an `mcpServers` section, add the `"exalt-engine": {...}` entry inside it.
To open the file: in the app, **Plugins** > **Installed** > **MCP Servers** > **Copy Config File
Path**; in the IDE, **…** > **MCP Servers** > **Manage MCP Servers** > **View raw config**. Or from a
terminal: `agy mcp add exalt-engine -- uvx exalt-engine@latest`. In the CLI, `/mcp` shows it and reloads the file;
in the app, its menu has **Restart**.

*Source: [antigravity.google/docs/mcp](https://antigravity.google/docs/mcp), checked 20 December 2026.*

## Gemini CLI

Since 18 June 2026, Gemini CLI no longer serves free accounts or Google AI Pro and Ultra: they moved to
the Antigravity CLI, so use [the Antigravity steps](#antigravity-app-ide-and-the-agy-cli) instead.
Gemini CLI still works with a paid Gemini API key (you pay for what you use) and with Gemini Code
Assist Standard and Enterprise. Antigravity
keeps its servers in its own file, not in Gemini CLI's `settings.json`.

If you still use Gemini CLI (`setup` doesn't do it yet), in a terminal:

```bash
gemini mcp add --scope user exalt-engine uvx exalt-engine@latest
```

Without `--scope user`, it's added only to the folder you're in. That writes this into
`~/.gemini/settings.json`, which you can also add by hand:

```json
{
  "mcpServers": {
    "exalt-engine": {
      "command": "uvx",
      "args": ["exalt-engine@latest"]
    }
  }
}
```

`gemini mcp list` and `/mcp` show it. Gemini CLI connects to local servers only in folders you've
trusted (`gemini trust`).

*Sources: [geminicli.com/docs/tools/mcp-server](https://geminicli.com/docs/tools/mcp-server/) (updated
17 December 2026) and the [gemini-cli README](https://github.com/google-gemini/gemini-cli), checked
20 December 2026; who can still use it: [Google's announcement](https://developers.googleblog.com/an-important-update-transitioning-gemini-cli-to-antigravity-cli/)
(19 May 2026), checked 21 December 2026.*

## Cursor (now Grok Build)

Cursor is now called Grok Build, and keeps the same settings file. `setup` writes it for you. By hand,
add this to `~/.cursor/mcp.json` (or `.cursor/mcp.json` inside one project):

```json
{
  "mcpServers": {
    "exalt-engine": {
      "type": "stdio",
      "command": "uvx",
      "args": ["exalt-engine@latest"]
    }
  }
}
```

Then switch it on under **Customize** in the sidebar.

Grok Build's terminal app reads the same file. **Or the Exalt Engine plugin** in the terminal app (not
tested yet): it reads Claude Code's plugins as they are.

```bash
grok plugin marketplace add kovza/exalt-engine
```

then install **exalt-engine** from it. The desktop app's plugins need their own manifest
(`.cursor-plugin/plugin.json`), which Exalt Engine doesn't have yet: use the settings file there.

*Sources: [docs.grok.com/build/agents-window/mcp](https://docs.grok.com/build/agents-window/mcp)
(cursor.com/docs now leads there), checked 20 December 2026;
[the terminal app's plugins](https://docs.grok.com/build/features/skills-plugins-marketplaces) and
[the desktop app's plugins](https://docs.grok.com/build/agents-window/plugins), checked 21 December 2026.*

## VS Code (GitHub Copilot)

`setup` writes this for you. By hand, the easiest way: run **MCP: Add Server** from the Command Palette, choose **Command (stdio)**, enter
`uvx exalt-engine@latest`, name it `exalt-engine`, and pick **Global** > **Copilot Global**. Or add
this to `~/.copilot/mcp-config.json` (or `.mcp.json` at the root of one project):

```json
{
  "mcpServers": {
    "exalt-engine": {
      "type": "stdio",
      "command": "uvx",
      "args": ["exalt-engine@latest"]
    }
  }
}
```

VS Code asks you to trust a server before it starts it: check that it says `uvx exalt-engine@latest`.

`~/.copilot/mcp-config.json` is Copilot's own file: the Copilot CLI reads it too, and setting
`COPILOT_HOME` moves it (`setup` follows it). VS Code's older settings file, the profile `mcp.json`
with a `servers` section, isn't read by Copilot directly (VS Code passes its servers on), and the
Local harness that reads it is to be removed in February 2027. `setup` doesn't add Exalt Engine to
that file any more; where an earlier `setup` put it there, it keeps that entry up to date (and
`--remove` takes it out). If that file has comments, `setup` leaves it alone and says so: change it by
hand. The Copilot CLI uses the same file, but `setup` only writes it when it finds VS Code (or you
ask with `--client vscode`).

**Or the Exalt Engine plugin** (not tested yet). VS Code's agent plugins
read Claude Code's plugin format. They're experimental: turn on `chat.plugins.enabled`, add
`kovza/exalt-engine#release` to the `chat.plugins.marketplaces` setting, and install **exalt-engine**
from **Agent Customizations** > **Browse**.

On a Copilot Business or Enterprise plan, your organization has to allow MCP servers first: that
policy is off by default.

*Source: [code.visualstudio.com/docs/copilot/customization/mcp-servers](https://code.visualstudio.com/docs/copilot/customization/mcp-servers)
and [the MCP configuration reference](https://code.visualstudio.com/docs/copilot/reference/mcp-configuration),
both updated 15 December 2026, checked 20 December 2026;
[agent plugins](https://code.visualstudio.com/docs/agent-customization/agent-plugins) and
[their reference](https://code.visualstudio.com/docs/agents/reference/agent-plugin-reference), updated
15 December 2026, and [Copilot's MCP policy](https://docs.github.com/en/copilot/how-tos/copilot-in-your-ide/customize-copilot/extend-copilot-with-tools-and-context/extend-copilot-chat-with-mcp),
checked 21 December 2026.*

## Windsurf (now Devin Desktop)

Windsurf is now called Devin Desktop, and its MCP settings have moved. `setup` writes the new file
for you (`--client devin`; `--client windsurf` works too). By hand, add this to
`~/.config/devin/mcp_config.json` (Windows: `%APPDATA%\devin\mcp_config.json`):

```json
{
  "mcpServers": {
    "exalt-engine": {
      "command": "uvx",
      "args": ["exalt-engine@latest"]
    }
  }
}
```

Then open **Customize** from the Agents window, click **MCPs**, and refresh the **This computer** list.

Devin's CLI docs say it reads Windsurf's old file (`~/.codeium/windsurf/mcp_config.json`) too, by
default; Devin Desktop's own pages don't say. `setup` doesn't add Exalt Engine to it any more; where an
earlier `setup` put it there, it keeps that entry up to date (and `--remove` takes it out; if the
file has comments, `setup` leaves it alone and says so). An older Windsurf that hasn't become Devin
Desktop yet only reads the old file: `setup` says so when it finds only Windsurf's folder, and you add
the entry above to that file by hand.

**Or the Exalt Engine plugin** (not tested yet). Devin installs Claude
Code plugins as they are, straight from GitHub:

```bash
devin plugins install kovza/exalt-engine#plugins/exalt-engine
```

Plugins work with Devin Local, Devin Desktop's agent. Windsurf's old agent, Cascade, was kept only
until 1 July 2026, and never took plugins.

*Sources: [docs.devin.ai/desktop/cascade/mcp](https://docs.devin.ai/desktop/cascade/mcp) and
[docs.devin.ai/cli/extensibility/mcp/configuration](https://docs.devin.ai/cli/extensibility/mcp/configuration)
(docs.windsurf.com now leads there), checked 20 December 2026;
[reading other apps' settings](https://docs.devin.ai/cli/reference/configuration/read-config-from),
[plugins](https://docs.devin.ai/cli/extensibility/plugins/overview),
[the plugin ecosystem](https://docs.devin.ai/product-guides/plugin-ecosystem) and
[Windsurf is now Devin Desktop](https://devin.ai/blog/windsurf-is-now-devin-desktop), checked
21 December 2026.*

## Claude Desktop

The easy route in Claude Desktop is Exalt Engine's desktop extension (a `.mcpb` file): you don't
need to install uv, and turning it off and on updates it. It's on each release's page:

1. Download [exalt-engine.mcpb](https://github.com/kovza/exalt-engine/releases/latest/download/exalt-engine.mcpb).
2. Double-click it and click **Install**. If nothing happens (double-clicking the file may not open
   Claude Desktop on Windows), go to **Settings > Desktop app > Extensions** in Claude Desktop and drag
   the file in, or click **Advanced settings > Install Extension…** and choose the file. Then click
   **Install**. The file isn't signed, so Claude Desktop may ask you to confirm first.
3. Ask for a build. The first start downloads Exalt Engine and its Python, which takes a minute.

You don't need to install uv for this: Claude Desktop uses the uv on your computer if there is one,
and otherwise uses its own (tried on Windows with uv hidden: the build came through). The
extension starts `uv tool run exalt-engine@latest`, the same as the other apps, so you never
reinstall it for a new version.

The [Exalt Engine plugin](#claude-code) also works in Claude Desktop: in Chat, in the **Code** tab,
and in Cowork sessions that run on your computer. (Anthropic's platform table says Chat ignores local
servers that come in plugins, but Chat ran it in our test on 22 December 2026.) Claude Desktop's own
**Explore** > **Plugins** > **Add** > **Add marketplace** adds it: it takes `kovza/exalt-engine` but not
`#release`, so it follows the main branch, and right after an update it can fail to start for up to a
day. The extension stays the main way; the setup page gives the marketplace only as a last resort,
for when the extension file won't install.

`uvx exalt-engine setup` doesn't install the extension: it says whether it's installed and gives you
the link if not.

- **To update:** turn Exalt Engine off and on in Settings > Desktop app > Extensions, or quit Claude
  Desktop fully.
  Updates arrive when Exalt Engine starts afresh. On a Mac, Claude Desktop sometimes keeps running in
  the background after you quit it (for example while apps you installed from Claude are open), and
  then it doesn't start afresh: turning it off and on always works.
- **If it doesn't start:** Settings > Desktop app > Extensions shows its status, and its log is
  `mcp-server-Exalt Engine.log`, in `~/Library/Logs/Claude` on a Mac (on Windows, in Claude Desktop's
  logs folder). Each start needs a connection to PyPI, the Python package index, to check for a newer
  version.
- **To remove it:** Settings > Desktop app > Extensions, Exalt Engine, Uninstall.

**By hand, if you can't use the extension:** Claude Desktop also runs the servers in its settings
file, `claude_desktop_config.json`, in Chat too. This route needs [uv](https://docs.astral.sh/uv/).
The file is `~/Library/Application Support/Claude/claude_desktop_config.json` on a Mac, and
`%APPDATA%\Claude\claude_desktop_config.json` on Windows (some installs use a folder named after Claude's
package instead, `claude_...` in `%LOCALAPPDATA%\Claude-Data` or `%LOCALAPPDATA%\Packages`; `setup` looks in
all of them). Add the `"exalt-engine"` entry inside its
`"mcpServers"`, keeping everything else in the file:

```json
{
  "mcpServers": {
    "exalt-engine": {
      "command": "/full/path/to/uvx",
      "args": ["exalt-engine@latest"]
    }
  }
}
```

- **Use uvx's full path:** `which uvx` in a terminal shows it on a Mac (often `/opt/homebrew/bin/uvx`
  or `~/.local/bin/uvx`, written out in full), `where uvx` on Windows. With the full path, it doesn't
  matter where Claude Desktop looks for programs. On Windows, write the path with forward slashes
  (`C:/Users/you/.local/bin/uvx.exe`) or double each backslash: a single `\` breaks the file.
- **It updates only when Claude Desktop starts afresh:** quit it fully and open it again. On a Mac it
  sometimes keeps running in the background after you quit it, for example while apps you installed
  from Claude are open: quit those first.
- **Use one route, not both:** with the extension on as well, every tool shows up twice. When the
  extension is installed and on, `uvx exalt-engine setup` takes the `"exalt-engine"` entry out of the
  settings file beside it, keeping the rest of the file. Without the extension, it leaves the entry alone.
- **If it doesn't start:** its log is `mcp-server-exalt-engine.log`, in `~/Library/Logs/Claude` on a
  Mac (on Windows, in Claude Desktop's logs folder).

*Sources: [github.com/modelcontextprotocol/mcpb](https://github.com/modelcontextprotocol/mcpb), and
tried with a test extension in Claude Desktop 19.39161 on macOS, 21 December 2026, and the released
extension installed from **Settings > Desktop app > Extensions** on Windows, 22 December 2026, and again
with uv hidden, 28 December 2026 (0.1.3); the settings file tried in the same Claude Desktop on macOS,
21 December 2026, with a local copy of Exalt Engine: an ordinary chat listed its tools and ran one
(not yet tried on Windows);
where plugins run:
[platform support](https://claude.com/docs/plugins/platform-support), checked 21 December 2026, and the
plugin added through Claude Desktop's own Add marketplace ran in Chat in our test, 22 December 2026.*

## For later: listings in app stores

Only the Claude Code plugin (which Codex and the ChatGPT desktop app read too) and the Claude Desktop
extension are built; the rest is what each listing needs, from each app's docs as checked on 20 and
21 December 2026. All of them need Exalt Engine on PyPI and most need a public GitHub repository:
both are in place since 0.1.0.

### Claude Code plugin (and Anthropic's directory)

- **In the repository now:** `plugins/exalt-engine` (its `.claude-plugin/plugin.json`, a
  `.codex-plugin/plugin.json` for Codex and ChatGPT, a `.mcp.json` that starts
  `uvx exalt-engine==X.Y.Z serve --plugin`, a README and the logo) and our own marketplace,
  `.claude-plugin/marketplace.json`. The directory doesn't take `@latest`, hence the exact version;
  see [RELEASING.md](RELEASING.md#the-claude-code-plugin).
- **How players add it:** `/plugin install exalt-engine --marketplace kovza/exalt-engine#release`
  (the `release` branch moves only once PyPI has the version). Codex, the ChatGPT desktop app, VS Code,
  Devin and Grok Build's terminal app read the same marketplace (see
  [which route for which app](#which-route-for-which-app)).
- **Anthropic's directory:** submitted at claude.ai/directory/manage, which needs a paid Claude plan and
  a public GitHub repository. Each version gets an automated check and a security scan. Check it first
  with `claude plugin validate --strict`. The directory reads `icon`, `documentationUrl`, `supportUrl`,
  `privacyPolicyUrl` and `termsOfServiceUrl` from `plugin.json` (the URLs must be `https://`).
- **Claude Desktop:** the directory no longer takes desktop extensions (`.mcpb`); a local server is
  listed by putting it in a plugin. So Exalt Engine's listing would be a plugin; the `.mcpb` file would
  only be for installing by hand.
- Sources: [plugins](https://code.claude.com/docs/en/plugins),
  [plugins reference](https://code.claude.com/docs/en/plugins-reference),
  [plugin marketplaces](https://code.claude.com/docs/en/plugin-marketplaces),
  [publishing](https://code.claude.com/docs/en/plugins/publish),
  [directory](https://claude.com/docs/directory/publish).

### OpenAI's plugin directory

- Plugins with a local server like Exalt Engine's are "Desktop only": they install from the ChatGPT
  desktop app and never run in ChatGPT on the web.
- Listing one in OpenAI's public directory is "limited to approved partners", by asking an OpenAI
  representative. Without that, players add our marketplace themselves (above).
- Sources: [desktop-only plugins](https://developers.openai.com/plugins/deploy/desktop-only),
  [importing marketplaces from GitHub](https://help.openai.com/en/articles/20001504-importing-and-syncing-plugin-marketplaces-from-github),
  checked 21 December 2026.

### Gemini CLI extension, or an Antigravity plugin

- **Gemini CLI extension:** a `gemini-extension.json` at the repository's root with `name`, `version`
  and `mcpServers` (every server setting works except `trust`). The gallery lists public repositories
  with the GitHub topic `gemini-cli-extension` on their own, 24–48 hours after a tagged release; there's
  nothing to submit. Players install with `gemini extensions install <repository URL>`.
- **But** Gemini CLI now serves only paid API keys and Code Assist customers (see
  [Gemini CLI](#gemini-cli)), and Antigravity turns extensions into its own plugins
  (`agy plugin import gemini`; `agy plugin import claude` does the same for Claude Code plugins).
- **An Antigravity plugin** doesn't read Claude Code's manifest: it needs its own
  (`.antigravity-plugin/plugin.json`, which can sit next to `.claude-plugin/plugin.json`) with `name`
  (lowercase, with dashes), `displayName`, `description`, `version`, a square `logo` of at least
  128×128 that ships with it, and `author`, plus an `mcp_config.json`. Up to 3 `suggestedPrompts` and a
  `README.md` (shown before installing) are optional. It must pass `agy plugin validate` with no errors
  and no warnings left.
- **Installing and listing it:** `agy plugin install https://github.com/<owner>/<repo>` installs from
  GitHub. The Marketplace takes plugins through its partner intake form, linked from the marketplace
  page; listed plugins install as `<name>@antigravity-plugins-partners`.
- Sources (the Antigravity ones checked again 21 December 2026):
  [extension reference](https://geminicli.com/docs/extensions/reference/),
  [releasing extensions](https://geminicli.com/docs/extensions/releasing/),
  [Antigravity migration](https://antigravity.google/docs/cli/gcli-migration),
  [building plugins](https://antigravity.google/docs/build-plugins),
  [marketplace](https://antigravity.google/docs/marketplace),
  [plugins](https://antigravity.google/docs/plugins).

### Cursor (Grok Build) one-click link

- **The link:**
  `cursor://anysphere.cursor-deeplink/mcp/install?name=exalt-engine&config=<config>`, where `<config>`
  is the server's settings as JSON, base64-encoded and then URL-encoded.
- **To check before publishing:** whether `<config>` is just `{"command":"uvx","args":["exalt-engine@latest"]}`
  or has the server's name around it (the docs' example has the name around it); and that a link with a
  plain `uvx` works for players whose editor can't find `uvx` (a link can't carry each player's full path).
- **Not in the docs any more:** a web form of the link and an official "Add to Cursor" button image.
- **Listings:** the desktop app's marketplace takes submissions at cursor.com/marketplace/publish; every
  plugin must be open source and is reviewed by hand, and it needs the desktop app's own manifest
  (`.cursor-plugin/plugin.json`). The terminal app's catalog,
  [xai-org/plugin-marketplace](https://github.com/xai-org/plugin-marketplace), takes a pull request
  that pins a public commit by its full hash, and accepts `.claude-plugin/plugin.json`.
  [cursor.directory](https://cursor.directory) is a community-run list.
- **VS Code has the same idea:** `vscode:mcp/install?<URL-encoded JSON with a name>`, wrapped in
  `https://vscode.dev/redirect?url=` for a button on a web page. VS Code shows the settings for the player
  to check before installing.
- Sources: [install links](https://docs.grok.com/build/agents-window/mcp/install-links),
  [Grok Build MCP](https://docs.grok.com/build/agents-window/mcp),
  [plugins reference](https://docs.grok.com/build/agents-window/reference/plugins) (21 December 2026),
  [VS Code MCP developer guide](https://code.visualstudio.com/api/extension-guides/ai/mcp).
