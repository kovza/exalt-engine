# Listing texts for launch day

Ready-to-paste texts for each place Exalt Engine will be listed, with each place's limits as its own
docs gave them on 20 December 2026. Nothing here is published yet. Each text describes only what
v0.1.0 does. No listing uses Grinding Gear Games' art: the only picture is Exalt Engine's own logo.

**Names.** The product is **Exalt Engine**; the package, server and plugin are `exalt-engine`. Listings
say "for Path of Exile 2" and, where there's room, that it's an unofficial fan project.

## The texts, shortest first

**One line (97 characters; the MCP Registry allows 100), for short fields:**

> Path of Exile 2 build lab for your AI: tries ideas, tunes builds, checks them in Path of Building

**Summary (157 characters; Antigravity recommends 120–160), for PyPI and plugin descriptions:**

> An open-source AI theorycrafter for Path of Exile 2. Your AI tries build ideas; Exalt Engine tunes them,
> keeping only those that hold up in Path of Building.

**Short description (one paragraph), for listings that show more:**

> Exalt Engine gives your AI a build lab for Path of Exile 2. It tries ideas, tunes gear and passives,
> and ranks the builds, keeping only the ones that hold up in Path of Building's own calculations. Ask
> for a strong build, an off-meta one, or an upgrade to your own, and get a build card, a Path of
> Building code and a viewer link. It runs on your computer with the AI app you already use: no API
> keys and no accounts. Unofficial fan project, not affiliated with Grinding Gear Games.

**Three starter prompts** (Antigravity allows up to 3):

1. Make me a strong Path of Exile 2 build, and give me the Path of Building code.
2. Make an off-meta Witch build that few people play.
3. Improve my build. Keep my main skill. Here's my PoB code:

## Logo

Every place takes a square image. Keep one master and export from it:

