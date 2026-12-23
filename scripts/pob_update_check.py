"""Guard rails for automatic Path of Building updates (.github/workflows/update-pob.yml).

The commands, by the workflow job that runs them:

    # detect (runs no PoB code): pick the release to adopt, classify how it relates to
    # the current pin, and scan the upstream diff for changes that need a human.
    python scripts/pob_update_check.py select-release releases.json --soak-days 2 --skip-tags v1,v2
    python scripts/pob_update_check.py compare-status ahead
    python scripts/pob_update_check.py pr-decision prs.json --branch update-pob/SHA12 --tag v1 --event schedule
    python scripts/pob_update_check.py scan-upstream --git-dir pob.git OLD_SHA NEW_SHA --out scan.json

    # prepare (runs PoB with a read-only token): score every example build and record the
    # data counts, before and after bumping POB_COMMIT and regenerating the data.
    uv run python scripts/pob_update_check.py snapshot --out old.json

    # apply (runs no PoB code, and no code from the patch: the workflow runs a copy of this
    # file taken from the base commit, with python3 -I): bump the version, then check the
    # prepared change against the allowlist before and after applying it. Any reason fails
    # the job, so nothing is pushed.
    python scripts/pob_update_check.py bump-version
    python scripts/pob_update_check.py check-patch update.patch --out reasons.json
    python scripts/pob_update_check.py check-diff --base SHA --pob-commit SHA --version 0.1.0 0.1.1

    # finalize: decide whether the update may be merged and released without a human.
    python scripts/pob_update_check.py compare old.json new.json --tests-result success

`compare` prints a markdown summary (the update PR's body) and writes `hold=true|false`
to $GITHUB_OUTPUT when run in GitHub Actions. With --exit-code it also exits 3 on hold.
The constants below are the only place the guard rails are configured.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

# -- Guard-rail thresholds ----------------------------------------------------------
# Hold the update for review if an example build's combined DPS or life moves by more
# than this fraction, in either direction.
MAX_STAT_CHANGE = 0.25
# Hold if a data count (skills, supports, passives, uniques) drops by more than this
# fraction, or by at least MAX_COUNT_DROP_ABS entries.
MAX_COUNT_DROP_FRACTION = 0.05
MAX_COUNT_DROP_ABS = 20
# The example-build stats that are compared (keys of `exalt-engine-cli score` "stats").
WATCHED_STATS = ("combined_dps", "life")
COUNT_KINDS = ("skills", "supports", "passives", "uniques", "classes", "ascendancies")
# Only adopt a PoB release once it has been public this long (repository variable
# POB_SOAK_DAYS overrides it), so a compromised or broken release has time to be noticed.
DEFAULT_SOAK_DAYS = 2
# -----------------------------------------------------------------------------------

# -- Upstream changes that always need a human (scan-upstream) ----------------------
# Files that run outside the scoring code path or decide what gets loaded.
DANGEROUS_PATH_RE = re.compile(
    r"^(?:runtime/.*|src/HeadlessWrapper\.lua|src/Launch[^/]*\.lua|src/Update[^/]*\.lua)$")
# Binary changes can't be scanned; they are accepted only for these file types (images
# and compressed assets, none of which PoB runs, and most of which setup_pob.sh skips).
UNSCANNABLE_OK_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".ico", ".dds", ".zst")
# A bare name: not a field or method (x.load, x:load) and not part of a longer name.
_BARE = r"(?<![\w.:])"
_STRING = r"""(?:"[^"\\\n]*"|'[^'\\\n]*'|\[(?P<eq>=*)\[.*?\](?P=eq)\])"""
_LITERAL_ARG = r"(?:\s*\(\s*" + _STRING + r"\s*[,)]|\s*" + _STRING.replace("eq", "eq2") + ")"
# Only Lua files are scanned for code (spec/ is PoB's own test suite, which nothing here
# loads). Each added line is matched with string contents and comments blanked out, so
# mod text such as "Skills which require Glory" doesn't count as code.
SCANNED_CODE_RE = re.compile(r"^(?!spec/).*\.lua$")
# (label, regex) matched against the code of every added Lua line. Deliberately broad
# (`execute` also catches t.execute); a false alarm only costs a human look at the PR.
CODE_PATTERNS: tuple[tuple[str, re.Pattern], ...] = (
    ("os.execute", re.compile(r"\bexecute\b")),
    ("io.popen", re.compile(r"\bpopen\b")),
    ("ffi", re.compile(r"\bffi\b")),
    ("package.loadlib", re.compile(r"\bloadlib\b")),
    ("loadstring", re.compile(r"\bloadstring\b")),
    ("load() of a string", re.compile(_BARE + r"load\s*(?:\(|[\"']|\[=*\[)")),
    ("dofile/loadfile/require of a non-literal path",
     re.compile(_BARE + r"(?:dofile|loadfile|require)\b(?!" + _LITERAL_ARG + ")")),
    ("io.output (redirects writes to a file)", re.compile(_BARE + r"io\s*\.\s*output\b(?!\s*\(\s*\))")),
    ("os.remove/os.rename", re.compile(_BARE + r"os\s*\.\s*(?:remove|rename)\b")),
    ("package.cpath/loaders/searchers (native module loading)",
     re.compile(r"\bpackage\s*\.\s*(?:cpath|loaders|searchers)\b")),
    ("debug library (other than debug.traceback)", re.compile(_BARE + r"debug\s*\.\s*(?!traceback\b)\w")),
    ("getfenv/setfenv", re.compile(_BARE + r"[gs]etfenv\b")),
    # What the sandbox in pob_boot.lua takes away so that its wrappers can't be undone:
    # hooks and getinfo that capture the original functions as they are called (not
    # lcurl's easy:getinfo), bytecode dumps, JIT introspection and VM event callbacks.
    ("debug.sethook/getinfo", re.compile(r"(?<![\w:])(?:sethook|getinfo)\b")),
    ("string.dump (bytecode)", re.compile(r"\bdump\b")),
    ("jit.attach/jit.util/jit.profile", re.compile(_BARE + r"jit\s*\.\s*(?:attach|util|profile)\b")),
    # Changing what every string method does, or redefining what the sandbox relies on.
    ("the string metatable", re.compile(r"\bgetmetatable\s*\(\s*(?:[\"']|\[=*\[)")),
    ("an assignment to the string library", re.compile(_BARE + r"string\s*(?:\.\s*\w+|\[[^\]]*\])\s*=(?!=)")),
    # (`type = ...` alone is too common: table fields and locals named type.)
    ("a redefined Lua builtin", re.compile(
        r"(?:(?:^|;)\s*(?:_BUILTINS)\s*=\s*function\b|(?<![\w.:])_G\s*\.\s*(?:_BUILTINS)\s*=(?!=))"
        .replace("_BUILTINS", "type|tostring|tonumber|select|error|pcall|xpcall|rawget|rawset|rawequal|"
                              "getmetatable|setmetatable|next|pairs|ipairs|unpack|require"))),
)
# A string literal that is exactly one of these names is how os["execute"] or
# _G["loadstring"] would dodge the patterns above.
DANGEROUS_STRING_NAMES = frozenset({
    "execute", "popen", "ffi", "loadlib", "loadstring", "dofile", "loadfile", "getfenv", "setfenv",
    "cpath", "loaders", "searchers", "debug", "os", "io", "package", "_G",
    "sethook", "getinfo", "dump", "jit.util", "jit.profile", "attach",
})
_IO_OPEN_RE = re.compile(_BARE + r"io\s*\.\s*open\b")
_LITERAL_FILE_RE = re.compile(_BARE + r"(?:dofile|loadfile)\s*\(?\s*(?:\"([^\"\\\n]*)\"|'([^'\\\n]*)')")
# Comments and string literals on one line (an unterminated one runs to the end of the line).
_LUA_TOKEN_RE = re.compile(r"""--\[(?P<c>=*)\[.*?(?:\](?P=c)\]|$)|--.*"""
                           r"""|"(?:\\.|[^"\\])*(?:"|$)|'(?:\\.|[^'\\])*(?:'|$)"""
                           r"""|\[(?P<s>=*)\[.*?(?:\](?P=s)\]|$)""")
