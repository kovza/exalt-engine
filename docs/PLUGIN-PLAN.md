# Plan: a Claude Code plugin for Exalt Engine

The plugin's files are in the repository (`plugins/exalt-engine`, `.claude-plugin/marketplace.json`);
Jay's decisions are in [section 5](#5-decisions). Anthropic's directory no longer takes desktop
extensions (`.mcpb`), so a plugin is how Exalt Engine would be listed there. Everything below is from
Anthropic's docs as checked on 20 and 21 December 2026 (sources at the end), and
`claude plugin validate --strict` passes on the files. Installing it from GitHub can't be tested until
Exalt Engine is on PyPI and the repository is public; in Codex and the ChatGPT desktop app it was tried
on 21 December 2026 with a local copy of the marketplace.

## The short answers

- **What it is:** a small folder with four files that tells Claude Code to start Exalt Engine. The
  engine itself stays on PyPI; the plugin holds no engine code.
- **Who it reaches:** Claude Code (the terminal, the IDE extensions and the desktop app's Code tab),
  Cowork when it runs on your own computer, and Claude Desktop's chat: added through Claude Desktop's
  own Add marketplace, it ran in Chat in our test on 22 December 2026, though Anthropic's platform
  table says Chat ignores local servers that come in plugins.
- **What it changes:** the directory blocks `@latest`, so the plugin starts one exact version, and
  players get a new version when the plugin updates, not each time they restart. The plugin is
  installed from the `release` branch, which moves only once PyPI has the version.
- **What it needs from Jay:** a paid Claude plan to submit, and the repository public before the
  listing goes live.

## 1. The files, and where they live

The plugin goes in its own folder, so installing it copies only these files, not the whole repository:

```
.claude-plugin/marketplace.json        our own marketplace (lists the one plugin)
plugins/exalt-engine/
  .claude-plugin/plugin.json           name, display name, version, description, links, icon
  .codex-plugin/plugin.json            the same, plus the logo and listing Codex and ChatGPT show
  .mcp.json                            how to start Exalt Engine
  README.md                            "install uv first", the install line, what it is (40+ words)
  logo.png                             the 512×512 logo (see LISTINGS.md)
```

- **`plugin.json`:** `name` `exalt-engine` (the only required field), `displayName` `Exalt Engine`
  (the name apps show; the marketplace entry sets it too, because the entry's value is the one shown
  when both are set; without it Claude Desktop showed "Exalt engine"), `version` (the same as the
  package's), `description` (the summary in [LISTINGS.md](LISTINGS.md)), `author`, `homepage`,
  `repository`, `license` `MIT` (or a `LICENSE` file in the folder; one of the two is required),
  `keywords`, `icon` `./logo.png`, and for the directory `documentationUrl`, `supportUrl`,
  `privacyPolicyUrl`, `termsOfServiceUrl` (all `https://`; the last two are the site's
  `privacy.html` and `terms.html`), and `network.hosts`: the hosts the server reaches (PyPI and
  files.pythonhosted.org, raw.githubusercontent.com, www.pathofexile.com). `logo.png` is a copy of
  `website/img/logo-512.png`; a test keeps them the same. Only Anthropic's directory reads `icon`:
  installed from our own marketplace, Claude Desktop shows a plain icon.
- **`.codex-plugin/plugin.json`:** Codex and the ChatGPT desktop app read this file first and ignore
  `.claude-plugin/plugin.json` when it's there. Claude Code doesn't read it, and its strict check
  rejects unknown fields, so the listing (`interface`) can't go in the Claude manifest. The file
  repeats the plugin's identity (`name`, `version`, `description`, `author`, `homepage`,
  `repository`, `license`, `keywords`) and points `mcpServers` at the shared `./.mcp.json`. Its
  `interface` holds the listing:
  - `displayName`, and a `shortDescription` of 30 characters at most;
  - `developerName`, and `category` `Entertainment` (one of OpenAI's fixed titles);
  - the site, support, privacy and terms links;
  - `logo` and `composerIcon`, both `./logo.png`. Without them ChatGPT shows a plain folder.

  Its version moves with the others (the weekly update bumps it, and `release.yml` checks it).
- **`marketplace.json`** at the repository's root: `name` (for example `exalt-engine`), `owner`, and
  `plugins` with one entry: `{"name": "exalt-engine", "displayName": "Exalt Engine", "source":
  "./plugins/exalt-engine", "description": ...}` (the same description). Names such as
  `claude-plugins-official` are reserved; ours isn't.
- **Name checks:** `exalt-engine` is lowercase with a dash, under 64 characters, doesn't start with
  `claude-` or `anthropic-`, and isn't a reserved word (`claude`, `mcp`, `plugin`...). A name that looks
  like a known brand is held for a person to review; "Path of Exile" stays out of the name for that
  reason.

## 2. How it starts Exalt Engine

`.mcp.json`:

```json
{
  "mcpServers": {
    "exalt-engine": {
      "command": "uvx",
      "startup_timeout_sec": 60,
      "args": ["exalt-engine==0.1.0", "serve", "--plugin"]
    }
  }
}
```

- **An exact version, not `@latest`.** The directory's checklist blocks a launcher that runs a
  package by a range or `@latest`. So the version here and in `plugin.json` moves with the package's:
  in the same commit as `pyproject.toml` (by hand, see [RELEASING.md](RELEASING.md), or by the weekly
  Path of Building update, whose bump covers these two lines). `release.yml` refuses to publish when
  they don't match. Players then update when the plugin updates (the setup command's `@latest` keeps
  updating on each restart, as now).
- **`serve --plugin`** tells the server it was pinned by the plugin. Its "a newer version is out"
  notice then says the plugin brings the new version once its update is out, and how to update it:
  `/plugin` in Claude Code, or `codex plugin marketplace upgrade` for Codex and the ChatGPT desktop app
  (it goes by the app's name, and names both when it can't tell), not to restart or to run `setup`
  (`serve --pinned`, which `setup --pin` writes, says that).
- **`startup_timeout_sec`** is for Codex, which reads Claude Code's plugin format and this key with it
  (Claude Code's own validator accepts it). The first start downloads Exalt Engine: 4–6 seconds on a
  fast connection with an empty uv cache (test of 21 December 2026), longer on a slow one. Codex's docs
  give a server 10 seconds to start; the Codex in the ChatGPT desktop app (0.179) gave 30. 60 leaves room.
- **The `release` branch.** After PyPI publishes a version, `release.yml` fast-forwards the
  `release` branch to that tag's commit. The directory and our own marketplace follow `release`, not
  `main`, so the plugin never starts a version PyPI doesn't have yet.
- **A reviewer may look first.** The checklist prefers "a file in the plugin with plain arguments"
  and holds a package-manager launch like `uvx` for a reviewer. That's a hold, not a refusal.
  The other way is a small start script inside the plugin, but it would need one per system (shell and
  PowerShell) and an engine-side choice; `uvx` is simpler, and the plan keeps it.
- **It starts on its own:** plugin servers run in every session where the plugin is on. The docs read
  don't say whether Claude Code asks the player to approve it first.

**If the player has no uv:** Claude Code can't start `uvx`, and Exalt Engine shows as failed in
Claude Code's `/mcp` list. The docs read don't say what message the player sees. So:
- the plugin's README puts "install uv first" at the top, with the two install lines from the main
  README;
- the listing's description could say it too, if there's room;
- later, if needed, a start script in the plugin could print a plain "install uv" message instead.

## 3. Submitting to Anthropic's directory

- **Where:** claude.ai/directory/manage, **Submit new** > **Plugin bundle**, with the plugin path
  `plugins/exalt-engine`.
- **Who:** a paid Claude plan (Pro, Max or Ultra from your own account; on Team or Enterprise, an
  Owner). Free accounts can't.
- **The repository:** on GitHub, and public before the listing goes live. During validation it can stay
  private if the Claude GitHub App is installed and you agree to upload the source.
- **Checks:** run `claude plugin validate --strict ./plugins/exalt-engine` first; the portal's
  **Validate** runs more. Every version gets automated validation and a security scan, which flags
  behaviour the listing doesn't mention. Some versions are held for a reviewer (see section 2). A
  **Data handling** step asks what data the plugin uses: Exalt Engine keeps builds on the player's
  computer, downloads portraits and icons from Path of Building's GitHub, reads the official patch
  notes, uv checks PyPI for the pinned version, and once a day the server asks PyPI for the newest
  version number (and GitHub for what it brings).
- **Updates:** set the tracked branch to `release` when submitting (the form's "Branch or tag"; empty
  means the default branch). Each release moves it with a higher `version`, and the directory picks up
  the commit; later versions that pass go live by themselves unless auto-publish is off or a reviewer
  holds them.
- **Our own marketplace needs no form:** once the repository is public, players can install with
  `/plugin install exalt-engine --marketplace kovza/exalt-engine#release`, or
  `claude plugin marketplace add kovza/exalt-engine#release` and then
  `claude plugin install exalt-engine@exalt-engine`. `#ref` is the spelling Claude Code's docs give
  for a branch. `@release` also works (tested with version 2.1.353 on a public repository), but `@`
  already separates plugin and marketplace in `exalt-engine@exalt-engine`. Not yet tried on this
  repository, as it is private: see the launch-day check in [RELEASING.md](RELEASING.md).

## 4. Claude Desktop, and the `.mcpb`

- **The plugin does run in Claude Desktop's chat.** Anthropic's platform table says local MCP servers
  in plugins are *ignored* in Chat (claude.ai, the desktop app and the mobile apps), but the plugin
  added through Claude Desktop's own **Explore** > **Plugins** > **Add** > **Add marketplace** ran in
  Chat in our test on 22 December 2026. They also load in Cowork when the session runs on your
  computer, and in Claude Code, including the desktop app's Code tab. That Add marketplace takes
  `kovza/exalt-engine` but not `#release`, so it follows the main branch: the setup page gives it only
  as a last resort.
- **So the `.mcpb` desktop extension stays Claude Desktop players' main way**, installed by hand (open
  the file with Claude Desktop, or from Settings > Desktop app > Extensions). The directory no longer lists `.mcpb` files, so it would be a download
  from GitHub Releases, linked from the README and the setup page.
- **The `.mcpb` is built** by `scripts/build_mcpb.py`, in the release workflow
  ([RELEASING.md](RELEASING.md#the-claude-desktop-extension)). It's MCPB's `uv` type and starts
  `uv tool run exalt-engine@latest`, so it updates the same way as the other apps and never needs
  reinstalling. Claude Desktop 19.39161 installed and ran a test extension built this way on
  21 December 2026.

## 5. Decisions

Jay's answers, 21 December 2026:

1. **Pinned versions: yes.** Plugin players update with the plugin, not on each restart (the
   directory requires it). The version moves with the package's, and the plugin follows the `release`
   branch, which moves only once PyPI has the version.
2. **Both routes in Claude Code: both fixes.** The plugin's README and AI-APPS.md say to use one.
   `setup` asks `claude plugin list --json`; with the plugin installed and on, it leaves Claude Code
   alone and says why. When setup's own entry is there too, it only warns (two copies, every tool
   twice) and gives `uvx exalt-engine setup --remove --client claude-code`: the player picks the route.
3. **Privacy policy and terms pages: yes**, two short pages on the public site, `website/privacy.html`
   and `website/terms.html`, linked from every page's footer. Their `https://` addresses exist once
   GitHub Pages is on.
4. **Who submits: Jay**, from his own paid account, after the repository is public. Our own
   marketplace is open from launch day while the directory's review runs.
5. **The update notice for plugin players:** its own line, pointing to `/plugin` in Claude Code or
   `codex plugin marketplace upgrade` in Codex (`serve --plugin`).

## Sources (checked 20 December 2026; none showed a date)

- [Plugins](https://code.claude.com/docs/en/plugins)
- [Plugins reference](https://code.claude.com/docs/en/plugins-reference)
- [Plugin marketplaces](https://code.claude.com/docs/en/plugin-marketplaces)
- [Publishing plugins](https://code.claude.com/docs/en/plugins/publish)
- [Directory: publishing](https://claude.com/docs/directory/publish)
- [Submitting a plugin](https://claude.com/docs/plugins/submit)
- [Pre-submission checklist](https://claude.com/docs/plugins/pre-submission-checklist)
- [Platform support](https://claude.com/docs/plugins/platform-support)
- [Marketplace reference](https://code.claude.com/docs/en/plugins/marketplace-reference) and
  [plugin CLI reference](https://code.claude.com/docs/en/plugins/cli-reference) (checked 21 December 2026):
  `owner/repo@ref`, `claude plugin list --json`.