| Size and format | Used by |
|---|---|
| `website/img/logo-512.png`: 512×512 PNG on its dark square background, with about 10% clear space around the emblem | Antigravity (needs at least 128×128, about 10% padding, readable on light and dark), the Claude plugin directory, Grok Build's marketplace (shown at 64×64), the Claude Desktop extension's icon (MCPB recommends 512×512) |
| The same PNG at a public `https://` address (for example the public site's `img/` folder) | The MCP Registry (`icons`: PNG, JPEG, SVG or WebP, by `https://` URL) |
| None | PyPI (no logo field) |

The 512×512 logo keeps its dark square background, which reads on light and dark themes. The viewer
and the public site use the 96×96 `viewer/img/logo-96.jpg`.

## Each place

### PyPI

- **Shows:** the summary (pyproject's `description`, one line, plain text) and the README as the page.
- **Text:** the summary above. Today's pyproject `description` reads "MCP server that lets your own AI
  theorycraft Path of Exile 2 builds and test them with Path of Building's real game math."; changing it
  is a pyproject edit for the release.
- **Before launch:** PyPI doesn't show relative images: the README's banner needs a full `https://`
  address. Relative links to docs/ need full GitHub addresses too.
- Sources: [core metadata](https://packaging.python.org/en/latest/specifications/core-metadata/),
  [writing pyproject.toml](https://packaging.python.org/en/latest/guides/writing-pyproject-toml/),
  [PyPI-friendly README](https://packaging.python.org/en/latest/guides/making-a-pypi-friendly-readme/).

### MCP Registry (and the lists that read it)

The official MCP Registry is where GitHub's MCP list and, by its own settings, Devin Desktop's
**Available** list get servers from (Devin reads the registries its team settings name; it has no form
of its own). The registry is in preview.

- **Fields (`server.json`):** `name` `io.github.kovza/exalt-engine`; `title` (up to 100 characters):
  Exalt Engine; `description` (plain text, **1–100 characters**): the one line above; `version`: an exact
  version such as `0.1.0` (not `latest`); `icons`; `websiteUrl`; `repository`
  (`{"url": "https://github.com/kovza/exalt-engine", "source": "github"}`); one `packages` entry:
  `registryType` `pypi`, `identifier` `exalt-engine`, the same `version`, `runtimeHint` `uvx`,
  `transport` `{"type": "stdio"}`.
- **Proof that we own the PyPI package:** a line `mcp-name: io.github.kovza/exalt-engine` (or the same as
  an HTML comment) in the README, so it's on the PyPI page.
- **How:** `mcp-publisher init`, edit `server.json`, `mcp-publisher validate`, `mcp-publisher login github`,
  `mcp-publisher publish`. Not by pull request.
- Sources: [registry](https://github.com/modelcontextprotocol/registry),
  [quickstart](https://github.com/modelcontextprotocol/registry/blob/main/docs/modelcontextprotocol-io/quickstart.mdx),
  [server.json schema](https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json),
  [Devin Desktop MCP](https://docs.devin.ai/desktop/cascade/mcp), [GitHub MCP](https://github.com/mcp).

### Claude Code plugin directory

See the [plugin plan](PLUGIN-PLAN.md) for how the plugin works. The listing comes from `plugin.json`:

- `name`: `exalt-engine` (lowercase, digits and dashes, up to 64 characters; it may not start with
  `claude-` or `anthropic-`).
- `description`: the summary above. The docs give no length limit.
- `icon`: the 512×512 PNG, inside the plugin (`./logo.png`).
- `homepage`, `repository`, `license` (`MIT`), `keywords`: `path-of-exile-2`, `poe2`, `theorycrafting`,
  `path-of-building`, `builds`.
- `documentationUrl`, `supportUrl`, `privacyPolicyUrl`, `termsOfServiceUrl`: `https://` addresses. A
  README of at least 40 words is required.
- Sources: [plugins reference](https://code.claude.com/docs/en/plugins-reference),
  [pre-submission checklist](https://claude.com/docs/plugins/pre-submission-checklist).

### Antigravity Marketplace

- **Fields (`plugin.json`):** `name` `exalt-engine`; `displayName` Exalt Engine (no "Plugin" or "MCP"
  at the end, no "Antigravity", "Gemini", "Claude" or "Cursor" at the start); `description`: the summary
  above (1–2 sentences, 120–160 characters recommended); `version`; `logo` (see Logo); `suggestedPrompts`:
  the three above; `author`; `homepage`, `license`, `keywords` (lowercase). Unknown keys fail the check.
- **How:** `agy plugin validate` with no errors or warnings. The docs don't say how a plugin from outside
  Google gets into the Marketplace: a partner form is mentioned only for OAuth.
- Source: [building plugins](https://antigravity.google/docs/build-plugins).

### Grok Build (Cursor) marketplace, and cursor.directory

- The marketplace has a **Publish** page, but its form needs a browser, and the docs list no fields or
  limits. cursor.directory, a community list, didn't answer. Use the one line, the short description
  and the 512×512 PNG; check the form on launch day.
- Sources: [marketplace](https://cursor.com/marketplace), [publish](https://cursor.com/marketplace/publish).

### VS Code

VS Code's MCP list couldn't be checked (its page was down on 20 December 2026). VS Code has an install
link (`vscode:mcp/install?...`, see [AI-APPS.md](AI-APPS.md#cursor-grok-build-one-click-link)); the
registry entry above may be what feeds its list. Check before launch.

## Release notes for v0.1.0

> **Exalt Engine 0.1.0: first public release**
>
> An open-source AI theorycrafter for Path of Exile 2. Exalt Engine gives your AI a build lab for Path
> of Exile 2. It tries ideas, tunes gear and passives, and ranks the builds, keeping only the ones that
> hold up in Path of Building's own calculations.
>
> **What's in it**
>
> - **Tuning runs:** your AI proposes 4 or 5 build ideas; Exalt Engine scores them in Path of Building,
>   tunes the best over a few rounds (your AI changes passives and uniques, Exalt Engine tunes rare gear
>   and support gems) and keeps the strongest, with runners-up you can compare and tune further.
> - **Kinds of build:** open (the strongest, popular or not), improve your own build from its PoB code,
>   surprise me, build around a unique, and make a build survivable (capped resistances and a life or
>   energy shield floor).
> - **Honest numbers:** every number is Path of Building's. Mana costs are paid for, rare items are built
>   from Path of Building's mod pools, and the result says what Path of Building doesn't count.
> - **Build card** in the chat (in apps that show them), a **Path of Building code**, and a **viewer**
>   in your browser: gems, gear, the passive tree, stats, side-by-side compare, a share image, and your
>   saved builds.
> - **Start a build** page: pick a class, an ascendancy, a skill (with suggestions) and the kind of
>   build, and copy the request.
> - **Patch notes** from the official forum, for "break the new patch" requests.
> - **A plugin** for Claude Code, Codex and the ChatGPT desktop app; **one-line setup** for Claude Code,
>   Antigravity, Cursor (Grok Build), VS Code and Devin Desktop (Windsurf); step-by-step setup for
>   Gemini CLI.
>   Updates come each time your AI app restarts (the plugin updates when its own update is out).
> - **Claude Desktop extension:** download `exalt-engine.mcpb` below, open it with Claude Desktop and
>   click Install; you don't need uv for it. To update, turn Exalt Engine off and on in Settings >
>   Extensions, or quit Claude Desktop fully.
> - Class portraits and skill icons are downloaded from Path of Building onto your own computer (you can
>   switch that off).
>
> **What it can't do yet**
>
> - **Off-meta and refine-meta** need poe.ninja's statistics, which aren't included yet: until then they
>   run as open builds, and the AI says so.
> - No jewels or special item slots; weapon set 3 isn't supported; passive paths are short, not optimal;
>   choice passives keep their first option unless one is asked for.
> - Rare items are stat targets: check they can roll before crafting.
> - Numbers use Path of Building's default settings (no flasks, charges or conditional buffs).
> - The 1.0.0 patch notes are on pathofexile2.com, which needs a browser: the tool gives the link.
> - Each start checks PyPI for a newer version, so starting needs a network connection (`setup --pin`
>   stays on one version offline).
>
> Check a build in Path of Building before spending currency on it. Unofficial fan project, not
> affiliated with Grinding Gear Games. Full list of limits: docs/LIMITATIONS.md.

## Before launch day

- Full `https://` addresses in the README (banner, docs links), and the `mcp-name` line.
- Decide on pyproject's `description` (the PyPI summary).
- The Claude Desktop extension: try it on a computer without uv (a second macOS user account or a
  Windows PC), and check the first release on PyPI reaches it after turning it off and on.
- Privacy policy and terms pages for the plugin fields above: built (`website/privacy.html`,
  `website/terms.html`); their `https://` addresses exist once GitHub Pages is on. Their links to the
  repository (licence, notices, issues, the setup guide) only work once the repository is public.
- exaltengine.com: the DNS records, the domain check and the order to turn it on are in
  [DOMAIN.md](DOMAIN.md). The domain check can be done any day before launch.
