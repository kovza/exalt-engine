# Working on Exalt Engine

How to set it up, test it and try your copy. [CONTRIBUTING.md](../CONTRIBUTING.md) has the pull
request flow and the rules that matter most.

Working on Exalt Engine itself needs `git`, [uv](https://docs.astral.sh/uv/) and LuaJIT, either
installed (`brew install luajit`, `sudo apt install luajit`) or built from the pinned source with
`./scripts/build_luajit.sh` (needs a C compiler).

```bash
git clone <this repo> exalt-engine && cd exalt-engine
./scripts/setup_pob.sh          # pinned Path of Building into vendor/, ends with a smoke test
uv sync
uv run pytest                   # fast tests (leaves out the slow optimizer and benchmark runs)
scripts/test-all.sh             # every test, then the viewer's tests: required before a merge

# Try it without an AI
uv run exalt-engine-cli score examples/candidate-build.json
uv run exalt-engine-cli export examples/candidate-build.json   # prints a PoB code
uv run exalt-engine-cli decode examples/candidate-build.pob.txt # PoB code -> build XML
```

`scripts/test-all.sh` runs the viewer's tests in headless Chromium, which Playwright installs once:
`uv run --no-project --with "playwright==1.66.0" python -m playwright install chromium`.
Only one full run goes at a time on a computer: a second one waits for the first.

To point an AI app at your checkout, use `uv` with
`["run", "--directory", "/absolute/path/to/exalt-engine", "exalt-engine"]` as its command and args.

**Trying your copy in Claude Desktop.** Players use the desktop extension (a `.mcpb` file), so try
your copy the same way. (Claude Desktop also runs the servers in `claude_desktop_config.json`, where
the `uv run --directory` entry above works once macOS lets Claude Desktop read your checkout's folder;
until then it waits on that permission and times out.) macOS doesn't let extensions read
`~/Documents`, `~/Desktop` or `~/Downloads`. So the extension runs an installed copy of your
checkout, kept in Exalt Engine's data folder, the way players run a release (macOS and Linux):

```bash
python3 scripts/make_desktop_extension.py
```

This installs the copy (a release-style wheel with Path of Building and LuaJIT bundled, so a file
missing from the package shows up before a release), writes `dist/exalt-engine-local.mcpb` and adds
git hooks that reinstall the copy in the background after commits, merges and rebases on `main` and
when you switch to `main` (log: `$TMPDIR/exalt-engine-local-copy.log`). Open the `.mcpb` in Finder (or drag it onto Claude Desktop)
and install it once; it is unsigned, so Claude Desktop may warn first. After a change, switch the
extension off and on (or restart Claude Desktop). To pick up changes you haven't committed, run
`python3 scripts/make_desktop_extension.py --refresh-only`. The copy lives in
`~/Library/Application Support/exalt-engine/local-copy` (Linux: `~/.local/share/exalt-engine/local-copy`);
its `installed.json` says which commit it was installed from. Its launcher sets
`EXALT_UPDATE_CHECK=off`, so it never says a newer version is on PyPI.

Viewer links need nothing else: the server serves the viewer itself on 127.0.0.1. Rebuild and
reinstall the extension (`python3 scripts/make_desktop_extension.py`) if yours still has a
"Viewer address" setting; it is no longer used.

**Trying the players' extension.** The extension players install (`dist/exalt-engine.mcpb`, from
`scripts/build_mcpb.py`; see [RELEASING.md](RELEASING.md#the-claude-desktop-extension)) downloads
Exalt Engine from PyPI. To try it before a release, make a test copy that also looks in a folder of
wheels. The wheel bundles Path of Building and LuaJIT from `vendor/` (`scripts/setup_pob.sh` and
`scripts/build_luajit.sh`). Keep the folder outside `~/Documents`, `~/Desktop` and `~/Downloads`,
which Claude Desktop can't read on a Mac:

```bash
EXALT_BUNDLE=1 EXALT_WHEEL_PLAT=macosx_11_0_arm64 uv build --wheel --out-dir /path/to/wheels
python3 scripts/build_mcpb.py --find-links /path/to/wheels
```

Set `EXALT_WHEEL_PLAT` to your computer's wheel platform (`macosx_11_0_x86_64` on an Intel Mac): left
out, it comes from the Python that runs the build, which can be wrong. This writes
`dist/exalt-engine-mcpb-test.mcpb`, called "Exalt Engine (.mcpb test)" in Claude Desktop, so it can sit
next to the local copy. Turn one of them off while you try the other, so the AI sees each tool once.

Releases, wheels and the weekly Path of Building update are described in
[RELEASING.md](RELEASING.md).

## Updating game data

Data in `src/exalt_engine/data/` and `viewer/data/tree.json` is generated from the pinned PoB commit
in `scripts/pins.env`. To move to a newer PoB: change `POB_COMMIT` there, run `./scripts/setup_pob.sh`
and `./scripts/export_data.sh`, run the tests, and commit the regenerated files. A weekly workflow
does this and opens a pull request (see [RELEASING.md](RELEASING.md)). Format: [DATA.md](DATA.md).
