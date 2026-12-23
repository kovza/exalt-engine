# Releasing and updating Path of Building

Three workflows in `.github/workflows/`:

| Workflow | When | What |
|---|---|---|
| `ci.yml` | pushes to `main`, pull requests, by hand | Tests on Linux, macOS and Windows against the pinned PoB and LuaJIT, plus the viewer tests |
| `release.yml` | a pushed `vX.Y.Z` tag, or by hand | Builds a self-contained wheel per platform, smoke-tests each, builds the Claude Desktop extension, publishes to PyPI and GitHub Releases, then moves the `release` branch the Claude Code plugin is installed from |
| `update-pob.yml` | daily (05:37 UTC), or by hand | Moves to the newest Path of Building release that has been out for 2 days; merges and releases it if the guard rails pass, otherwise opens a PR for review |

Every release reaches every user: the AI apps launch `uvx exalt-engine@latest`, and the Claude
Desktop extension runs the same with Desktop's uv, so each picks up a new version the next time the
app starts the server. Treat publishing to PyPI accordingly. The Claude Code plugin is the exception:
it starts one exact version, and its players get a new one when the plugin updates (see
[The Claude Code plugin](#the-claude-code-plugin)).

## One-time setup

1. **PyPI trusted publishing.** On PyPI, under *Your account → Publishing → Add a new pending
   publisher* (or the project's *Settings → Publishing* once it exists), add a GitHub publisher with:
   - PyPI project name: `exalt-engine`
   - Owner and repository: this repository on GitHub
   - Workflow name: `release.yml`
   - Environment name: `pypi`

   No API token is stored anywhere; the publish job gets a short-lived token through OIDC.
2. **GitHub environment `pypi`.** In the repository, *Settings → Environments → New environment*
   named `pypi`, then:
   - **Wait timer: 1440 minutes (24 hours). Recommended.** Every release, the automatic ones
     included, then builds and smoke-tests at once but waits a day before anything reaches PyPI.
     That day is your window to stop a bad release: open the waiting *Release* run and choose
     *Cancel workflow*. Nothing is published and no GitHub release is created. The window only
     helps if someone looks. Every automatic release starts as an update PR, which notifies you
     if you watch the repository, so read those PRs as they arrive. The timer applies to hand
     releases too; lower it on the same settings page when an urgent fix can't wait.
   - **Deployment branches and tags:** *Selected branches and tags*, add the tag pattern `v*`, so
     only tag runs can publish (runs started by `update-pob.yml` run on the tag, so they qualify).
   - Required reviewers are optional. They turn every release, including the automatic ones, into
     a manual approval. That is stronger than the wait timer, but nothing ships unless someone
     approves it.
3. **Let workflows open pull requests.** *Settings → Actions → General → Workflow permissions*:
   tick "Allow GitHub Actions to create and approve pull requests". `update-pob.yml` needs it.
4. **Branch and tag rules.** `update-pob.yml` never pushes to `main`. It squash-merges its own PR
   and creates the `vX.Y.Z` tag through the API, both as `github-actions[bot]` with the workflow's
   `GITHUB_TOKEN`. Rules that require reviews or status checks on `main` make the merge fail, and
   rules that restrict creating `v*` tags make the tagging fail. Either way the PR is labelled
   `needs-review` and gets a comment that says what failed (see
   [When the update workflow fails](#when-the-update-workflow-fails)). Options:
   - Let GitHub Actions bypass those rules: in a ruleset, add it to the bypass list if your plan
     offers that.
   - Or create a GitHub App (or a fine-grained PAT) that may bypass the rules, store its
     credentials as secrets, and use its token in `update-pob.yml`'s `finalize` job
     (`actions/create-github-app-token`, then pass it as `GH_TOKEN`). A tag created with such a
     token *does* trigger `release.yml` by itself, so also remove the "Start the release" step.
     Otherwise the release can start twice, and the second publish fails on PyPI.
5. **Repository variables** (optional; *Settings → Secrets and variables → Actions → Variables*):
   - `POB_SOAK_DAYS`: how many days a PoB release must have been public before it is adopted.
     Default 2.
   - `POB_SKIP_TAGS`: comma-separated PoB tags never to adopt, e.g. after a rollback. It applies to
     every run, also those started by hand.
6. **Issue labels.** `uv run scripts/make_labels.py` prints the `gh label create` commands for
   `.github/labels.json`, and `--apply` runs them (safe to run again). The issue forms in
   `.github/ISSUE_TEMPLATE/` add `bug` and `enhancement` by themselves; the app and system labels
   are added by hand.
7. **Private vulnerability reporting.** *Settings → Code security → Private vulnerability
   reporting*: enable it once the repository is public. [SECURITY.md](../SECURITY.md) and the
   issue chooser send security reports there, and the chooser has no blank issue to fall back on.
8. **Security checks.** Three files are already in the repository:
   - `dependabot.yml` (in `.github/`): a monthly PR for the workflow actions and one for the Python
     packages in `uv.lock`. It skips versions less than a week old and leaves `pyproject.toml`'s
     ranges alone.
   - `codeql.yml`: CodeQL scans the Python, the viewer's JavaScript and the workflows on every PR,
     every push to `main` and every Monday.
   - `dependency-review.yml`: fails a PR that brings in a package with a known high or critical
     vulnerability.

   The last two skip while the repository is private (a private repository needs GitHub Code
   Security for them). Once it is public, under *Settings → Code security*:
   - turn on secret scanning with push protection, Dependabot alerts and Dependabot security
     updates;
   - leave CodeQL's *default setup* off, because `codeql.yml` is the advanced setup and the two
     can't run together.

   A ruleset on `main` can then require the checks `Analyze (python)`,
   `Analyze (javascript-typescript)` and `Analyze (actions)` next to the CI ones. Step 4 applies to
   them too: the update PR that `update-pob.yml` opens doesn't start them.

## Cutting a release by hand

1. Bump the version in `pyproject.toml` and `src/exalt_engine/__init__.py` (they must match), and
   in the plugin: `"version"` in `plugins/exalt-engine/.claude-plugin/plugin.json` and
   `plugins/exalt-engine/.codex-plugin/plugin.json`, and `exalt-engine==X.Y.Z` in
   `plugins/exalt-engine/.mcp.json`. Then run `uv lock` (the lock file records the project's own
   version).
2. Commit: `git commit -am "Release vX.Y.Z"`.
3. Tag and push: `git tag vX.Y.Z && git push origin main vX.Y.Z`.

`release.yml` checks that the tag matches both version strings, and the plugin's three, and builds
five wheels:
`manylinux_2_17` x86_64 and aarch64, macOS 11+ arm64 and x86_64, and Windows x64. The Linux builds
run in digest-pinned manylinux2014 images and fail if the bundled LuaJIT needs a glibc newer than
2.17. Each wheel is installed in a clean environment with no LuaJIT on PATH and no `vendor/`
folder. The workflow then runs `exalt-engine check` and scores `examples/candidate-build.json`
(the result must equal the source checkout's). Finally it publishes to PyPI, after the `pypi`
environment's wait timer, and creates a GitHub release with the wheels and `exalt-engine.mcpb`
attached. There is no sdist: the bundled engine comes from `vendor/`, which a source distribution
wouldn't contain.

To try the build without publishing, run *Actions → Release → Run workflow* on any branch with
`publish` unticked. Ticking `publish` only works on a `vX.Y.Z` tag ref.

### The Claude Code plugin

`plugins/exalt-engine` starts `uvx exalt-engine==X.Y.Z serve --plugin`: one exact version, because
Anthropic's plugin directory doesn't take `@latest`. Its
version moves with the package's (step 1 above; the daily Path of Building update bumps it too).
After PyPI publishes, the `plugin-branch` job fast-forwards the branch `release` to the tag's commit
(it creates the branch the first time, and leaves it where it is when the tag is older). The plugin
directory and our own marketplace (`kovza/exalt-engine#release`) follow `release`, so the plugin
never starts a version that isn't on PyPI yet.

Without CI, or when the job fails, move it by hand once the version is on PyPI (re-running the
daily update won't: it stops once PyPI has the version):

```bash
git push origin vX.Y.Z^{commit}:refs/heads/release   # fast-forward only; git refuses anything else
```

GitHub may refuse the workflow's own token a move that brings changed files in `.github/workflows/`
(a GitHub App needs the `workflows` permission for that, which `GITHUB_TOKEN` can't be given; not yet
tried). To avoid moving it by hand then, add a repository secret `RELEASE_BRANCH_TOKEN`: a
fine-grained token for this repository with Contents and Workflows read and write. The job uses it
when it's there.

Before a release that changes the plugin's files, check them:
`claude plugin validate --strict --profile directory plugins/exalt-engine` (the tests run it too when
the `claude` command is there).

**Launch-day check**, once the first release has created `release` and the repository is public. On
macOS and in Windows PowerShell, each with a Claude Code that hasn't added the marketplace yet:

```bash
claude plugin marketplace add kovza/exalt-engine#release
claude plugin marketplace list        # exalt-engine shows ref "release", not "main"
claude plugin install exalt-engine@exalt-engine
claude plugin uninstall exalt-engine@exalt-engine
claude plugin marketplace remove exalt-engine
claude plugin install exalt-engine --marketplace kovza/exalt-engine#release   # the README's one step
```

Both installs should start the version PyPI has (`/mcp` in a session lists the server). Run the
first line before the README's install command goes live.

### The Claude Desktop extension

The `desktop-extension` job runs `scripts/build_mcpb.py`, which writes
`dist/exalt-engine.mcpb`. The file has three small parts: `manifest.json`, an empty `pyproject.toml`
and the icon. It holds no engine code: Claude Desktop starts `uv tool run exalt-engine@latest` with
its own uv, so the file stays the same from release to release and players never reinstall it. Its
icon is `website/img/logo-512.png`. It is built before anything is published, so if it can't be
built, nothing is released. Its name never changes, so
`https://github.com/kovza/exalt-engine/releases/latest/download/exalt-engine.mcpb` always gets the
newest one.

Without CI (no Actions minutes), build it and attach it to the release by hand:

```bash
git checkout vX.Y.Z   # the manifest takes its version from the checkout
python3 scripts/build_mcpb.py
gh release upload vX.Y.Z dist/exalt-engine.mcpb --clobber
```

Before the first release, check the file with MCPB's own tool too:
`npx @anthropic-ai/mcpb validate <the unzipped folder>/manifest.json`. On 21 December 2026, MCPB 2.1.2
accepted the manifest (checked with a 96-pixel icon, which drew a warning that 512×512 is
recommended; the logo is 512×512 now).

## Automatic Path of Building updates

Every day `update-pob.yml` runs five jobs. Only `prepare` and `tests` run Path of Building's
code, and neither can write to the repository.

1. **detect** (runs no PoB code):
   - Lists PathOfBuilding-PoE2's **releases** (no drafts, no pre-releases, no dev commits) and
     picks the newest one that was published at least `POB_SOAK_DAYS` days ago (default 2) and
     isn't in `POB_SKIP_TAGS`. A newer release that is still soaking is noted in the run summary
     and picked up by a later run.
   - Resolves its tag to a commit and asks GitHub how it relates to `POB_COMMIT` in
     `scripts/pins.env`. If the release is *ahead*, it goes on. If it is *behind* or *identical*,
     the pin already contains it, so the run stops: it never moves the pin backwards, even when
     the pin is a newer dev commit. If the two have *diverged*, the update goes ahead but is held
     for review.
   - Stops if an update PR for that commit is already open.
   - On scheduled runs only, stops if the newest update PR for that tag was closed without merging,
     and says "skipped: PR #N was closed unmerged" in the run summary. A run started by hand
     (*Run workflow*) tries the release again from the start, with a new PR.
   - Fetches both PoB commits (no checkout) and scans `git diff old new`; see
     [Guard rails](#guard-rails).
2. **prepare** (runs the new PoB with a read-only token, no saved git credentials, no caches):
   scores every `examples/*.json` build and records the data counts with the current pin. Then it
   bumps `POB_COMMIT`, runs `scripts/setup_pob.sh` and `scripts/export_data.sh`, and scores again.
   The export also refreshes where the portraits and skill icons are in PoB's art and the art
   files' fingerprints (`portrait_art.json`, `gem_icon_art.json`; no art). If PoB changes its gem
   icon sheet's layout (another size or format), `scripts/export_gem_icons.py` stops and the run
   fails until it is updated; a new skill needs nothing by hand. Portraits never hold up an update
   that way: if their layout is one `scripts/export_portraits.py` doesn't know, it keeps the current
   `portrait_art.json` (its pictures still download from the older PoB commit it names), adds the
   reason to it as `"kept"`, and puts a warning on the run and in its summary. Players see the same
   portraits as before, and initials for a class or ascendancy that is new, until the script and
   `portraits.py` read the new layout.
   Its only output is an artifact: the two snapshots and a `git diff --binary` patch of
   `scripts/pins.env`, `src/exalt_engine/data/` and `viewer/data/tree.json`.
3. **apply** (runs no PoB code, and no code from the patch; may push): checks out the same `main`
   commit and takes a copy of `scripts/pob_update_check.py` from it, outside the work tree, which
   runs every check below with `python3 -I`. It does the patch version bump itself
   (`pyproject.toml`, `src/exalt_engine/__init__.py`, exalt-engine's entry in `uv.lock`, confirmed
   with `uv lock --check`, and the plugin's two `plugin.json` files and `.mcp.json`). It checks the paths the patch names against the allowlist
   and applies it only if they all pass. Then it recomputes everything that changed relative to
   `main` and checks that against the allowlist too. If either check fails, the job fails and
   nothing is pushed. Otherwise it commits and pushes the branch `update-pob/<commit>`. The squash
   merge of this commit *is* the release commit.
4. **tests** runs `ci.yml` (Linux, macOS, Windows and the viewer tests) on that commit, with
   `save-cache: false`, so this run can restore caches but never saves to `main`'s cache scope.
5. **finalize** applies the guard rails (`scripts/pob_update_check.py compare`). It opens or
   updates a PR showing the old and new PoB release with a compare link, the version it releases,
   data counts, example-build DPS and life, per-OS test results, every hold reason and the
   decision. Any older open `update-pob/*` PR that this workflow opened (from this repository,
   by `github-actions[bot]`, never a fork's) is closed with a "superseded by #N" comment, so a
   stale one can't be merged later and move the pin backwards. Then:
   - If every guard rail passes, it squash-merges the PR (only if the PR head is still the tested
     commit). It checks that the merge commit's parent is the `main` commit the update was built
     on and that its tree is exactly the tested tree. It creates the tag `vX.Y.Z` on that commit
     through the API (never on "whatever `main` is now") and starts `release.yml` with
     `publish=true`. A tag created with `GITHUB_TOKEN` doesn't trigger workflows; a dispatch does.
   - Otherwise it labels the PR `needs-review` and leaves it open.

Daily runs plus the soak period mean a PoB release is adopted about 2 to 3 days after it comes out.
A PR held for review then waits for that review, and every release waits out the `pypi` wait timer:
an update that passes every guard rail reaches PyPI about 3 to 4 days after Path of Building's
release. A run with nothing to do stops in `detect` after a few API calls.

### Guard rails

The update is held for review (PR labelled `needs-review`, nothing merged or released) if any of
the `detect` or `finalize` checks below holds. The `apply` allowlist is stricter: if it fails,
the run fails and nothing is pushed or opened at all.

From `detect`, computed from GitHub's view of the upstream repository:

- the pinned commit and the release have diverged;
- the upstream diff touches `runtime/`, `src/HeadlessWrapper.lua`, `src/Launch*.lua` or
  `src/Update*.lua`;
- it adds or changes a symlink or submodule, or changes a binary file other than an image;
- an added line in a Lua file (outside `spec/`) contains `os.execute`, `io.popen`, `ffi`,
  `package.loadlib`, `loadstring`, `load(...)`, `dofile`/`loadfile`/`require` of a non-literal
  path, `dofile`/`loadfile` of a non-`.lua` file, `io.open` with a write, append or unknown mode,
  `io.output`, `os.remove`/`os.rename`, `package.cpath`/`loaders`/`searchers`, the `debug`
  library (other than `debug.traceback`), `getfenv`/`setfenv`, `sethook`/`getinfo` (also
  aliased; not lcurl's `easy:getinfo`), `string.dump`, `jit.attach`/`jit.util`/`jit.profile`,
  `getmetatable("")` (the string metatable), an assignment to `string.*`, a builtin such as
  `type` redefined as a function or through `_G.`, or a string literal naming one of these
  (`os["execute"]`). String contents and comments are blanked before matching, so mod text
  such as "Skills which require Glory" doesn't count.

  This holds more often than you might expect. PoB legitimately writes files and touches
  `src/Launch.lua` and `runtime/` from time to time: of the releases v0.24.0 to v0.26.0, two of
  three would have been held. Each hold lists the matching lines with links.

From `apply`, the allowlist, which fails the run instead of holding the update. First the paths
the patch names (nothing is applied unless they pass), then the change recomputed from git's view
of the index against `main` rather than taken from the artifact:

- the patch names a path outside the allowlist, renames or copies a file, or is empty;
- a file other than `scripts/pins.env`, `src/exalt_engine/data/*.json`, `viewer/data/tree.json`,
  `pyproject.toml`, `src/exalt_engine/__init__.py`, `uv.lock` or the plugin's
  `plugins/exalt-engine/.claude-plugin/plugin.json`, `plugins/exalt-engine/.codex-plugin/plugin.json`
  and `plugins/exalt-engine/.mcp.json` changed. This includes deleted,
  renamed, symlinked or executable files, and new files outside `src/exalt_engine/data/`;
- `scripts/pins.env` changed anywhere but its `POB_COMMIT=` line, or not to the expected commit;
- a version file changed anything but its version line (in `uv.lock`, only exalt-engine's own
  entry), or not by exactly the expected patch bump;
- `src/exalt_engine/data/meta.json` doesn't record the expected PoB commit.

From `finalize`:

- a test job fails (or is cancelled) on any OS. One test fails on purpose when PoB adds a class or
  ascendancy: its portrait has no face point yet in `src/exalt_engine/data/portrait_faces.json`,
  so its close-up would be a guessed crop. Look at the new portrait, add `"Name": [x, y]` (where
  the face is, as shares of the portrait's width and height; a third number zooms in, as a share
  of the width, default 0.3) and merge by hand. The exception is an update that kept the current
  portraits because it couldn't read Path of Building's new art layout ("Portraits kept" in the run
  summary): that test then passes, so the update can merge and release by itself, and a new class or
  ascendancy shows its initials until the new layout is read;
- an example build's combined DPS or life changes by more than 25% either way, fails to score,
  or gains a warning it didn't have;
- the skills, supports, passives, uniques, classes or ascendancies count drops by more than 5%, or by 20 or more entries;
- the passive tree version (`treeVersion` in `meta.json`) changes;
- `main` moved while the update was being tested (the tested commit isn't what would be merged).

The thresholds and patterns are constants at the top of `scripts/pob_update_check.py`
(`MAX_STAT_CHANGE`, `MAX_COUNT_DROP_FRACTION`, `MAX_COUNT_DROP_ABS`, `WATCHED_STATS`,
`DEFAULT_SOAK_DAYS`, `DANGEROUS_PATH_RE`, `CODE_PATTERNS`, `DATA_FILES`, ...). Their behaviour is
covered by `tests/test_pob_update_check.py`. Every candidate build in `examples/*.json` is checked,
so adding one there adds it to the guard rails (it must score cleanly with the current pin).

### Threat model

The automation is built around one question: what if a Path of Building release is malicious
(a compromised maintainer account, say) rather than just broken?

**What it does protect against:**

- **PoB code taking over this repository through the workflow.** PoB's Lua runs only in `prepare`
  and `tests`. Both have a read-only token and no saved git credentials, and neither saves
  caches. Their output is data that jobs running no PoB code check before anything is pushed.
  `prepare` can put anything in its patch, so `apply` treats it as hostile: it runs nothing from
  the patched work tree. Its checker is a copy taken from the base commit, outside the work
  tree, run with `python3 -I` (a patched `scripts/pob_update_check.py` or a planted
  `scripts/json.py` is never imported). The patch's paths are checked before `git apply`
  touches the tree, and any finding fails the job. After applying, only git and that copy run
  until the push, and nothing writes `$GITHUB_ENV`, `$GITHUB_PATH` or `BASH_ENV`, so the step
  that holds the token can't be steered by the patch. A malicious release therefore cannot
  push code, workflows or tags, or merge anything: the most it can push is an update branch
  that changes only the pin, the generated data and the version (see the next point).
- **PoB code smuggling changes into Exalt Engine itself.** The allowlist means an automatic
  update can only change the pin, the generated data files and the version number, and only
  in the expected way. Our Python, the Lua glue in `src/exalt_engine/lua/`, the workflows and the
  build scripts can only change through a human-reviewed PR.
- **Moving backwards.** The compare status stops downgrades, and superseded update PRs are
  closed.
- **Releasing something other than what was tested.** The merge must match the tested head, the
  merge commit's parent and tree are checked, and the tag goes on that exact commit.
- **Adopting a release the moment it appears.** The soak period gives the PoB community 2 days
  to notice a bad release, and the `pypi` wait timer gives you a day to cancel one of ours.
- **Obviously dangerous upstream changes**, such as new process spawning, native code loading,
  code loaded from strings, file writes, or changes to PoB's launcher and runtime. These are held
  for a human.
- **Build tooling drift.** Actions are pinned by commit, the manylinux images by digest, uv by
  version (and by hash inside the images), and the build backend (hatchling and its
  dependencies) by hash in `scripts/build-constraints.txt`. The Linux wheels also fail if LuaJIT
  needs a glibc newer than 2.17.

**What it does not protect against:**

- **Malicious Lua that avoids the scan.** The scan matches patterns one line at a time. It is
  easy to evade on purpose: build a name from pieces (`_G[("ex").."ecute"]`), hide code inside a
  multi-line string, or feed data to code that already exists (PoB already calls `loadstring` on
  tree data). It catches carelessness and raises the bar; it is not a sandbox. The sandbox in
  `src/exalt_engine/lua/pob_boot.lua` and the soak period are the real limits here.
- **Fake guard-rail inputs.** The snapshots, data counts and test results are produced by the
  code being checked, so a malicious release can make them look perfect. Those guard rails catch
  *broken* releases, not malicious ones.
- **The content of allowlisted files.** The allowlist limits *which* files change, not *what's
  in* them. The JSON data comes from the new PoB. Our Python only parses it, and the viewer must
  keep treating its strings as text.
- **What users run.** Every wheel bundles PoB's Lua, and users run it on their own machines. An
  upstream release that passes the scan and the guard rails, and isn't noticed during the soak
  period or the wait timer, reaches every user on their next restart. If nobody watches, the
  timers only delay that.
- **Cache poisoning, fully.** The untrusted jobs run on `main`'s ref. Our steps don't save caches
  there, but code with root on a hosted runner can extract the job's runtime token and write
  cache entries itself. Only `ci.yml` and `portrait-art.yml` (which saves the art for its tests)
  restore caches; `release.yml` and the update's trusted jobs use none. So this can falsify CI
  results on `main` but cannot alter a release.
- **Tags moved upstream.** The soak period goes by when the release was published. A tag
  force-moved to a new commit later still looks old (the scan and compare status still apply).
- **A compromised GitHub account, repository, PyPI account, or GitHub itself.**

### Reviewing a held PR

- Read the reasons in the PR description, the upstream compare link and PoB's release notes.
- For upstream scan findings, follow the links and check that each flagged line is ordinary PoB
  behaviour (saving builds, its own exporter, an updater change) and not something new reaching
  for the network, processes or your files.
- Check that DPS and life changes match what the release says it changed, that new warnings are
  real (renamed gems or nodes, removed mods), and that count drops are intentional removals.
- For a new passive tree, open the viewer on the PR branch and check that the tree draws correctly.
- CI doesn't start on the PR by itself (it was opened with `GITHUB_TOKEN`); the tests already ran in
  the update workflow run linked in the PR. Close and reopen the PR to run CI on it again.
- **Merging a held PR doesn't release it.** The PR already bumps the version. After a squash
  merge, tag the merge commit and push the tag, which starts `release.yml`:
  `git fetch origin && git tag vX.Y.Z <merge commit> && git push origin vX.Y.Z`.
  If `main` moved in the meantime, the version files may conflict. Resolve them so that the
  version is one patch above the latest release.
- Closing a held PR without merging skips that release: the daily runs leave it alone and note
  "skipped: PR #N was closed unmerged" in their run summary. A newer PoB release is still picked up
  as usual. To try the skipped one again, use *Actions → Update Path of Building → Run workflow*:
  it opens a new PR, and merges and releases it if every guard rail passes this time. (Re-running an
  old scheduled run doesn't help: it still counts as scheduled.) To never adopt a release, not even
  by hand, add its tag to `POB_SKIP_TAGS`.
- An update PR that was closed as superseded by a newer release counts as closed too. If you then
  drop the newer release (`POB_SKIP_TAGS`) and want the older one after all, run the workflow by hand.

### When the update workflow fails

- **Before a PR exists** (the new PoB doesn't boot, the data export breaks, the patch doesn't
  apply or is outside the allowlist, an API call fails): nothing is pushed or opened, and the
  run shows as failed. An allowlist failure is listed in the run summary; treat it as a
  possibly malicious release until you know why `prepare` produced it. GitHub
  emails the person who last changed the workflow's schedule. The next day's run tries again (and
  fails again, with another email), so while you look into it, add the tag to `POB_SKIP_TAGS` or
  disable the workflow. Once the cause is fixed, take the tag out again and run the workflow by hand.
  (If an earlier PR for that release was closed unmerged, the daily runs skip it instead.)
- **After the PR exists**, any failure posts a comment on the PR saying what failed and labels it
  `needs-review`. This covers the merge failing (branch rules, a required check, the branch
  changed), the merge commit not matching what was tested, the tag failing or already pointing
  elsewhere, and the release failing to start.
  - **Not merged:** review it like any held PR.
  - **Merged but not released:** fix the cause, then open the failed run and use
    *Re-run failed jobs*. `finalize` notices that the PR is merged and goes straight to
    verifying the merge commit, tagging (skipped if the tag already points at the merge commit)
    and starting the release (skipped if the version is already on PyPI or a release run for
    the tag is queued or running). A *new* run won't help, because it sees that `POB_COMMIT`
    already moved. To finish by hand instead: tag the merge commit as above, or, if the tag
    exists, run *Actions → Release → Run workflow* on the tag with `publish` ticked.
- **The release itself fails** (`release.yml`): the tag exists but nothing is on PyPI. Fix the
  cause and re-run the failed jobs of that release run. Changes to the code need a new patch
  version.

### Pausing the automation

*Actions → Update Path of Building → ⋯ → Disable workflow* (or `gh workflow disable update-pob.yml`).
Enable it again the same way. You can also run it by hand from the same page at any time.

### Rolling back a bad release

1. **Still in the `pypi` wait timer?** Cancel the waiting *Release* run. Nothing was published,
   and you are done with this step. Continue with step 3, and release a fixed version later with
   a *higher* number than the cancelled one, because its tag already exists.
2. **Already on PyPI:** **yank** the bad version (*project → Manage → Releases → Options →
   Yank*). `uv` and `pip` skip yanked versions when resolving the latest one, and the AI apps
   launch `uvx exalt-engine@latest`, so users return to the previous release the next time their
   app starts the server. Nobody needs to reinstall anything.
3. **Stop the update from coming back:** add the PoB tag to `POB_SKIP_TAGS` (or disable
   `update-pob.yml`). Otherwise a later run sees the same PoB release and applies it again.
4. **Revert** the update on `main`: `git revert <sha of "Update Path of Building PoE2 to ...">`.
   This restores the old `POB_COMMIT` and data, and also sets the version back to the one before
   the bad release.
5. **Release a fixed version by hand** as described above. Its version must be higher than the
   yanked or cancelled one: if v0.1.5 was bad, the revert sets 0.1.4, so release 0.1.6. Until you
   do, the next automatic update would compute 0.1.5 again and fail at tagging, because `v0.1.5`
   exists.

When PoB publishes a fixed release, a later run picks it up as usual (remove the old tag from
`POB_SKIP_TAGS` whenever convenient).

## Bumping LuaJIT

1. Pick a commit from the `v2.1` branch of https://github.com/LuaJIT/LuaJIT and set
   `LUAJIT_COMMIT` in `scripts/pins.env`.
2. Rebuild and test locally: `scripts/build_luajit.sh` (Windows: `scripts\build_luajit.ps1` from
   PowerShell with Visual Studio's C++ tools installed), then the full test set (`uv run pytest -m ""`) and
   `uv run exalt-engine-cli score examples/candidate-build.json`.
3. Open a PR: CI builds the new LuaJIT on all three OSes (the `vendor/` cache is keyed on
   `pins.env`). After merging, run *Release* by hand without `publish` as a dry run, then release
   as usual. The Linux build fails if the new LuaJIT needs a glibc newer than 2.17.

## Bumping build tools

- **manylinux images** (`release.yml`): `docker buildx imagetools inspect
  quay.io/pypa/manylinux2014_x86_64` (and `_aarch64`), then replace the `@sha256:` digests.
- **uv** (`release.yml`'s `UV_VERSION` and `UV_REQUIREMENT`, `update-pob.yml`'s `UV_VERSION`): take
  the version and the sha256 of the `manylinux2014_x86_64`, `manylinux2014_aarch64` and
  `manylinux_2_28_aarch64` wheels from https://pypi.org/project/uv/#files.
- **hatchling** (the build backend): `release.yml` builds with
  `--build-constraints scripts/build-constraints.txt --require-hashes`, so every build
  dependency must be listed there with its hash. After changing `[build-system] requires` in
  `pyproject.toml` (or to pick up fixes in its dependencies), regenerate the file with the
  command in its header comment and replace everything below the comment.
  `tests/test_hatch_build.py` checks that the two agree.