MAX_LISTED = 25  # findings listed per kind before "... and N more"
# -----------------------------------------------------------------------------------

# -- What an automatic update may change (check-patch, check-diff) ------------------
DATA_FILES = ("scripts/pins.env", "viewer/data/tree.json")
DATA_JSON_RE = re.compile(r"^src/exalt_engine/data/(?!ninja_snapshot\.json$)[^/]+\.json$")
# ninja_snapshot.json comes from the poe.ninja job (a person merges it), never from a PoB update, which runs
# untrusted Path of Building code
VERSION_LINES = {  # file -> the one line that holds the version
    "pyproject.toml": 'version = "{}"',
    "src/exalt_engine/__init__.py": '__version__ = "{}"',
    "uv.lock": 'version = "{}"',
    # The Claude Code plugin starts this exact version, so it moves with the package. Codex and the
    # ChatGPT desktop app read .codex-plugin/plugin.json first, so its version moves too.
    "plugins/exalt-engine/.claude-plugin/plugin.json": '  "version": "{}",',
    "plugins/exalt-engine/.codex-plugin/plugin.json": '  "version": "{}",',
    "plugins/exalt-engine/.mcp.json": '      "args": ["exalt-engine=={}", "serve", "--plugin"]',
}
PACKAGE_NAME = "exalt-engine"
# -----------------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent
POB_REPO_URL = "https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2"
TAG_RE = re.compile(r"^[A-Za-z0-9._-]+$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def code(text, limit: int = 160) -> str:
    """Render untrusted text as a markdown code span: one line, no backticks, bounded length."""
    s = str(text).encode("utf-8", "replace").decode("utf-8")
    s = " ".join(s.replace("`", "'").split())
    if len(s) > limit:
        s = s[: limit - 1] + "…"
    return f"`{s}`" if s else "``"


def _limited(items: list[str], what: str) -> list[str]:
    if len(items) <= MAX_LISTED:
        return items
    return items[:MAX_LISTED] + [f"... and {len(items) - MAX_LISTED} more {what}."]


# -- detect: which release, and is it newer? ---------------------------------------------

def parse_time(value: str) -> dt.datetime:
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    t = dt.datetime.fromisoformat(value)
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def parse_skip_tags(value: str | None) -> set[str]:
    return {t.strip() for t in (value or "").split(",") if t.strip()}


def select_release(releases: list[dict], now: dt.datetime, soak_days: float,
                   skip_tags: set[str] = frozenset()) -> tuple[dict | None, list[str]]:
    """Pick the newest published release that has soaked for `soak_days`.

    Drafts, pre-releases and tags in `skip_tags` are never adopted. Returns the release
    (a GitHub API release object) or None, plus notes about newer releases passed over.
    """
    if soak_days < 0:
        raise ValueError("soak_days must not be negative")
    soak = dt.timedelta(days=soak_days)
    candidates: list[tuple[dt.datetime, dict]] = []
    passed_over: list[tuple[dt.datetime, str]] = []
    for r in releases:
        tag, published = r.get("tag_name"), r.get("published_at")
        if r.get("draft") or r.get("prerelease") or not tag or not published:
            continue
        t = parse_time(published)
        if not TAG_RE.match(tag):
            passed_over.append((t, f"Ignoring release {code(tag)}: unexpected tag name."))
        elif tag in skip_tags:
            passed_over.append((t, f"Skipping {tag}: it is listed in the POB_SKIP_TAGS repository variable."))
        elif now - t < soak:
            ready = (t + soak).strftime("%Y-%m-%d %H:%M UTC")
            passed_over.append((t, f"Not adopting {tag} yet: published {published}, inside the "
                                   f"{soak_days:g}-day soak period (POB_SOAK_DAYS) until {ready}."))
        else:
            candidates.append((t, r))
    chosen = max(candidates, key=lambda c: c[0]) if candidates else None
    notes = [note for t, note in sorted(passed_over, key=lambda p: p[0])
             if chosen is None or t > chosen[0]]
    return (chosen[1] if chosen else None), notes


def compare_decision(status: str) -> str:
    """Map GitHub's compare status for current_pin...candidate to what detect does.

    ahead: the candidate is newer -> "update"; behind/identical: the pin already has it
    -> "up-to-date" (never move backwards); diverged: neither contains the other -> "hold".
    """
    decisions = {"ahead": "update", "behind": "up-to-date", "identical": "up-to-date", "diverged": "hold"}
    if status not in decisions:
        raise ValueError(f"unknown compare status {status!r}")
    return decisions[status]


def pr_title(tag: str) -> str:
    """The title update-pob.yml gives the PR for a PoB release."""
    return f"Update Path of Building PoE2 to {tag}"


def pr_decision(prs: list[dict], branch: str, tag: str, scheduled: bool) -> tuple[str, str]:
    """What the update PRs that already exist for a PoB release mean for this run.

    `prs` is `gh pr list --state all` output. Returns a decision and a note for the run summary:
    "open" (one is waiting for review: stop), "closed" (the newest was closed without merging,
    and this is a scheduled run: stop) or "update" (go on). A run started by hand always
    retries a closed one. A PR is for this release if it is on its branch or, in case the tag
    has moved to another commit since, has its title. PRs from forks don't count.
    """
    ours = [p for p in prs if not p["isCrossRepository"] and p["headRefName"].startswith("update-pob/")
            and (p["headRefName"] == branch or p["title"] == pr_title(tag))]
    for p in ours:
        if p["state"] == "OPEN" and p["headRefName"] == branch:
            return "open", f"An update PR for {tag} is already open and waiting for review: {p['url']}"
    newest = max(ours, key=lambda p: p["number"], default=None)
    if newest is None or newest["state"] != "CLOSED":
        return "update", ""
    if scheduled:
        return "closed", (f"{tag} skipped: PR #{newest['number']} was closed unmerged ({newest['url']}). "
                          "To try it again, run this workflow by hand.")
    return "update", (f"PR #{newest['number']} for {tag} was closed unmerged. "
                      "Trying again, because this run was started by hand.")


# -- detect: scan the upstream diff -----------------------------------------------------

def call_args(text: str, open_paren: int) -> list[str] | None:
    """Split the arguments of the call whose "(" is at text[open_paren].

    Returns None if the call doesn't close on this line.
    """
    args: list[str] = []
    cur: list[str] = []
    depth, quote, i = 0, None, open_paren + 1
    while i < len(text):
        c = text[i]
        if quote:
            cur.append(c)
            if c == "\\":
                cur.append(text[i + 1:i + 2])
                i += 1
            elif c == quote:
                quote = None
        elif c in "\"'":
            quote = c
            cur.append(c)
        elif c in "([{":
            depth += 1
            cur.append(c)
        elif c in ")]}":
            if depth == 0 and c == ")":
                args.append("".join(cur).strip())
                return [] if args == [""] else args
            depth -= 1
            cur.append(c)
        elif c == "," and depth == 0:
            args.append("".join(cur).strip())
            cur = []
        else:
            cur.append(c)
        i += 1
    return None


def lua_views(line: str) -> tuple[str, str, list[str]]:
    """Split one line of Lua into (code, nocomment, strings).

    `code` has comments and the contents of string literals replaced by spaces (the
    quotes stay); `nocomment` has only the comments blanked. Both keep the line's length,
    so positions found in one can be read in the other. `strings` are the literals'
    contents. A line inside a multi-line string or comment is read as code, which errs
    towards a false alarm.
    """
    code, nocomment, strings = list(line), list(line), []
    for m in _LUA_TOKEN_RE.finditer(line):
        tok, start, end = m.group(0), m.start(), m.end()
        if tok.startswith("--"):
            for k in range(start, end):
                code[k] = nocomment[k] = " "
            continue
        if tok[0] in "\"'":
            inner = (start + 1, end - 1 if len(tok) > 1 and tok.endswith(tok[0]) else end)
        else:
            eq = len(m.group("s") or "")
            closed = tok.endswith("]" + "=" * eq + "]") and len(tok) >= 4 + 2 * eq
            inner = (start + 2 + eq, end - 2 - eq if closed else end)
        strings.append(line[inner[0]:inner[1]])
        for k in range(*inner):
            code[k] = " "
    return "".join(code), "".join(nocomment), strings


def lua_unescape(s: str) -> str:
    """Decode the common Lua escapes (\\ddd, \\xHH, \\n, \\", ...) well enough to compare names."""
    def one(m: re.Match) -> str:
        e = m.group(1)
        if e.isdigit():
            return chr(int(e) % 256)
        if e[0] == "x":
            return chr(int(e[1:], 16))
        return {"n": "\n", "t": "\t", "r": "\r"}.get(e, e)
    return re.sub(r"\\(\d{1,3}|x[0-9a-fA-F]{2}|.)", one, s)


def io_open_writes(code: str, nocomment: str) -> bool:
    """True if the line has an io.open that may write: a mode with w, a or +, a mode that
    isn't a plain string literal, a call we can't parse, or io.open used as a value.

    `code` and `nocomment` are the views from lua_views (the mode is read from the latter).
    """
    for m in _IO_OPEN_RE.finditer(code):
        rest = code[m.end():]
        stripped = rest.lstrip()
        if not stripped.startswith("("):
            return True  # aliased (local open = io.open) or called with odd syntax
        args = call_args(nocomment, m.end() + len(rest) - len(stripped))
        if args is None:
            return True
        if len(args) < 2:
            continue  # default mode "r"
        mode = re.fullmatch(r"""\s*(?:"([^"\\]*)"|'([^'\\]*)')\s*""", args[1])
        if not mode or set(mode.group(1) or mode.group(2) or "") & set("wa+"):
            return True
    return False


def scan_line(text: str) -> list[str]:
    """Labels of the dangerous patterns found in one added line of Lua."""
    code, nocomment, strings = lua_views(text)
    found = [label for label, rx in CODE_PATTERNS if rx.search(code)]
    if io_open_writes(code, nocomment):
        found.append("io.open for writing")
    for m in _LITERAL_FILE_RE.finditer(nocomment):
        target = m.group(1) if m.group(1) is not None else m.group(2)
        if code[m.start():m.start() + 4] in ("dofi", "load") and not target.endswith(".lua"):
            found.append("dofile/loadfile of a file that isn't .lua")
    names = sorted({lua_unescape(s).strip() for s in strings} & DANGEROUS_STRING_NAMES)
    if names:
        found.append("a string naming " + "/".join(names))
    return found


def parse_raw_z(data: bytes) -> list[tuple[str, str, str, str]]:
    """Parse `git diff --raw -z --no-renames` into (old_mode, new_mode, status, path)."""
    parts = data.split(b"\0")
    out = []
    i = 0
    while i < len(parts) and parts[i]:
        meta = parts[i].decode("ascii").lstrip(":").split()
        status = meta[4][0]
        if status in "RC":
            raise ValueError("unexpected rename or copy in --no-renames output")
        out.append((meta[0], meta[1], status, parts[i + 1].decode("utf-8", "surrogateescape")))
        i += 2
    return out


def parse_numstat_z(data: bytes) -> dict[str, int | None]:
    """Parse `git diff --numstat -z --no-renames` into {path: added lines, None if binary}."""
    out: dict[str, int | None] = {}
    for rec in data.split(b"\0"):
        if not rec:
            continue
        added, _deleted, path = rec.split(b"\t", 2)
        out[path.decode("utf-8", "surrogateescape")] = None if added == b"-" else int(added)
    return out


_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def scan_patch(patch: str) -> tuple[list[tuple[str, int, str, str]], dict[str, int]]:
    """Scan the added lines of a `git diff -U0` patch (Lua files matching SCANNED_CODE_RE).

    Returns (findings, added) where findings are (path, line number, label, line) and
    added counts the added lines seen per path (checked against --numstat by the caller,
    so a parsing slip can't hide lines).
    """
    findings: list[tuple[str, int, str, str]] = []
    added: dict[str, int] = {}
    path: str | None = None
    in_hunk = False
    line_no = 0
    for raw in patch.split("\n"):
        if raw.startswith("diff --git "):
            path, in_hunk = None, False
            continue
        hunk = _HUNK_RE.match(raw)
        if hunk:
            line_no, in_hunk = int(hunk.group(1)), True
            continue
        if not in_hunk:
            if raw.startswith("+++ "):
                target = raw[4:].rstrip("\t")
                path = target[2:] if target.startswith("b/") else target
            continue
        if raw.startswith("+"):
            key = path if path is not None else "?"
            added[key] = added.get(key, 0) + 1
            text = raw[1:]
            if SCANNED_CODE_RE.match(key):
                for label in scan_line(text):
                    findings.append((key, line_no, label, text))
            line_no += 1
        elif raw.startswith(" "):
            line_no += 1
    return findings, added


def upstream_reasons(raw: list[tuple[str, str, str, str]], numstat: dict[str, int | None],
                     patch: str, new_commit: str | None = None) -> list[str]:
    """Reasons the upstream change old -> new needs a human, from git's view of the diff."""
    def where(path: str, line: int | None = None) -> str:
        if new_commit and SHA_RE.match(new_commit):
            url = f"{POB_REPO_URL}/blob/{new_commit}/{path}" + (f"#L{line}" if line else "")
            return f"[{code(path + (f':{line}' if line else ''))}]({url})"
        return code(path + (f":{line}" if line else ""))

    paths, modes, binary, unscanned = [], [], [], []
    for old_mode, new_mode, status, path in raw:
        if DANGEROUS_PATH_RE.match(path):  # (also covers binaries there, e.g. runtime/*.dll)
            paths.append(f"Upstream change touches {code(path)} ({status}): PoB's launcher, updater, "
                         "headless wrapper and runtime/ need a human look.")
        if status == "T" or {old_mode, new_mode} & {"120000", "160000"}:
            modes.append(f"Upstream change adds or changes a symlink or submodule: {code(path)} "
                         f"({old_mode} -> {new_mode}).")
    findings, added = scan_patch(patch)
    for path, count in sorted(numstat.items()):
        if count is None:
            if not path.lower().endswith(UNSCANNABLE_OK_SUFFIXES) and not DANGEROUS_PATH_RE.match(path):
                binary.append(f"Upstream change has a binary file that can't be scanned: {code(path)}.")
        elif added.get(path, 0) != count:
            unscanned.append(f"Could not scan {code(path)}: found {added.get(path, 0)} added lines, "
                             f"git counts {count}.")
    for path in sorted(set(added) - set(numstat)):
        unscanned.append(f"Could not scan {code(path)}: not in git's list of changed files.")
    code_reasons = [f"Upstream {where(path, line)} adds {label}: {code(text)}"
                    for path, line, label, text in findings]
    return (_limited(paths, "paths") + _limited(modes, "mode changes") + _limited(binary, "binary files")
            + _limited(unscanned, "files") + _limited(code_reasons, "matches"))


def _git(args: list[str], cwd: str | None = None, git_dir: str | None = None) -> bytes:
    cmd = ["git", "-c", "core.quotePath=false"]
    if git_dir:
        cmd += ["--git-dir", git_dir]
    return subprocess.run(cmd + args, cwd=cwd, check=True, capture_output=True).stdout


def scan_upstream(git_dir: str, old: str, new: str) -> list[str]:
    diff = ["diff", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color"]
    # The patch first: in a blob-less partial clone it fetches the changed blobs in one batch.
    patch = _git(diff + ["-U0", "--src-prefix=a/", "--dst-prefix=b/", old, new], git_dir=git_dir)
    raw = parse_raw_z(_git(diff + ["--raw", "-z", "--no-abbrev", old, new], git_dir=git_dir))
    numstat = parse_numstat_z(_git(diff + ["--numstat", "-z", old, new], git_dir=git_dir))
    return upstream_reasons(raw, numstat, patch.decode("utf-8", "surrogateescape"), new)


# -- apply: version bump and allowlist --------------------------------------------------

def next_patch_version(version: str) -> str:
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", version)
    if not m:
        raise ValueError(f"version {version!r} is not X.Y.Z; release this one by hand")
    return f"{m[1]}.{m[2]}.{int(m[3]) + 1}"


def replace_version_line(text: str, template: str, old: str, new: str) -> str:
    """Replace the single line template.format(old) with template.format(new)."""
    lines = text.split("\n")
    hits = [i for i, line in enumerate(lines) if line == template.format(old)]
    if len(hits) != 1:
        raise ValueError(f"expected exactly one line {template.format(old)!r}, found {len(hits)}")
    lines[hits[0]] = template.format(new)
    return "\n".join(lines)


def replace_lock_version(text: str, old: str, new: str) -> str:
    """Bump exalt-engine's own entry in uv.lock, leaving every other byte alone.

    (`uv lock` would also do this, but a uv newer than the one that wrote the lock
    rewrites the whole file, which the allowlist would then hold. The workflow runs
    `uv lock --check` afterwards to confirm the lock is still consistent.)
    """
    entry = f'name = "{PACKAGE_NAME}"\n' + VERSION_LINES["uv.lock"] + "\n"
    if text.count(entry.format(old)) != 1:
        raise ValueError(f"expected exactly one {PACKAGE_NAME} {old} entry in uv.lock")
    return text.replace(entry.format(old), entry.format(new))


def allowed_path(path: str, allow_version: bool) -> bool:
    return (path in DATA_FILES or bool(DATA_JSON_RE.match(path))
            or (allow_version and path in VERSION_LINES))


def _single_line_change(old: str, new: str) -> int | None:
    """Index of the one line that differs, or None if anything else changed."""
    o, n = old.split("\n"), new.split("\n")
    if len(o) != len(n):
        return None
    diffs = [i for i in range(len(o)) if o[i] != n[i]]
    return diffs[0] if len(diffs) == 1 else None


def pins_change_reasons(old: str, new: str, pob_commit: str) -> list[str]:
    """scripts/pins.env may differ only in its POB_COMMIT= line, which must name pob_commit."""
    if not SHA_RE.match(pob_commit):
        return [f"Expected PoB commit {code(pob_commit)} is not a full commit SHA."]
    i = _single_line_change(old, new)
    o, n = old.split("\n"), new.split("\n")
    if i is None or not re.fullmatch(r"POB_COMMIT=[0-9a-f]{40}", o[i]) or n[i] != f"POB_COMMIT={pob_commit}":
        return [f"`scripts/pins.env` may only change its `POB_COMMIT=` line, to `POB_COMMIT={pob_commit}`."]
    return []


def version_change_reasons(path: str, old: str, new: str, old_version: str, new_version: str) -> list[str]:
    """A version file may differ only in its version line (uv.lock: exalt-engine's own entry)."""
    template = VERSION_LINES[path]
    i = _single_line_change(old, new)
    o, n = old.split("\n"), new.split("\n")
    ok = i is not None and o[i] == template.format(old_version) and n[i] == template.format(new_version)
    if ok and path == "uv.lock":
        ok = i > 0 and o[i - 1] == f'name = "{PACKAGE_NAME}"'
    if ok and path == "pyproject.toml":
        tables = [line for line in o[:i] if line.startswith("[")]
        ok = bool(tables) and tables[-1].strip() == "[project]"
    if not ok:
        return [f"`{path}` may only change its version line, {old_version} -> {new_version}."]
    return []


def check_changes(entries: list[tuple[str, str, str, str]], read_old, read_new, *, pob_commit: str,
                  version: tuple[str, str] | None = None) -> list[str]:
    """Check a change (git --raw entries against the base) against the allowlist.

    read_old/read_new map a path to its text in the base and in the change. With
    `version` (old, new) the three version files must carry exactly that bump.
    """
    reasons: list[str] = []
    changed: set[str] = set()
    flagged: set[str] = set()
    for old_mode, new_mode, status, path in entries:
        if not allowed_path(path, version is not None):
            reasons.append(f"{code(path)} changed ({status}); an automatic update may only change "
                           "`scripts/pins.env`, `src/exalt_engine/data/*.json`, `viewer/data/tree.json`"
                           + (" and the version" if version else "") + ".")
            flagged.add(path)
        elif status not in ("M", "A") or (status == "A" and not DATA_JSON_RE.match(path)):
            reasons.append(f"{code(path)}: unexpected change type {code(status)}.")
            flagged.add(path)
        elif new_mode != "100644" or (status == "M" and old_mode != "100644"):
            reasons.append(f"{code(path)}: unexpected file mode {old_mode} -> {new_mode}.")
            flagged.add(path)
        else:
            changed.add(path)

    pins = "scripts/pins.env"
    if pins in changed:
        reasons += pins_change_reasons(read_old(pins), read_new(pins), pob_commit)
    elif pins not in flagged:
        reasons.append("`scripts/pins.env` was not changed, so POB_COMMIT doesn't move.")

    if version:
        for path in VERSION_LINES:
            if path in changed:
                reasons += version_change_reasons(path, read_old(path), read_new(path), *version)
            elif path not in flagged:
                reasons.append(f"`{path}` doesn't carry the version bump {version[0]} -> {version[1]}.")

    meta_path = "src/exalt_engine/data/meta.json"
    try:
        meta_commit = json.loads(read_new(meta_path)).get("pobCommit")
    except (ValueError, AttributeError, TypeError, OSError, subprocess.CalledProcessError):
        meta_commit = None
    if meta_commit != pob_commit:
        reasons.append(f"`{meta_path}` records pobCommit {code(meta_commit)}, expected {code(pob_commit)}.")
    return reasons


def patch_paths(numstat_z: bytes) -> tuple[list[str], bool]:
    """Paths in `git apply --numstat -z` output, and whether any record was a rename/copy."""
    paths: list[str] = []
    renames = False
    parts = numstat_z.split(b"\0")
    i = 0
    while i < len(parts):
        rec = parts[i]
        i += 1
        if not rec:
            continue
        fields = rec.split(b"\t", 2)
        if len(fields) == 3 and fields[2] == b"":  # rename/copy: the two paths follow
            renames = True
            paths += [p.decode("utf-8", "surrogateescape") for p in parts[i:i + 2]]
            i += 2
        elif len(fields) == 3:
            paths.append(fields[2].decode("utf-8", "surrogateescape"))
        else:
            raise ValueError(f"cannot parse git apply --numstat record {rec!r}")
    return paths, renames


def check_patch(numstat_z: bytes) -> list[str]:
    """Pre-check a prepared patch before applying it: only data paths, no renames."""
    paths, renames = patch_paths(numstat_z)
    reasons = []
    if renames:
        reasons.append("The prepared patch renames or copies files.")
    bad = [p for p in paths if not allowed_path(p, allow_version=False)]
    if bad:
        reasons.append("The prepared patch touches files outside the allowlist: "
                       + ", ".join(code(p) for p in bad[:MAX_LISTED])
                       + (f" and {len(bad) - MAX_LISTED} more" if len(bad) > MAX_LISTED else "") + ".")
    if not paths:
        reasons.append("The prepared patch is empty.")
    return reasons


def check_index(base: str, pob_commit: str, version: tuple[str, str] | None) -> list[str]:
    """check_changes for the git index of the current directory against commit `base`."""
    entries = parse_raw_z(_git(["diff", "--cached", "--raw", "-z", "--no-renames", "--no-abbrev", base]))

    def read(spec: str) -> str:
        return _git(["show", spec]).decode("utf-8", "surrogateescape")

    return check_changes(entries, lambda p: read(f"{base}:{p}"), lambda p: read(f":{p}"),
                         pob_commit=pob_commit, version=version)


# -- prepare: snapshot ------------------------------------------------------------------

def score_example(path: Path, timeout: float = 600) -> dict:
    """Score one candidate build with `exalt-engine-cli score` in a fresh process."""
    entry: dict = {"file": path.name}
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "exalt_engine.cli", "score", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {**entry, "error": f"timed out after {timeout:.0f}s"}
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-5:]
        return {**entry, "error": " | ".join(tail) or f"exit code {proc.returncode}"}
    try:
        result = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {**entry, "error": "score output was not JSON"}
    stats = result.get("stats") or {}
    return {
        **entry,
        "name": result.get("name"),
        "stats": {key: stats.get(key) for key in WATCHED_STATS},
        "warnings": sorted(set(result.get("warnings") or []) | set(result.get("pob_warnings") or [])),
    }


def snapshot(examples_dir: Path, meta_path: Path) -> dict:
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    examples = [score_example(p) for p in sorted(examples_dir.glob("*.json"))]
    return {
        "pobCommit": meta.get("pobCommit"),
        "treeVersion": meta.get("treeVersion"),
        "counts": meta.get("counts") or {},
        "examples": examples,
    }


# -- finalize: decision -----------------------------------------------------------------
# The snapshots are produced by the job that runs the new PoB, so these checks catch
# broken releases, not malicious ones (see "Threat model" in docs/RELEASING.md).

def relative_change(old: float, new: float) -> float:
    if old == new:
        return 0.0
    if old == 0:
        return float("inf")
    return abs(new - old) / abs(old)


def _number(value) -> bool:
    """A finite int or float. The snapshots come from the job that runs the new PoB, and
    Python's json accepts NaN, Infinity and 1e999, which no threshold comparison catches."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # an int too large for a float
        return False


def evaluate(old: dict, new: dict, tests: list[dict], extra_reasons: list[str] = ()) -> list[str]:
    """Return the reasons to hold the update for review; an empty list means auto-merge is OK.

    `tests` is a list of {"name": ..., "conclusion": ...}; anything but "success" holds.
    """
    reasons = list(extra_reasons)

    if not tests:
        reasons.append("No test results were found.")
    for t in tests:
        if t.get("conclusion") != "success":
            reasons.append(f"Tests did not pass: {t.get('name')} ({t.get('conclusion')}).")

    old_ex = {e["file"]: e for e in old.get("examples") or []}
    new_ex = {e["file"]: e for e in new.get("examples") or []}
    if not new_ex:
        reasons.append("No example builds were scored, so there is nothing to compare.")
    for f in sorted(set(old_ex) | set(new_ex)):
        o, n = old_ex.get(f), new_ex.get(f)
        if n is None or n.get("error"):
            reasons.append(f"{code(f)} failed to score with the new Path of Building"
                           + (f": {code(n['error'])}" if n else "."))
            continue
        if o is None or o.get("error"):
            reasons.append(f"{code(f)} has no baseline: it failed to score with the old Path of Building.")
            continue
        for stat in WATCHED_STATS:
            ov, nv = (o.get("stats") or {}).get(stat), (n.get("stats") or {}).get(stat)
            if ov is None or nv is None:
                if ov != nv:
                    reasons.append(f"{code(f)}: {stat} is missing in the {'old' if ov is None else 'new'} result.")
                continue
            if not _number(ov) or not _number(nv):
                reasons.append(f"{code(f)}: {stat} is not a finite number ({code(ov)} -> {code(nv)}).")
                continue
            change = relative_change(ov, nv)
            if change > MAX_STAT_CHANGE:
                pct = "a change from zero" if change == float("inf") else f"{change:.0%}"
                reasons.append(f"{code(f)}: {stat} changed {fmt(ov)} -> {fmt(nv)} ({pct}, limit {MAX_STAT_CHANGE:.0%}).")
        added = sorted(set(n.get("warnings") or []) - set(o.get("warnings") or []), key=str)
        for w in added:
            reasons.append(f"{code(f)}: new warning: {code(w)}")

    old_counts, new_counts = old.get("counts") or {}, new.get("counts") or {}
    for kind in COUNT_KINDS:
        oc, nc = old_counts.get(kind), new_counts.get(kind)
        if not all(isinstance(c, int) and _number(c) for c in (oc, nc)):
            reasons.append(f"Data count for {kind} is missing ({code(oc)} -> {code(nc)}).")
            continue
        drop = oc - nc
        if drop <= 0:
            continue
        if drop >= MAX_COUNT_DROP_ABS or (oc and drop / oc > MAX_COUNT_DROP_FRACTION):
            reasons.append(
                f"{kind} count dropped {oc} -> {nc} (-{drop}; limits: more than "
                f"{MAX_COUNT_DROP_FRACTION:.0%} or {MAX_COUNT_DROP_ABS}+ entries)."
            )

    if old.get("treeVersion") != new.get("treeVersion"):
        reasons.append(f"Passive tree version changed {code(old.get('treeVersion'))} -> "
                       f"{code(new.get('treeVersion'))}; new trees deserve a human look.")
    return reasons


# -- report ---------------------------------------------------------------------------

def fmt(value) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return code(value)
    if isinstance(value, float):
        return f"{value:,.2f}"
    if isinstance(value, int):
        return f"{value:,}"
    return code(value)


def _delta(ov, nv) -> str:
    if not _number(ov) or not _number(nv):
        return ""
    if ov == nv:
        return "unchanged"
    if ov == 0:
        return f"{nv - ov:+,.2f}"
    return f"{(nv - ov) / abs(ov):+.1%}"


def _ref(tag: str | None, commit: str | None) -> str:
    commit = commit if isinstance(commit, str) and SHA_RE.match(commit) else None
    short = (commit or "unknown")[:12]
    if tag and TAG_RE.match(tag):
        return f"[{tag}]({POB_REPO_URL}/releases/tag/{tag}) (`{short}`)"
    return f"[`{short}`]({POB_REPO_URL}/commit/{commit})" if commit else "unknown"


def render(old: dict, new: dict, tests: list[dict], reasons: list[str], *, old_tag: str | None = None,
           new_tag: str | None = None, run_url: str | None = None, version: str | None = None) -> str:
    oc, nc = old.get("pobCommit"), new.get("pobCommit")
    out = [
        "## Path of Building update",
        "",
        f"- **Path of Building PoE2:** {_ref(old_tag, oc)} -> {_ref(new_tag, nc)}",
    ]
    if isinstance(oc, str) and isinstance(nc, str) and SHA_RE.match(oc) and SHA_RE.match(nc):
        out.append(f"- **Upstream changes:** {POB_REPO_URL}/compare/{oc}...{nc}")
    out.append(f"- **Passive tree version:** {fmt(old.get('treeVersion'))} -> {fmt(new.get('treeVersion'))}")
    if version:
        out.append(f"- **Exalt Engine version:** this PR bumps it to `{version}`")
    if run_url:
        out.append(f"- **Workflow run:** {run_url}")
    out.append("")

    if reasons:
        out += ["### Held for review", "",
                "The guard rails tripped, so this update was **not** merged or released automatically:", ""]
        out += [f"- {r}" for r in reasons]
    else:
        out += ["### Guard rails passed", "",
                "All checks passed, so this update is merged and released automatically."]
    out.append("")

    out += ["### Game data", "", "| Kind | Old | New | Change |", "|---|---:|---:|---:|"]
    for kind in COUNT_KINDS:
        ov, nv = (old.get("counts") or {}).get(kind), (new.get("counts") or {}).get(kind)
        diff = f"{nv - ov:+,}" if isinstance(ov, int) and isinstance(nv, int) else ""
        out.append(f"| {kind} | {fmt(ov)} | {fmt(nv)} | {diff} |")
    out.append("")

    out += ["### Example builds", ""]
    old_ex = {e["file"]: e for e in old.get("examples") or []}
    new_ex = {e["file"]: e for e in new.get("examples") or []}
    if old_ex or new_ex:
        out += ["| Build | Stat | Old | New | Change |", "|---|---|---:|---:|---:|"]
        for f in sorted(set(old_ex) | set(new_ex)):
            o, n = old_ex.get(f) or {}, new_ex.get(f) or {}
            label = code(f)
            if o.get("error") or n.get("error") or not o or not n:
                out.append(f"| {label} | error | {code(o.get('error', 'ok')) if o else 'missing'} | "
                           f"{code(n.get('error', 'ok')) if n else 'missing'} | |")
                continue
            for stat in WATCHED_STATS:
                ov, nv = (o.get("stats") or {}).get(stat), (n.get("stats") or {}).get(stat)
                out.append(f"| {label} | {stat} | {fmt(ov)} | {fmt(nv)} | {_delta(ov, nv)} |")
    else:
        out.append("No example builds found in `examples/`.")
    out.append("")

    out += ["### Tests", ""]
    if tests:
        out += [f"- {'pass' if t.get('conclusion') == 'success' else 'FAIL'}: {t.get('name')} ({t.get('conclusion')})"
                for t in tests]
    else:
        out.append("- No test results found.")
    out += [
        "",
        "Tests ran inside the update workflow on Linux, macOS and Windows. This PR was opened with the "
        "workflow's GITHUB_TOKEN, so CI does not start on it by itself: close and reopen the PR (or push a "
        "commit) to run CI here.",
    ]
    if reasons:
        tag = f"v{version}" if version else "vX.Y.Z"
        out += [
            "",
            "### Before merging",
            "",
            f"This PR already bumps the version{f' to `{version}`' if version else ''} (`pyproject.toml`, "
            "`src/exalt_engine/__init__.py`, `uv.lock`). Merging it does **not** release it: after a "
            f"squash merge, tag the merge commit and push the tag (`git fetch origin && git tag {tag} "
            f"<merge commit> && git push origin {tag}`), which starts `release.yml` (see "
            "`docs/RELEASING.md`). To skip this PoB release instead, close the PR: the daily runs then leave "
            "the release alone, and only a run started by hand tries it again. To never adopt it, also add "
            "its tag to the `POB_SKIP_TAGS` repository variable.",
        ]
    return "\n".join(out) + "\n"


# -- CLI --------------------------------------------------------------------------------

def _load_tests(args) -> list[dict]:
    tests: list[dict] = []
    if args.tests_json:
        tests = json.loads(Path(args.tests_json).read_text(encoding="utf-8"))
    if args.tests_result and args.tests_result != "success":
        tests.append({"name": "test jobs (overall)", "conclusion": args.tests_result})
    elif args.tests_result == "success" and not tests:
        tests.append({"name": "test jobs (overall)", "conclusion": "success"})
    return tests


def _load_reason_files(paths: list[str]) -> list[str]:
    reasons: list[str] = []
    for p in paths:
        text = Path(p).read_text(encoding="utf-8").strip()
        data = json.loads(text) if text else []
        if not isinstance(data, list) or not all(isinstance(r, str) for r in data):
            raise SystemExit(f"{p}: expected a JSON list of strings")
        reasons += [r for r in data if r.strip()]
    return reasons


def _write_json(path: str | None, data) -> None:
    text = json.dumps(data, ensure_ascii=True)
    if path:
        Path(path).write_text(text + "\n", encoding="utf-8")
    print(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("select-release", help="pick the newest soaked PoB release from a GitHub releases list")
    p.add_argument("releases_json", help="output of GET /repos/{owner}/{repo}/releases")
    p.add_argument("--soak-days", default=str(DEFAULT_SOAK_DAYS))
    p.add_argument("--skip-tags", default="")
    p.add_argument("--now", help="ISO time to use as now (tests)")

    p = sub.add_parser("compare-status", help="map a GitHub compare status to update / up-to-date / hold")
    p.add_argument("status")

    p = sub.add_parser("pr-decision", help="whether a release's existing update PRs stop this run (JSON)")
    p.add_argument("prs_json", help="output of gh pr list --state all --json "
                                    "number,state,title,url,headRefName,isCrossRepository")
    p.add_argument("--branch", required=True)
    p.add_argument("--tag", required=True)
    p.add_argument("--event", required=True, help="the event that started the run; only `schedule` skips closed PRs")

    p = sub.add_parser("scan-upstream", help="reasons the upstream diff old..new needs a human (JSON list)")
    p.add_argument("--git-dir", required=True)
    p.add_argument("old")
    p.add_argument("new")
    p.add_argument("--out")

    p = sub.add_parser("bump-version", help="bump the patch version in pyproject.toml, __init__.py, uv.lock "
                                            "and the Claude Code plugin; prints 'old new'")
    p.add_argument("--root", default=str(ROOT))

    p = sub.add_parser("check-patch", help="pre-check the paths of a prepared patch (JSON list of reasons)")
    p.add_argument("patch")
    p.add_argument("--out")

    p = sub.add_parser("check-diff", help="check the git index against a base commit (JSON list of reasons)")
    p.add_argument("--base", required=True)
    p.add_argument("--pob-commit", required=True)
    p.add_argument("--version", nargs=2, metavar=("OLD", "NEW"))
    p.add_argument("--out")

    p = sub.add_parser("snapshot", help="score examples/*.json and record data counts")
    p.add_argument("--out", required=True)
    p.add_argument("--examples", default=str(ROOT / "examples"))
    p.add_argument("--meta", default=str(ROOT / "src" / "exalt_engine" / "data" / "meta.json"))

    p = sub.add_parser("compare", help="apply the guard rails and print a markdown summary")
    p.add_argument("old")
    p.add_argument("new")
    p.add_argument("--tests-json", help='JSON list of {"name", "conclusion"} for each test job')
    p.add_argument("--tests-result", help="overall result of the test jobs (success, failure, ...)")
    p.add_argument("--hold-reason", action="append", default=[], help="extra reason to hold (repeatable)")
    p.add_argument("--hold-reasons-json", action="append", default=[],
                   help="file with a JSON list of extra reasons to hold (repeatable)")
    p.add_argument("--old-tag")
    p.add_argument("--new-tag")
    p.add_argument("--version", help="the Exalt Engine version this update releases")
    p.add_argument("--run-url")
    p.add_argument("--summary-out", help="also write the markdown here")
    p.add_argument("--exit-code", action="store_true", help="exit 3 when the update is held")
    args = parser.parse_args(argv)

    if args.cmd == "select-release":
        try:
            soak_days = float(args.soak_days)
        except ValueError:
            raise SystemExit(f"POB_SOAK_DAYS must be a number of days, got {args.soak_days!r}")
        now = parse_time(args.now) if args.now else dt.datetime.now(dt.timezone.utc)
        releases = json.loads(Path(args.releases_json).read_text(encoding="utf-8"))
        chosen, notes = select_release(releases, now, soak_days, parse_skip_tags(args.skip_tags))
        _write_json(None, {"tag": chosen["tag_name"] if chosen else None,
                           "published_at": chosen["published_at"] if chosen else None, "notes": notes})
        return 0

    if args.cmd == "compare-status":
        try:
            print(compare_decision(args.status))
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        return 0

    if args.cmd == "pr-decision":
        prs = json.loads(Path(args.prs_json).read_text(encoding="utf-8"))
        decision, note = pr_decision(prs, args.branch, args.tag, args.event == "schedule")
        _write_json(None, {"decision": decision, "note": note})
        return 0

    if args.cmd == "scan-upstream":
        for sha in (args.old, args.new):
            if not SHA_RE.match(sha):
                raise SystemExit(f"not a full commit SHA: {sha!r}")
        _write_json(args.out, scan_upstream(args.git_dir, args.old, args.new))
        return 0

    if args.cmd == "bump-version":
        import tomllib  # Python 3.11+; only the workflow runs this command

        root = Path(args.root)
        old = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
        new = next_patch_version(old)
        updated = {}
        for key in VERSION_LINES:  # check them all before writing any
            text = (root / key).read_bytes().decode("utf-8")
            updated[key] = (replace_lock_version(text, old, new) if key == "uv.lock"
                            else replace_version_line(text, VERSION_LINES[key], old, new))
        for key, text in updated.items():
            (root / key).write_bytes(text.encode("utf-8"))
        print(old, new)
        return 0

    if args.cmd == "check-patch":
        numstat = _git(["apply", "--numstat", "-z", args.patch])
        _write_json(args.out, check_patch(numstat))
        return 0

    if args.cmd == "check-diff":
        _write_json(args.out, check_index(args.base, args.pob_commit, tuple(args.version) if args.version else None))
        return 0

    if args.cmd == "snapshot":
        snap = snapshot(Path(args.examples), Path(args.meta))
        Path(args.out).write_text(json.dumps(snap, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(snap, indent=2))
        return 0

    old = json.loads(Path(args.old).read_text(encoding="utf-8"))
    new = json.loads(Path(args.new).read_text(encoding="utf-8"))
    tests = _load_tests(args)
    extra = _load_reason_files(args.hold_reasons_json) + [r for r in args.hold_reason if r.strip()]
    reasons = evaluate(old, new, tests, extra)
    body = render(old, new, tests, reasons, old_tag=args.old_tag, new_tag=args.new_tag, run_url=args.run_url,
                  version=args.version)
    print(body)
    if args.summary_out:
        Path(args.summary_out).write_text(body, encoding="utf-8")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"hold={'true' if reasons else 'false'}\n")
    return 3 if reasons and args.exit_code else 0


if __name__ == "__main__":
    sys.exit(main())
