"""Class and ascendancy portraits: fetched onto the user's computer, never in the repository or a release.

Every test here uses a made-up art sheet and a fake download, so nothing reaches the network.
"""

import hashlib
import io
import json
import re
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from PIL import Image

from exalt_engine import build_links, portraits, setup_clients

ROOT = Path(__file__).resolve().parent.parent
COMMIT = "0123456789abcdef0123456789abcdef01234567"


def _sheet(colours, tile=40) -> bytes:
    im = Image.new("RGBA", (tile * len(colours), tile), (0, 0, 0, 0))
    for i, colour in enumerate(colours):
        im.paste(Image.new("RGBA", (tile, tile), colour), (i * tile, 0))
    buf = io.BytesIO()
    im.save(buf, "WEBP", lossless=True)
    return buf.getvalue()


SHEETS = {
    "background-witch.webp": _sheet([(200, 0, 0, 255), (0, 200, 0, 255)]),
    "background-monk.webp": _sheet([(0, 0, 200, 255)]),
}


def _art(sheets=SHEETS, commit=COMMIT) -> dict:
    return {
        "pobCommit": commit,
        "treeVersion": "1_0",
        "sheets": {n: {"sha256": hashlib.sha256(d).hexdigest(), "bytes": len(d)} for n, d in sheets.items()},
        "portraits": [
            {"class": "Witch", "sheet": "background-witch.webp", "x": 0, "y": 0, "w": 40, "h": 40},
            {"class": "Witch", "ascendancy": "Blood Mage", "sheet": "background-witch.webp", "x": 40, "y": 0, "w": 40, "h": 40},
            {"class": "Monk", "sheet": "background-monk.webp", "x": 0, "y": 0, "w": 40, "h": 40},
        ],
    }


class FakeFetch:
    """Serves SHEETS by file name and counts what was asked for."""

    def __init__(self, sheets=SHEETS, fail=False):
        self.sheets, self.fail, self.urls = sheets, fail, []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        if self.fail:
            raise OSError("offline")
        return self.sheets[url.rsplit("/", 1)[-1]]


@pytest.fixture
def on(monkeypatch):
    monkeypatch.delenv("EXALT_PORTRAITS", raising=False)  # tests/conftest.py switches them off


@pytest.fixture
def packaged(monkeypatch, on):
    """Make the fake art what the package ships."""
    art = _art()
    monkeypatch.setattr(portraits, "_packaged_art", lambda: art)
    return art


def _pictures(base: Path) -> set[str]:
    folder = portraits.cache_dir(base)
    return {p.name for p in folder.glob("*.webp")} if folder.is_dir() else set()


ALL = {f"{stem}-{size}.webp" for stem in ("witch", "blood-mage", "monk") for size in ("lg", "sm")}


def test_update_cuts_both_sizes_from_verified_sheets_and_keeps_no_sheet(tmp_path, on):
    fetch = FakeFetch()
    result = portraits.update(tmp_path, fetch=fetch, manifest=_art())
    assert sorted(result["updated"]) == sorted(SHEETS) and not result["failed"]
    assert all(u.startswith(f"https://raw.githubusercontent.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/{COMMIT}"
                            "/src/TreeData/1_0/background-") for u in fetch.urls)
    assert _pictures(tmp_path) == ALL  # the pictures only: no sheet is saved
    assert {p.name for p in portraits.cache_dir(tmp_path).iterdir()} == ALL | {"index.json"}
    with Image.open(portraits.cache_dir(tmp_path) / "blood-mage-lg.webp") as im:
        assert im.size == (192, 192) and im.convert("RGB").getpixel((96, 96))[1] > 150  # the green tile
    with Image.open(portraits.cache_dir(tmp_path) / "witch-sm.webp") as im:
        assert im.size == (96, 96) and im.convert("RGB").getpixel((48, 48))[0] > 150  # the red tile
    assert portraits.stale_sheets(tmp_path, _art()) == []


def test_unchanged_art_is_not_downloaded_again_even_for_a_new_pob_version(tmp_path, on):
    portraits.update(tmp_path, fetch=FakeFetch(), manifest=_art())
    fetch = FakeFetch()
    # a weekly PoB update: new commit, same art fingerprints
    result = portraits.update(tmp_path, fetch=fetch, manifest=_art(commit="f" * 40))
    assert fetch.urls == [] and result == {"updated": [], "unchanged": 2, "failed": []}


