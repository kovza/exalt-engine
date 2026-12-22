# Security

## Supported versions

Only the latest release gets security fixes. `uvx exalt-engine@latest` (the default setup) picks
it up the next time your AI app starts Exalt Engine. If you pinned a version with `setup --pin`,
update to the latest release.

## Reporting a vulnerability

Please report it privately, not in a public issue: on GitHub, open the repository's **Security**
tab and choose **Report a vulnerability**. Include what you found, how to reproduce it, and what
someone could do with it.

You'll get a reply as soon as possible. Once a fix is released, the report can be made public, with
credit to you if you'd like.

## What's in scope

- **The MCP server** (`exalt-engine`): the tools your AI app calls, and how it handles their
  input, including builds and Path of Building codes.
- **The local viewer server**: the small web server Exalt Engine starts on `127.0.0.1` for viewer
  links and the build card's data. It should only ever answer this computer, never another site
  or device.
- **Setup and downloads**: `exalt-engine setup`, which edits your AI apps' settings files, and the
  files Exalt Engine downloads onto your computer (class portraits and skill icons from Path of
  Building's GitHub). Each download is pinned to one Path of Building version and checked against
  the fingerprint (SHA-256) published with the release; anything that doesn't match is refused.
- **The viewer and the public site**: for example, a build link or PoB code that runs script in
  the page.
- **The release and weekly update workflows** in `.github/workflows/`.

Out of scope: Path of Building, LuaJIT, uv and your AI app themselves (report those to their own
projects), and game balance or wrong build numbers, which are ordinary issues (see
[CONTRIBUTING.md](CONTRIBUTING.md)).
