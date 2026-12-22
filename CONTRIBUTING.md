# Contributing to Exalt Engine

Thanks for helping! Exalt Engine is a fan project for Path of Exile 2 players. Bug reports from
players are as welcome as code.

## Reporting a bad build result

If a build Exalt Engine gave you looks wrong (a number that can't be right, a passive it couldn't
reach, gear that can't roll, a skill that doesn't work like that in game), open an issue with the
**Bug report** form. It asks for:

- **the build's PoB code** (the build card's "Copy PoB code" button);
- **what looked wrong**, and what you expected instead;
- **what Path of Building shows** when you import the same code, if you checked;
- **what you asked your AI for** (the prompt, or the Start a build choices);
- **your AI app and operating system**;
- **your version**: the output of `uvx exalt-engine --version`, if it runs.

The PoB code is the important part: it lets anyone load the exact build. Please leave out anything
personal from what you paste.

Anything else that doesn't work goes in a **Bug report** too, and ideas in a **Feature request**.
Features we mean to build carry the `planned` label. Security problems go to private reporting
instead (see [SECURITY.md](SECURITY.md)).

## Setting up

You need `git`, [uv](https://docs.astral.sh/uv/) and LuaJIT, either installed
(`brew install luajit`, `sudo apt install luajit`) or built from the pinned source with
`./scripts/build_luajit.sh` (needs a C compiler).

```bash
git clone https://github.com/kovza/exalt-engine.git && cd exalt-engine
./scripts/setup_pob.sh          # the pinned Path of Building, into vendor/ (ends with a smoke test)
uv sync
uv run pytest                   # the fast set: a minute or so
scripts/test-all.sh             # every test, then the viewer's tests in a headless browser
```

`scripts/test-all.sh` needs Chromium for Playwright, installed once with
`uv run --no-project --with "playwright==1.66.0" python -m playwright install chromium`.
[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) has more, including how to try your copy in an AI app.

## Making a change

1. Fork the repository and make a branch from `main`.
2. Make your change, with tests: a fix comes with a test that failed before it.
3. Run `scripts/test-all.sh` and make sure everything passes. The fast set (`uv run pytest`) is
   good while you work, but it leaves out the slow optimizer and benchmark tests.
4. Open a pull request against `main`. Say what changed and why, in plain words, and how you
   tested it. Small pull requests are easier to review than big ones.

## The rules that matter most

- **Numbers come from Path of Building.** Every damage, defence and cost figure comes from Path of
  Building's own calculations, run on the user's computer. Never estimate, hard-code or adjust
  a number in Exalt Engine. When Path of Building doesn't model something, say so (a warning, or
  marking the number unverified) instead of making up a value.
- **No Grinding Gear Games art in the repository.** Class portraits and skill icons are downloaded
  from Path of Building's GitHub onto each user's own computer and checked against a fingerprint.
  Never commit images, icons or other art from the game, and never add them to the public site.
- **Game data is generated, not edited.** The files in `src/exalt_engine/data/` and
  `viewer/data/tree.json` come from the pinned Path of Building commit (`scripts/pins.env`), made
  by `./scripts/export_data.sh`. Change the export scripts, not the generated files.
- **Nothing leaves the user's computer.** No tracking and no accounts. Exalt Engine only contacts
  the sites the docs name (Path of Building's GitHub for the art, the official forum for patch
  notes), and a new one needs a good reason and a line in the docs.

## Code style

There is no formatter to run: match the code around your change.

- **Python** 3.10 or newer, with type hints.
- **The viewer** is plain JavaScript modules, HTML and CSS, with no build step and no outside
  libraries. Pages run under a strict Content Security Policy: no inline scripts, and no style
  attributes in the HTML.
- **Words:** comments, messages and docs are short and in plain English, written for players as
  much as for developers.

## License

Exalt Engine is MIT-licensed (see [LICENSE](LICENSE)). By contributing, you agree that your
contribution is released under the same license. Game data is © Grinding Gear Games; see
[NOTICE.md](NOTICE.md) for the full credits.