def test_only_changed_or_incomplete_sheets_are_downloaded_again(tmp_path, on):
    portraits.update(tmp_path, fetch=FakeFetch(), manifest=_art())
    new_monk = {**SHEETS, "background-monk.webp": _sheet([(250, 250, 0, 255)])}
    fetch = FakeFetch(new_monk)
    assert portraits.update(tmp_path, fetch=fetch, manifest=_art(new_monk))["updated"] == ["background-monk.webp"]
    assert [u.rsplit("/", 1)[-1] for u in fetch.urls] == ["background-monk.webp"]
    (portraits.cache_dir(tmp_path) / "blood-mage-sm.webp").unlink()  # a picture went missing
    assert portraits.stale_sheets(tmp_path, _art(new_monk)) == ["background-witch.webp"]


def test_a_download_that_doesnt_match_the_fingerprint_is_refused(tmp_path, on):
    tampered = {**SHEETS, "background-witch.webp": _sheet([(1, 2, 3, 255), (4, 5, 6, 255)])}
    result = portraits.update(tmp_path, fetch=FakeFetch(tampered), manifest=_art())
    assert result["failed"] == ["background-witch.webp"] and result["updated"] == ["background-monk.webp"]
    assert not any(n.startswith(("witch", "blood-mage")) for n in _pictures(tmp_path))
    assert portraits.stale_sheets(tmp_path, _art()) == ["background-witch.webp"]  # tried again next start


def test_offline_means_initials_now_and_another_try_next_start(tmp_path, packaged):
    result = portraits.update(tmp_path, fetch=FakeFetch(fail=True))
    assert result["failed"] == sorted(SHEETS) and not result["updated"]
    assert portraits.data_uri("Witch", "Blood Mage", base=tmp_path) is None  # the card shows initials
    assert portraits.viewer_manifest(tmp_path)["classes"] == {}  # so does the viewer
    assert "tries again when it starts" in portraits.setup_message(result)
    assert portraits.update(tmp_path, fetch=FakeFetch())["updated"] == sorted(SHEETS)
    assert portraits.setup_message({"updated": [], "unchanged": 2, "failed": []}) == "Portraits: already up to date."


def test_switched_off_means_no_download_and_no_pictures(tmp_path, packaged, monkeypatch):
    portraits.update(tmp_path, fetch=FakeFetch())
    monkeypatch.setenv("EXALT_PORTRAITS", "off")
    fetch = FakeFetch()
    (portraits.cache_dir(tmp_path) / "index.json").unlink()
    assert portraits.update(tmp_path, fetch=fetch) == {"updated": [], "unchanged": 0, "failed": []}
    assert fetch.urls == []
    assert portraits.file_for("witch-lg.webp", tmp_path) is None
    assert portraits.data_uri("Witch", base=tmp_path) is None
    assert portraits.viewer_manifest(tmp_path) == {"credit": portraits.CREDIT, "allowedOrigins": [],
                                                   "classes": {}, "ascendancies": {},
                                                   "closeups": {"classes": {}, "ascendancies": {}}}
    assert portraits.ensure_in_background(tmp_path) is False
    assert "switched off" in portraits.setup_message({"updated": [], "unchanged": 0, "failed": []})
    for value in ("0", "false", "No", " OFF "):
        assert not portraits.enabled({"EXALT_PORTRAITS": value})
    assert portraits.enabled({}) and portraits.enabled({"EXALT_PORTRAITS": "on"})


