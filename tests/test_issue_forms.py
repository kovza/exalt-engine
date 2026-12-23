"""The issue forms (.github/ISSUE_TEMPLATE/), the label list (.github/labels.json) and scripts/make_labels.py.

There is no YAML reader among the project's packages, so these read the forms as text.
"""

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FORMS = ROOT / ".github" / "ISSUE_TEMPLATE"
LABELS = ROOT / ".github" / "labels.json"
REPO = "https://github.com/kovza/exalt-engine"

sys.path.insert(0, str(ROOT / "scripts"))
import make_labels  # noqa: E402


def labels():
    return json.loads(LABELS.read_text(encoding="utf-8"))


def form(name):
    return (FORMS / name).read_text(encoding="utf-8")


def ids(text):
    return re.findall(r"^    id: (\S+)$", text, re.M)


def test_only_the_forms_and_the_chooser():
    assert sorted(p.name for p in FORMS.glob("*.y*ml")) == ["bug_report.yml", "config.yml", "feature_request.yml"]


def test_no_blank_issues_and_security_goes_to_private_reporting():
    text = form("config.yml")
    assert "blank_issues_enabled: false" in text
    assert f"url: {REPO}/security/advisories/new" in text
    # SECURITY.md sends people to the same place
    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "**Security**" in security and "**Report a vulnerability**" in security


@pytest.mark.parametrize("name,label", [("bug_report.yml", "bug"), ("feature_request.yml", "enhancement")])
def test_each_form_adds_its_label(name, label):
    text = form(name)
    assert re.search(r"^name: \S", text, re.M) and re.search(r"^description: \S", text, re.M)
    assert f'labels: ["{label}"]' in text
    assert label in {lb["name"] for lb in labels()}
    found = ids(text)
    assert found and len(found) == len(set(found))
    assert all(re.fullmatch(r"[a-z0-9-]+", i) for i in found)


def test_the_bug_form_asks_what_contributing_asks():
    text = form("bug_report.yml")
    assert ids(text) == ["kind", "happened", "expected", "pob-code", "pob-shows", "app", "os", "version"]
    # the version is optional: when the install fails, `uvx exalt-engine --version` may not run
    for required in ("kind", "happened", "expected", "app", "os"):
        block = text.split(f"    id: {required}\n", 1)[1].split("\n  - type:", 1)[0]
        assert "required: true" in block, required
    contributing = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    for phrase in ("Copy PoB code", "uvx exalt-engine --version", "Start a build"):
        assert phrase in text and phrase in contributing, phrase
    assert "SECURITY.md" in text


def readme_apps():
    """The apps named in the README's Install headings, before "Any other ... app"."""
    install = (ROOT / "README.md").read_text(encoding="utf-8").split("\n## Install\n", 1)[1]
    install = install.split("\n### Any other ", 1)[0]
    apps = []
    for heading in re.findall(r"^### (.+)$", install, re.M):
        heading = re.sub(r" \([^)]*\)", "", heading)
        apps += [re.sub(r"^the ", "", a.strip(), flags=re.I) for a in re.split(r", | and | & ", heading)]
    return apps


def test_the_bug_form_names_every_app_the_readme_covers():
    text = form("bug_report.yml")
    apps = readme_apps()
    assert {"Claude Desktop", "Codex", "VS Code"} <= set(apps)
    for app in apps:
        assert f"        - {app}".lower() in text.lower(), app  # "ChatGPT Desktop" is the "ChatGPT desktop app"


def test_the_feature_form_points_at_planned():
    text = form("feature_request.yml")
    assert ids(text) == ["want", "why", "more"]
    assert f"{REPO}/issues?q=is%3Aissue+label%3Aplanned" in text


def test_labels_are_well_formed():
    names = [lb["name"] for lb in labels()]
    assert len(names) == len(set(names))
    for lb in labels():
        assert set(lb) == {"name", "color", "description"}
        assert 0 < len(lb["name"]) <= 50 and 0 < len(lb["description"]) <= 100  # GitHub's limits
        assert re.fullmatch(r"[0-9A-F]{6}", lb["color"]), lb
    assert {"bug", "enhancement", "planned", "question"} <= set(names)
    assert {"os: windows", "os: macos", "os: linux"} <= set(names)


def test_needs_review_matches_what_the_update_workflow_creates():
    wf = (ROOT / ".github" / "workflows" / "update-pob.yml").read_text(encoding="utf-8")
    assert "LABEL: needs-review" in wf
    (lb,) = [lb for lb in labels() if lb["name"] == "needs-review"]
    assert f'gh label create "$LABEL" --color {lb["color"]} --description "{lb["description"]}" --force' in wf


def test_make_labels_prints_and_changes_nothing_by_default(capsys, monkeypatch):
    monkeypatch.setattr(make_labels.subprocess, "run", lambda *a, **k: pytest.fail("ran a command"))
    assert make_labels.main([]) == 0
    out = capsys.readouterr().out.splitlines()
    assert len(out) == len(labels())
    assert out[0] == "gh label create bug --color D73A4A --description 'Something doesn'\"'\"'t work as it should' --force"
    assert "gh label create 'os: linux' --color 5319E7 --description 'Happens on Linux' --force" in out


def test_make_labels_apply_runs_each_command(monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(make_labels.subprocess, "run", lambda cmd, check: ran.append(cmd))
    assert make_labels.main(["--apply"]) == 0
    assert ran == make_labels.commands(labels())
    assert all(cmd[:3] == ["gh", "label", "create"] and cmd[-1] == "--force" for cmd in ran)


def test_make_labels_refuses_other_arguments(capsys):
    assert make_labels.main(["--delete"]) == 2
    assert "--apply" in capsys.readouterr().err
