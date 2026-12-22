"""The repository's supply-chain safeguards: Dependabot, CodeQL, dependency review and pinned actions.

There is no YAML reader among the project's packages, so these read the files as text.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GITHUB = ROOT / ".github"
WORKFLOWS = GITHUB / "workflows"


def read(path):
    return path.read_text(encoding="utf-8")


def test_every_action_is_pinned_to_a_full_commit_sha():
    uses = []
    for wf in sorted(WORKFLOWS.glob("*.y*ml")):
        for line in read(wf).splitlines():
            m = re.match(r"\s*(?:- )?uses: (\S+)(.*)$", line)
            if m:
                uses.append((wf.name, m.group(1), m.group(2)))
    assert len(uses) > 10
    for name, ref, rest in uses:
        if ref.startswith("./"):
            continue  # this repository's own reusable workflow
        assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", ref), (name, ref)
        assert re.fullmatch(r" # v\d+(\.\d+)*", rest), (name, ref, rest)  # the version, for Dependabot and readers


def test_one_action_version_across_workflows():
    seen = {}
    for wf in sorted(WORKFLOWS.glob("*.y*ml")):
        for action, sha in re.findall(r"uses: ([\w.-]+/[\w./-]+)@([0-9a-f]{40})", read(wf)):
            seen.setdefault(action, set()).add(sha)
    assert {a: s for a, s in seen.items() if len(s) > 1} == {}


def test_every_workflow_starts_read_only():
    for wf in sorted(WORKFLOWS.glob("*.y*ml")):
        text = read(wf)
        assert re.search(r"^permissions:\n  contents: read\n", text, re.M) or "permissions: {}" in text, wf.name


def test_codeql_scans_python_javascript_and_the_workflows_with_the_full_rule_set():
    text = read(WORKFLOWS / "codeql.yml")
    assert "language: [python, javascript-typescript, actions]" in text
    assert "queries: security-and-quality" in text and "build-mode: none" in text
    # the check names a ruleset can require: "Analyze (python)" and so on
    assert "name: Analyze (${{ matrix.language }})" in text
    assert "category: /language:${{ matrix.language }}" in text
    assert "fail-fast: false" in text and "persist-credentials: false" in text
    for trigger in ("  push:\n    branches: [main]", "  pull_request:", "  schedule:", "  workflow_dispatch:"):
        assert trigger in text
    # write access only where the results are uploaded, in the job
    assert text.count("security-events: write") == 1
    assert re.search(r"^    permissions:\n      contents: read\n      actions: read\n      security-events: write\n", text, re.M)


def test_dependency_review_fails_a_pull_request_on_a_high_or_critical_vulnerability():
    text = read(WORKFLOWS / "dependency-review.yml")
    assert re.search(r"^on:\n  pull_request:\n\n", text, re.M)
    assert "fail-on-severity: high" in text
    assert "write" not in text.split("\njobs:", 1)[1]  # it reads the dependency graph and nothing else


def test_code_scanning_jobs_wait_until_the_repository_is_public():
    # Uploads and the dependency graph need GitHub Code Security on a private repository.
    for name in ("codeql.yml", "dependency-review.yml"):
        assert "    if: ${{ !github.event.repository.private }}\n" in read(WORKFLOWS / name), name


def dependabot_updates():
    text = read(GITHUB / "dependabot.yml")
    assert text.count("\nversion: 2\n") == 1
    blocks = re.split(r"\n  - package-ecosystem: ", "\n" + text.split("\nupdates:\n", 1)[1])
    return {b.split("\n", 1)[0].strip(): b for b in blocks if b.strip()}


def test_dependabot_updates_the_actions_and_the_python_packages_monthly_in_one_pr_each():
    updates = dependabot_updates()
    assert sorted(updates) == ["github-actions", "uv"]
    for ecosystem, block in updates.items():
        assert "    directory: /\n" in block, ecosystem
        assert "      interval: monthly\n" in block, ecosystem
        assert re.search(r"\n    groups:\n      [\w-]+:\n        patterns: \[\"\*\"\]\n", block), ecosystem
        assert "    cooldown:\n      default-days: 7\n" in block, ecosystem
    assert (ROOT / "uv.lock").is_file()  # what the uv updates change


def test_dependabot_leaves_the_package_ranges_players_install_against_alone():
    assert "    versioning-strategy: lockfile-only\n" in dependabot_updates()["uv"]


def test_releasing_lists_the_workflows_and_the_settings_they_need():
    text = read(ROOT / "docs" / "RELEASING.md")
    for name in ("codeql.yml", "dependency-review.yml", "dependabot.yml"):
        assert f"`{name}`" in text, name
    assert "default setup" in text  # CodeQL's default setup stays off next to codeql.yml