def test_lookups_serve_only_our_own_pictures(tmp_path, packaged):
    portraits.update(tmp_path, fetch=FakeFetch())
    assert portraits.file_for("blood-mage-lg.webp", tmp_path) == portraits.cache_dir(tmp_path) / "blood-mage-lg.webp"
    (portraits.cache_dir(tmp_path) / "stray-lg.webp").write_bytes(b"x")
    for bad in ("stray-lg.webp", "../index.json", "index.json", "witch-xl.webp", "Witch-lg.webp", "witch-lg.webp/",
                "..%2Fwitch-lg.webp", "witch-lg.png", ""):
        assert portraits.file_for(bad, tmp_path) is None, bad
    manifest = portraits.viewer_manifest(tmp_path)
    assert manifest["classes"] == {"Witch": "portraits/witch-lg.webp", "Monk": "portraits/monk-lg.webp"}
    assert manifest["ascendancies"] == {"Blood Mage": "portraits/blood-mage-lg.webp"}
    assert manifest["closeups"] == {"classes": {"Witch": "portraits/witch-sm.webp", "Monk": "portraits/monk-sm.webp"},
                                    "ascendancies": {"Blood Mage": "portraits/blood-mage-sm.webp"}}
    urls = [u for m in (manifest, manifest["closeups"]) for group in ("classes", "ascendancies") for u in m[group].values()]
    assert all(re.fullmatch(r"portraits/[a-z0-9]+(?:-[a-z0-9]+)*-(lg|sm)\.webp", u) for u in urls)  # what portraits.js accepts
    uri = portraits.data_uri("Witch", "Blood Mage", base=tmp_path)
    assert uri.startswith("data:image/webp;base64,") and len(uri) < 20_000
    assert portraits.data_uri("Witch", "Unknown Ascendancy", base=tmp_path) == portraits.data_uri("Witch", base=tmp_path)
    assert portraits.data_uri("Nobody", base=tmp_path) is None


def test_pictures_of_removed_ascendancies_are_cleaned_up(tmp_path, on):
    portraits.update(tmp_path, fetch=FakeFetch(), manifest=_art())
    fewer = _art()
    fewer["portraits"] = [p for p in fewer["portraits"] if p.get("ascendancy") != "Blood Mage"]
    portraits.update(tmp_path, fetch=FakeFetch(), manifest=fewer)
    assert _pictures(tmp_path) == ALL - {"blood-mage-lg.webp", "blood-mage-sm.webp"}


def test_a_broken_art_file_means_no_portraits(tmp_path, on):
    good = _art()
    for broken in ({}, {"sheets": {}}, {**good, "pobCommit": "main"}, {**good, "treeVersion": "../x"},
                   {**good, "sheets": {"../evil.webp": good["sheets"]["background-witch.webp"]}},
                   {**good, "portraits": [{**good["portraits"][0], "x": -1}]},
                   {**good, "portraits": [{**good["portraits"][0], "sheet": "background-other.webp"}]}):
        fetch = FakeFetch()
        assert portraits.update(tmp_path, fetch=fetch, manifest=broken)["updated"] == []
        assert fetch.urls == []


def test_the_background_download_never_waits_and_starts_once(tmp_path, packaged, monkeypatch):
    release, started = threading.Event(), threading.Event()

    def slow(url):
        started.set()
        release.wait(10)
        return SHEETS[url.rsplit("/", 1)[-1]]

    monkeypatch.setattr(portraits, "_download", slow)
    monkeypatch.setattr(portraits, "_started", set())
    assert portraits.ensure_in_background(tmp_path) is True  # returned while the download waits
    assert started.wait(5)
    assert portraits.ensure_in_background(tmp_path) is False  # one at a time
    release.set()
    for t in threading.enumerate():
        if t.name == "exalt-portraits":
            t.join(10)
    assert _pictures(tmp_path) == ALL
    monkeypatch.setattr(portraits, "_started", set())
    assert portraits.ensure_in_background(tmp_path) is False  # nothing stale: nothing to do


def test_the_local_viewer_serves_the_pictures_this_computer_has(tmp_path, packaged, monkeypatch):
    monkeypatch.setattr(portraits, "ensure_in_background", lambda base=None: False)
    portraits.update(tmp_path, fetch=FakeFetch())
    viewer = build_links.LocalViewer(build_links.BuildStore(tmp_path))
    try:
        base = viewer.base()
        if base is None:
            pytest.skip("no local port for the viewer here")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{base}/data/portraits.json", timeout=5) as r:
            manifest = json.loads(r.read())
        assert manifest["ascendancies"] == {"Blood Mage": "portraits/blood-mage-lg.webp"}
        with opener.open(f"{base}/portraits/blood-mage-lg.webp", timeout=5) as r:
            assert r.headers["Content-Type"] == "image/webp" and r.read()[:4] == b"RIFF"
        for bad in ("stray-lg.webp", "..%2Findex.json", "index.json"):
            with pytest.raises(urllib.error.HTTPError) as err:
                opener.open(f"{base}/portraits/{bad}", timeout=5)
            assert err.value.code == 404
        monkeypatch.setenv("EXALT_PORTRAITS", "off")  # the shipped empty list again: initials
        with opener.open(f"{base}/data/portraits.json", timeout=5) as r:
            assert json.loads(r.read())["classes"] == {}
    finally:
        viewer.close()


def test_setup_downloads_the_portraits_only_when_it_really_sets_up(tmp_path):
    calls = []
    uvx = tmp_path / "bin" / "uvx"

    def no_commands(cmd):
        raise AssertionError(f"a test must not run {cmd}")

    # Cursor is a settings file inside tmp_path; nothing runs and nothing outside tmp_path changes
    ctx = setup_clients.Context(home=tmp_path, platform="linux", env={},
                                which=lambda name: str(uvx) if name == "uvx" else None,
                                run=no_commands, version=lambda: None,
                                portraits=lambda: calls.append(1) or "Portraits: already up to date.")
    out = io.StringIO()
    setup_clients.main(["--client", "cursor"], ctx=ctx, out=out)
    assert calls == [1] and "Portraits: already up to date." in out.getvalue()
    assert (tmp_path / ".cursor" / "mcp.json").is_file()
    for flags in (["--dry-run"], ["--remove"], ["--list"], ["--print-config"]):
        setup_clients.main(["--client", "cursor", *flags], ctx=ctx, out=io.StringIO())
    assert calls == [1]
    assert setup_clients.Context(home=tmp_path, platform="linux").portraits is None  # tests never download


def test_the_shipped_art_file_lists_every_class_and_ascendancy_and_no_art_is_in_the_repo():
    art = json.loads((ROOT / "src" / "exalt_engine" / "data" / "portrait_art.json").read_text(encoding="utf-8"))
    assert portraits.art(art) == art  # valid
    pins = (ROOT / "scripts" / "pins.env").read_text(encoding="utf-8")
    assert f"POB_COMMIT={art['pobCommit']}" in pins
    tree = json.loads((ROOT / "viewer" / "data" / "tree.json").read_text(encoding="utf-8"))
    names = {(c["name"], None) for c in tree["classes"]} | {
        (c["name"], a["name"]) for c in tree["classes"] for a in c["ascendancies"]}
    have = {(p["class"], p.get("ascendancy")) for p in art["portraits"]}
    assert names <= have and len(have) == len(art["portraits"])  # every one the viewer can show, once each
    assert len({portraits.key(c, a) for c, a in have}) == len(have)  # no two share a file name
    assert {p["sheet"] for p in art["portraits"]} == set(art["sheets"])
    assert all(s["bytes"] <= portraits.MAX_SHEET_BYTES for s in art["sheets"].values())
    # GGG's art never sits in the repository (or, through it, in a release)
    for folder in ("src", "viewer", "website", "scripts"):
        found = [p for p in (ROOT / folder).rglob("*") if p.suffix.lower() in {".webp", ".dds", ".zst"}]
        assert not found, found


# -- close-ups ------------------------------------------------------------------------------------


def _face_sheet() -> bytes:
    """One 100 px blue portrait with a red 'face' at x 60-80, y 20-40."""
    im = Image.new("RGBA", (100, 100), (0, 0, 200, 255))
    im.paste(Image.new("RGBA", (20, 20), (220, 0, 0, 255)), (60, 20))
    buf = io.BytesIO()
    im.save(buf, "WEBP", lossless=True)
    return buf.getvalue()


def _face_art(sheet: bytes) -> dict:
    a = _art({"background-witch.webp": sheet})
    a["portraits"] = [{"class": "Witch", "sheet": "background-witch.webp", "x": 0, "y": 0, "w": 100, "h": 100}]
    return a


def _faces(point) -> dict:
    return {"zoom": 0.3, "faceAt": 0.42, "faces": {"Witch": point} if point else {}}


def _mean(path: Path) -> tuple[float, ...]:
    with Image.open(path) as im:
        px = list(im.convert("RGB").resize((1, 1), Image.Resampling.BOX).getpixel((0, 0)))
    return tuple(float(c) for c in px)


def test_the_small_picture_is_a_close_up_at_the_face_point_and_the_large_one_the_whole_portrait(tmp_path, on):
    sheet = _face_sheet()
    a = _face_art(sheet)
    portraits.update(tmp_path, fetch=FakeFetch({"background-witch.webp": sheet}), manifest=a, faces=_faces([0.7, 0.3, 0.2]))
    red, _, blue = _mean(portraits.cache_dir(tmp_path) / "witch-sm.webp")
    assert red > 150 and blue < 60  # the face fills the close-up
    red, _, blue = _mean(portraits.cache_dir(tmp_path) / "witch-lg.webp")
    assert blue > 150 and red < 60  # the whole portrait is mostly the blue around it


def test_a_close_up_stays_inside_its_portrait_and_has_a_default(on):
    p = {"class": "Witch", "x": 100, "y": 0, "w": 100, "h": 100}
    assert portraits._close_box(p, _faces([0.0, 0.0])) == (100, 0, 130, 30)  # a corner point: clamped in
    assert portraits._close_box(p, _faces([1.0, 1.0, 0.5])) == (150, 50, 200, 100)
    for missing in (None, [0.5], [2, 0.3], [0.5, 0.3, 0.01], ["a", 0.3], [True, 0.3]):
        assert portraits.face(p, _faces(missing)) == (0.5, 0.3, 0.3, 0.42), missing  # the upper middle
    assert portraits.face(p, {"faces": {"Witch": [0.1, 0.1]}}) == (0.5, 0.3, 0.3, 0.42)  # a broken file: defaults
    assert portraits.face({"class": "Witch", "ascendancy": "Lich"}, {**_faces(None), "faces": {"Lich": [0.4, 0.2, 0.2]}}) \
        == (0.4, 0.2, 0.2, 0.42)  # by the ascendancy's name


def test_moving_a_face_point_cuts_that_sheet_again_and_older_caches_get_close_ups(tmp_path, on):
    portraits.update(tmp_path, fetch=FakeFetch(), manifest=_art(), faces=_faces([0.5, 0.3]))
    moved = {**_faces([0.5, 0.3]), "faces": {"Monk": [0.2, 0.2, 0.5]}}
    assert portraits.stale_sheets(tmp_path, _art(), moved) == ["background-monk.webp"]
    assert portraits.stale_sheets(tmp_path, _art(), _faces([0.5, 0.3])) == []
    # a cache from before close-ups recorded only each sheet's fingerprint: every sheet is cut again
    index = portraits.cache_dir(tmp_path) / "index.json"
    index.write_text(json.dumps({"sheets": {n: s["sha256"] for n, s in _art()["sheets"].items()}}))
    fetch = FakeFetch()
    assert portraits.update(tmp_path, fetch=fetch, manifest=_art())["updated"] == sorted(SHEETS)
    assert portraits.stale_sheets(tmp_path, _art()) == []


def test_the_shipped_face_points_cover_every_portrait():
    faces = json.loads((ROOT / "src" / "exalt_engine" / "data" / "portrait_faces.json").read_text(encoding="utf-8"))
    art = json.loads((ROOT / "src" / "exalt_engine" / "data" / "portrait_art.json").read_text(encoding="utf-8"))
    assert portraits._valid_faces(faces)
    names = {p.get("ascendancy") or p["class"] for p in art["portraits"]}
    # a new ascendancy gets the default crop until someone picks its point here (and this test says so)
    assert set(faces["faces"]) == names, set(faces["faces"]) ^ names
    for p in art["portraits"]:
        x, y, zoom, _ = portraits.face(p, faces)
        assert (x, y) != portraits.DEFAULT_FACE or faces["faces"][p.get("ascendancy") or p["class"]][:2] == list(
            portraits.DEFAULT_FACE), p  # every point is valid, so none fell back
        left, top, right, bottom = portraits._close_box(p, faces)
        assert p["x"] <= left < right <= p["x"] + p["w"] and p["y"] <= top < bottom <= p["y"] + p["h"]
