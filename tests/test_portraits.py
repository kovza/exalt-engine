"""Class and ascendancy portraits: fetched onto the user's computer, never in the repository or a release.

Every test here uses a made-up art sheet and a fake download, so nothing reaches the network.
"""

import hashlib
import http.server
import importlib.util
import io
import json
import os
import re
import struct
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
import zstandard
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
    assert {p.name for p in portraits.cache_dir(tmp_path).iterdir()} == ALL | {portraits.RECORD, portraits.LOCK}
    with Image.open(portraits.cache_dir(tmp_path) / "blood-mage-lg.webp") as im:
        assert im.size == (192, 192) and im.convert("RGB").getpixel((96, 96))[1] > 150  # the green tile
    with Image.open(portraits.cache_dir(tmp_path) / "witch-sm.webp") as im:
        assert im.size == (96, 96) and im.convert("RGB").getpixel((48, 48))[0] > 150  # the red tile
    assert portraits.stale_sheets(tmp_path, _art()) == []


def test_unchanged_art_is_not_downloaded_again_even_for_a_new_pob_version(tmp_path, on):
    portraits.update(tmp_path, fetch=FakeFetch(), manifest=_art())
    fetch = FakeFetch()
    # a PoB update: new commit, same art fingerprints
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
    assert "class initials until they're ready" in portraits.setup_message(tmp_path)
    assert portraits.update(tmp_path, fetch=FakeFetch())["updated"] == sorted(SHEETS)
    assert portraits.setup_message(tmp_path) == "Portraits: already up to date."


def test_switched_off_means_no_download_and_no_pictures(tmp_path, packaged, monkeypatch):
    portraits.update(tmp_path, fetch=FakeFetch())
    monkeypatch.setenv("EXALT_PORTRAITS", "off")
    fetch = FakeFetch()
    (portraits.cache_dir(tmp_path) / portraits.RECORD).unlink()
    assert portraits.update(tmp_path, fetch=fetch) == {"updated": [], "unchanged": 0, "failed": []}
    assert fetch.urls == []
    assert portraits.file_for("witch-lg.webp", tmp_path) is None
    assert portraits.data_uri("Witch", base=tmp_path) is None
    assert portraits.viewer_manifest(tmp_path) == {"credit": portraits.CREDIT, "allowedOrigins": [],
                                                   "classes": {}, "ascendancies": {},
                                                   "closeups": {"classes": {}, "ascendancies": {}}}
    assert portraits.ensure_in_background(tmp_path) is False
    assert "switched off" in portraits.setup_message(tmp_path)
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

    def slow(url, path, limit):
        started.set()
        release.wait(10)
        path.write_bytes(SHEETS[url.rsplit("/", 1)[-1]])

    monkeypatch.setattr(portraits, "_download_to", slow)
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


def test_setup_never_waits_for_the_portraits(packaged, monkeypatch, tmp_path):
    def no_download(*args, **kwargs):
        raise AssertionError("setup must not download the portraits")

    monkeypatch.setattr(portraits, "_download_to", no_download)
    monkeypatch.setattr(portraits, "update", no_download)
    monkeypatch.setattr(portraits, "data_dir", lambda: tmp_path)
    packaged["sheets"]["background-monk.webp"]["bytes"] = 49_113_869
    line = setup_clients.Context.from_system().portraits()
    assert "about 49 MB" in line and "in the background" in line and "class initials" in line
    portraits.cache_dir(tmp_path).mkdir()
    (portraits.cache_dir(tmp_path) / "witch-lg.webp").write_bytes(b"x")  # an older version's pictures
    assert "the current ones until they're ready" in portraits.setup_message(tmp_path)


def test_setup_mentions_the_portraits_only_when_it_really_sets_up(tmp_path):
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
    # "kept": scripts/export_portraits.py couldn't read the pinned PoB's art and kept the older one
    assert f"POB_COMMIT={art['pobCommit']}" in pins or art.get("kept")
    tree = json.loads((ROOT / "viewer" / "data" / "tree.json").read_text(encoding="utf-8"))
    names = {(c["name"], None) for c in tree["classes"]} | {
        (c["name"], a["name"]) for c in tree["classes"] for a in c["ascendancies"]}
    have = {(p["class"], p.get("ascendancy")) for p in art["portraits"]}
    assert len(have) == len(art["portraits"])  # each once
    assert names <= have or art.get("kept")  # every one the viewer can show
    assert len({portraits.key(c, a) for c, a in have}) == len(have)  # no two share a file name
    assert {p["sheet"] for p in art["portraits"]} == set(art["sheets"])
    for name, s in art["sheets"].items():
        assert s["bytes"] <= (portraits.MAX_ARRAY_BYTES if portraits.is_array(name) else portraits.MAX_SHEET_BYTES)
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
    (portraits.cache_dir(tmp_path) / portraits.RECORD).unlink()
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


# -- texture arrays: Path of Building 0.27.0 and later ---------------------------------------------

ARRAY = "ascendancy-background_40_40_BC7.dds.zst"
COLOURS = [(200, 0, 0, 255), (0, 200, 0, 255), (0, 0, 200, 255), (200, 200, 0, 255)]


def _bc7_block(colour) -> bytes:
    """One 4x4 block of a single colour, in BC7's mode 6 (two equal end points, every index 0)."""
    bits, at = 1 << 6, 7
    for channel in colour:
        for _ in range(2):
            bits |= (channel >> 1) << at
            at += 7
    return bits.to_bytes(16, "little")  # both end points' lowest bits are 0: even channel values are exact


def _layers(colours=COLOURS, side=40, mips=3) -> list[bytes]:
    blocks = sum(((max(1, side >> i) + 3) // 4) ** 2 for i in range(mips))
    return [_bc7_block(c) * blocks for c in colours]


def _array(layers: list[bytes], side=40, mips=3, dxgi=98) -> bytes:
    header = bytearray(portraits._bc7_header(side))
    struct.pack_into("<I", header, 28, mips)
    struct.pack_into("<5I", header, 128, dxgi, 3, 0, len(layers), 0)
    return zstandard.ZstdCompressor().compress(bytes(header) + b"".join(layers))


def _array_art(blob: bytes, layers: list[bytes], where=None, side=40) -> dict:
    where = where or {("Witch", None): 1, ("Witch", "Blood Mage"): 2, ("Monk", None): 3}  # layer 4: nobody's
    return {
        "pobCommit": COMMIT,
        "treeVersion": "1_0",
        "sheets": {ARRAY: {"sha256": hashlib.sha256(blob).hexdigest(), "bytes": len(blob), "size": side,
                           "layers": len(layers)}},
        "portraits": [{"class": c, **({"ascendancy": a} if a else {}), "sheet": ARRAY, "layer": n, "x": 0, "y": 0,
                       "w": side, "h": side, "sha256": hashlib.sha256(layers[n - 1]).hexdigest()}
                      for (c, a), n in where.items()],
    }


def test_a_texture_array_gives_each_portrait_its_own_layer(tmp_path, on):
    layers = _layers()
    blob = _array(layers)
    fetch = FakeFetch({ARRAY: blob})
    art = _array_art(blob, layers)
    assert portraits.update(tmp_path, fetch=fetch, manifest=art) == {"updated": [ARRAY], "unchanged": 0, "failed": []}
    assert fetch.urls == [portraits.SOURCE.format(commit=COMMIT, tree="1_0", sheet=ARRAY)]
    assert {p.name for p in portraits.cache_dir(tmp_path).iterdir()} == ALL | {portraits.RECORD, portraits.LOCK}
    for stem, colour in (("witch", COLOURS[0]), ("blood-mage", COLOURS[1]), ("monk", COLOURS[2])):
        for size in ("lg", "sm"):
            got = _mean(portraits.cache_dir(tmp_path) / f"{stem}-{size}.webp")
            assert all(abs(g - c) < 12 for g, c in zip(got, colour[:3], strict=True)), (stem, size, got)
    assert portraits.stale_sheets(tmp_path, art) == []


def test_a_new_array_is_downloaded_only_when_a_portrait_we_use_changed(tmp_path, on):
    layers = _layers()
    blob = _array(layers)
    portraits.update(tmp_path, fetch=FakeFetch({ARRAY: blob}), manifest=_array_art(blob, layers))
    # a new file: nobody's layer changed, one was added in front, so ours moved
    moved = _layers([(10, 10, 10, 255), *COLOURS[:3], (90, 90, 90, 255)])
    where = {("Witch", None): 2, ("Witch", "Blood Mage"): 3, ("Monk", None): 4}
    assert portraits.stale_sheets(tmp_path, _array_art(_array(moved), moved, where)) == []
    changed = _layers([*COLOURS[:2], (90, 0, 90, 255), COLOURS[3]])  # the Monk's picture is new
    assert portraits.stale_sheets(tmp_path, _array_art(_array(changed), changed)) == [ARRAY]


def test_updating_from_the_older_layout_keeps_the_old_pictures_until_the_new_ones_are_there(tmp_path, on, monkeypatch):
    portraits.update(tmp_path, fetch=FakeFetch(), manifest=_art())
    before = {n: (portraits.cache_dir(tmp_path) / n).read_bytes() for n in ALL}
    layers = _layers()
    blob = _array(layers)
    art = _array_art(blob, layers)
    left = portraits.cache_dir(tmp_path) / f"{portraits._WORK}old"  # a download cut short earlier
    left.mkdir()
    (left / "sheet").write_bytes(b"half")
    for bad in (FakeFetch(fail=True), FakeFetch({ARRAY: blob[:-5]})):
        assert portraits.update(tmp_path, fetch=bad, manifest=art)["failed"] == [ARRAY]
        assert {n: (portraits.cache_dir(tmp_path) / n).read_bytes() for n in ALL} == before
        assert portraits.stale_sheets(tmp_path, art) == [ARRAY]  # tried again next start
    assert not list(portraits.cache_dir(tmp_path).glob(f"{portraits._WORK}*"))
    assert portraits.update(tmp_path, fetch=FakeFetch({ARRAY: blob}), manifest=art)["updated"] == [ARRAY]
    assert (portraits.cache_dir(tmp_path) / "monk-lg.webp").read_bytes() != before["monk-lg.webp"]
    monkeypatch.setattr(portraits, "__version__", "0.0.9")
    assert portraits.stale_sheets(tmp_path, _art()) == []  # an older release beside this one is content too


def test_an_array_that_isnt_what_the_art_file_says_is_refused(tmp_path, on):
    layers = _layers()
    good = _array(layers)
    swapped = _array_art(good, layers)
    swapped["portraits"][0]["layer"] = 3
    cases = {
        "another layer's art": (good, swapped),
        "BC1, not BC7": (_array(layers, dxgi=71), None),
        "cut short": (_array([*layers[:3], layers[3][:-16]]), None),
        "too long": (_array([*layers[:3], layers[3] + b"x"]), None),
        "another size": (_array(_layers(side=80), side=80), None),
        "not zstd": (b"GIF89a", None),
    }
    for why, (blob, art) in cases.items():
        result = portraits.update(tmp_path, fetch=FakeFetch({ARRAY: blob}), manifest=art or _array_art(blob, layers))
        assert result["failed"] == [ARRAY] and _pictures(tmp_path) == set(), why


def test_a_broken_array_entry_means_no_portraits(on):
    layers = _layers()
    good = _array_art(_array(layers), layers)
    assert portraits.art(good) == good
    sheet, first = good["sheets"][ARRAY], good["portraits"][0]
    for broken in ({**good, "sheets": {ARRAY: {**sheet, "size": 41}}}, {**good, "sheets": {ARRAY: {**sheet, "layers": 0}}},
                   {**good, "sheets": {f"../{ARRAY}": sheet}},
                   {**good, "portraits": [{**first, "layer": 5}]}, {**good, "portraits": [{**first, "layer": True}]},
                   {**good, "portraits": [{**first, "w": 20}]}, {**good, "portraits": [{**first, "sha256": "x"}]},
                   {**good, "portraits": [{k: v for k, v in first.items() if k != "layer"}]}):
        assert portraits.art(broken) == {}


def test_two_engines_dont_both_download(tmp_path, on):
    cache = portraits.cache_dir(tmp_path)
    cache.mkdir()
    fetch = FakeFetch()
    with portraits._only_one(cache) as first:
        assert first
        assert portraits.update(tmp_path, fetch=fetch, manifest=_art()) == {"updated": [], "unchanged": 0, "failed": []}
        assert fetch.urls == []
    assert portraits.update(tmp_path, fetch=fetch, manifest=_art())["updated"] == sorted(SHEETS)


def _older_engine(base: Path, art: dict, fetch: FakeFetch) -> None:
    """What 0.1.1 does when it starts: its own record is index.json, and it knows nothing of ours."""
    cache = portraits.cache_dir(base)
    index = cache / "index.json"
    done = json.loads(index.read_text())["sheets"] if index.is_file() else {}
    for name in art["sheets"]:
        ours = [p for p in art["portraits"] if p["sheet"] == name]
        files = [f for p in ours for f in portraits._files(p)]
        if done.get(name) != portraits._cut_id(art, name) or not all((cache / f).is_file() for f in files):
            fetch(name)
            for f in files:
                (cache / f).write_bytes(b"0.1.1's " + f.encode())
            done[name] = portraits._cut_id(art, name)
            for path in cache.glob("*.webp"):  # it removes the pictures its own art doesn't have
                if path.name not in {f for p in art["portraits"] for f in portraits._files(p)}:
                    path.unlink()
    index.write_text(json.dumps({"sheets": done}))


def test_two_releases_on_one_computer_dont_take_turns_downloading(tmp_path, on, monkeypatch):
    old_layers, new_layers = _layers(), _layers([*COLOURS[:2], (90, 0, 90, 255), COLOURS[3]])
    old_blob, new_blob = _array(old_layers), _array(new_layers)  # the same file name in both releases
    old = ("0.2.0", FakeFetch({ARRAY: old_blob}), _array_art(old_blob, old_layers))
    new = ("0.10.0", FakeFetch({ARRAY: new_blob}), _array_art(new_blob, new_layers))

    def start(release):
        version, fetch, art = release
        monkeypatch.setattr(portraits, "__version__", version)
        return portraits.update(tmp_path, fetch=fetch, manifest=art)

    for release in (old, new, old, new, old):
        assert not start(release)["failed"]
    assert len(old[1].urls) == len(new[1].urls) == 1  # each once, then the older one leaves the newer one's
    monk = portraits.cache_dir(tmp_path) / "monk-lg.webp"
    assert _mean(monk)[0] > 60 and _mean(monk)[1] < 30  # the newer picture
    monk.unlink()  # the newer one's set is broken and it is gone: the older one makes its own again
    assert start(old)["updated"] == [ARRAY] and _mean(monk)[0] < 30


def _settles(base: Path, monkeypatch, *releases) -> None:
    """Start each release in turn, four times over: from the second round on, nobody downloads anything."""
    for turn in range(4):
        for version, fetch, art in releases:
            before = len(fetch.urls)
            monkeypatch.setattr(portraits, "__version__", version)
            if version == "0.1.1":
                _older_engine(base, art, fetch)
            else:
                portraits.update(base, fetch=fetch, manifest=art)
            assert turn < 2 or len(fetch.urls) == before, (version, turn)
            files = {f for p in art["portraits"] for f in portraits._files(p)}
            assert files <= _pictures(base), (version, turn)  # and each has all of its pictures


@pytest.mark.parametrize("swap", [False, True])
def test_a_dropped_ascendancy_doesnt_make_two_releases_take_turns(tmp_path, on, monkeypatch, swap):
    layers = _layers()
    blob = _array(layers)
    old = ("0.2.0", FakeFetch({ARRAY: blob}), _array_art(blob, layers))
    new = ("0.3.0", FakeFetch({ARRAY: blob}), _array_art(blob, layers, {("Witch", None): 1, ("Monk", None): 3}))
    oldest = ("0.1.1", FakeFetch({n: b"" for n in SHEETS}), _art())
    portraits.cache_dir(tmp_path / "a").mkdir(parents=True)
    portraits.cache_dir(tmp_path / "b").mkdir(parents=True)
    _settles(tmp_path / "a", monkeypatch, *((new, old) if swap else (old, new)))
    _settles(tmp_path / "b", monkeypatch, *((new, oldest) if swap else (oldest, new)))


def test_an_older_release_fills_in_what_a_newer_one_never_got(tmp_path, on, monkeypatch):
    changed = {n: _sheet([(9, 9, 9, 255), (99, 99, 99, 255)]) for n in SHEETS}
    half = FakeFetch({"background-monk.webp": changed["background-monk.webp"]})  # its other sheet fails
    monkeypatch.setattr(portraits, "__version__", "0.3.0")
    assert portraits.update(tmp_path, fetch=half, manifest=_art(changed))["failed"] == ["background-witch.webp"]
    monkeypatch.setattr(portraits, "__version__", "0.2.0")
    portraits.update(tmp_path, fetch=FakeFetch(), manifest=_art())
    assert _pictures(tmp_path) == ALL


def test_a_newer_release_notices_pictures_an_older_one_made_again(tmp_path, on, monkeypatch):
    layers = _layers()
    blob = _array(layers)
    old, new = ("0.2.0", FakeFetch(), _art()), ("0.3.0", FakeFetch({ARRAY: blob}), _array_art(blob, layers))
    _settles(tmp_path, monkeypatch, old, new)
    good = _mean(portraits.cache_dir(tmp_path) / "blood-mage-lg.webp")
    (portraits.cache_dir(tmp_path) / "blood-mage-lg.webp").unlink()
    _settles(tmp_path, monkeypatch, old, new)
    assert _mean(portraits.cache_dir(tmp_path) / "blood-mage-lg.webp") == good


def test_the_older_engine_leaves_a_newer_ones_extra_pictures_alone(tmp_path, on, monkeypatch):
    monkeypatch.setattr(portraits, "__version__", "0.3.0")
    portraits.update(tmp_path, fetch=FakeFetch(), manifest=_art())
    fewer = _art()
    fewer["portraits"] = fewer["portraits"][::2]  # no Blood Mage yet
    monkeypatch.setattr(portraits, "__version__", "0.2.0")
    fetch = FakeFetch()
    portraits.update(tmp_path, fetch=fetch, manifest=fewer)
    assert _pictures(tmp_path) == ALL and fetch.urls == []


def test_beside_0_1_1_each_engine_downloads_once_and_ours_win(tmp_path, on):
    older, newer = FakeFetch({n: b"" for n in SHEETS}), FakeFetch()
    changed = {**SHEETS, "background-monk.webp": _sheet([(250, 250, 0, 255)])}
    portraits.cache_dir(tmp_path).mkdir()
    # 0.1.1 was here first: only what changed since is downloaded, and 0.1.1 stays content
    _older_engine(tmp_path, _art(), older)
    assert len(older.urls) == 2
    newer = FakeFetch(changed)
    for _ in range(3):
        portraits.update(tmp_path, fetch=newer, manifest=_art(changed))
        _older_engine(tmp_path, _art(), older)
    assert [u.rsplit("/", 1)[-1] for u in newer.urls] == ["background-monk.webp"] and len(older.urls) == 2


def test_pictures_0_1_1_wrote_over_are_made_again(tmp_path, on):
    older, newer = FakeFetch({n: b"" for n in SHEETS}), FakeFetch()
    for _ in range(3):  # ours were first
        portraits.update(tmp_path, fetch=newer, manifest=_art())
        _older_engine(tmp_path, _art(), older)
    portraits.update(tmp_path, fetch=newer, manifest=_art())
    assert len(older.urls) == 2 and len(newer.urls) == 4  # both engines settle
    assert (portraits.cache_dir(tmp_path) / "witch-lg.webp").read_bytes()[:4] == b"RIFF"


def test_leftovers_go_even_when_the_pictures_are_up_to_date_but_only_under_the_lock(tmp_path, packaged, monkeypatch):
    portraits.update(tmp_path, fetch=FakeFetch())
    left = portraits.cache_dir(tmp_path) / f"{portraits._WORK}old"
    left.mkdir()
    (left / "sheet").write_bytes(b"x")

    @contextmanager
    def no_lock(cache):
        yield None  # a folder that can't be locked: another engine may be using it

    with monkeypatch.context() as m:
        m.setattr(portraits, "_only_one", no_lock)
        portraits.update(tmp_path, fetch=FakeFetch())
        assert left.is_dir()
        (portraits.cache_dir(tmp_path) / "monk-lg.webp").unlink()
        assert portraits.update(tmp_path, fetch=FakeFetch())["updated"] == ["background-monk.webp"]  # it still works
    monkeypatch.setattr(portraits, "_started", set())
    assert portraits.ensure_in_background(tmp_path) is True
    for thread in threading.enumerate():
        if thread.name == "exalt-portraits":
            thread.join(10)
    assert not left.exists()


def test_a_busy_file_is_tried_again(tmp_path, monkeypatch):
    real, tries = os.replace, []

    def busy_twice(new, old):
        tries.append(old)
        if len(tries) < 3:
            raise PermissionError("in use")
        real(new, old)

    monkeypatch.setattr(portraits.os, "replace", busy_twice)
    monkeypatch.setattr(portraits.time, "sleep", lambda s: None)
    portraits._write_atomic(tmp_path / "record", b"x")
    assert len(tries) == 3 and (tmp_path / "record").read_bytes() == b"x"


# -- the download itself, from a server on this computer -------------------------------------------


@pytest.fixture
def server(monkeypatch):
    """Answers each request with the next function in `answers`; `ranges` lists the Range headers it got."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.server.ranges.append(self.headers.get("Range"))
            self.server.answers.pop(0)(self)

        def log_message(self, *args):
            pass

    monkeypatch.setattr(portraits, "RETRY_WAITS_S", (0, 0))
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as s:
        s.answers, s.ranges = [], []
        s.url = f"http://127.0.0.1:{s.server_address[1]}/sheet"
        threading.Thread(target=s.serve_forever, daemon=True).start()
        yield s
        s.shutdown()


def _answer(status, body=b"", length=None):
    def send(handler):
        handler.send_response(status)
        handler.send_header("Content-Length", str(len(body) if length is None else length))
        handler.end_headers()
        handler.wfile.write(body)  # shorter than its length: the connection breaks
    return send


def test_a_broken_download_goes_on_where_it_stopped(tmp_path, server):
    server.answers = [_answer(200, b"abc", length=6), _answer(503), _answer(206, b"def")]
    portraits._download_to(server.url, tmp_path / "sheet", 100)
    assert (tmp_path / "sheet").read_bytes() == b"abcdef" and server.ranges == [None, "bytes=3-", "bytes=3-"]
    server.answers = [_answer(200, b"abc", length=6), _answer(200, b"abcdef")]  # a server without ranges
    portraits._download_to(server.url, tmp_path / "sheet", 100)
    assert (tmp_path / "sheet").read_bytes() == b"abcdef"


def test_a_connection_that_breaks_after_the_last_byte_is_a_whole_download(tmp_path, server):
    server.answers = [_answer(200, b"abc", length=6), _answer(416)]
    portraits._download_to(server.url, tmp_path / "sheet", 100)  # its fingerprint is checked by the caller
    assert (tmp_path / "sheet").read_bytes() == b"abc"
    server.answers = [_answer(416)]
    with pytest.raises(httpx.HTTPStatusError):
        portraits._download_to(server.url, tmp_path / "sheet", 100)


def test_a_download_gives_up_when_trying_again_wont_help(tmp_path, server):
    server.answers, server.ranges = [_answer(404)], []
    with pytest.raises(httpx.HTTPStatusError):
        portraits._download_to(server.url, tmp_path / "sheet", 100)
    server.answers = [_answer(200, b"x" * 101)]
    with pytest.raises(ValueError, match="too large"):
        portraits._download_to(server.url, tmp_path / "sheet", 100)
    assert len(server.ranges) == 2
    server.answers = [_answer(503)] * 3
    with pytest.raises(httpx.HTTPStatusError):
        portraits._download_to(server.url, tmp_path / "sheet", 100)
    assert len(server.ranges) == 5 and not server.answers


# -- scripts/export_portraits.py: a Path of Building update ----------------------------------------

_spec = importlib.util.spec_from_file_location("export_portraits", ROOT / "scripts" / "export_portraits.py")
export = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(export)


def _layout(where, sheet=ARRAY):
    return {"treeVersion": "1_0", "portraits": [{"class": c, **({"ascendancy": a} if a else {}), "sheet": sheet, "layer": n}
                                                for (c, a), n in where.items()]}


def _build(layout, blob, listed=None):
    blobs = {ARRAY: listed or hashlib.sha1(b"blob %d\0" % len(blob) + blob).hexdigest()}
    return export.build(layout, COMMIT, blobs, lambda url, path, limit: path.write_bytes(blob))


def test_the_export_fingerprints_each_layer_of_an_array(on):
    layers, where = _layers(), {("Monk", None): 3, ("Witch", None): 1, ("Witch", "Blood Mage"): 2}
    blob = _array(layers)
    assert _build(_layout(where), blob) == _array_art(blob, layers, where)


def test_an_unknown_layout_is_told_apart_from_a_bad_download(on):
    layers, where = _layers(), {("Witch", None): 1}
    blob = _array(layers)
    unknown = [({"treeVersion": "1_0", "unknown": "no art for Ranger"}, blob, "no art for Ranger"),
               (_layout(where, "ascendancy-background_9_9_BC7.dds.zst"), blob, "is not in Path of Building's repository"),
               (_layout(where), _array(layers, dxgi=71), "not a BC7 texture array"),
               (_layout({("Witch", None): 9}), blob, "no layer 9"),
               (_layout({("Witch", None): 1, ("Monk", None): 1}), blob, "share a layer"),
               ({"treeVersion": "1_0", "portraits": [{"sheet": ARRAY, "layer": 1}]}, blob, "without its class"),
               ({"treeVersion": "1_0", "portraits": ["Witch"]}, blob, "without its class"),
               (_layout({("Witch", None): "one"}), blob, "layer")]
    for layout, data, why in unknown:
        with pytest.raises(export.UnknownLayout, match=why):
            _build(layout, data)
    with pytest.raises(SystemExit, match="git blob"):  # not PoB's file: never passed over
        _build(_layout(where), blob, listed="0" * 40)


def test_the_reason_names_no_folder_of_the_computer_it_ran_on(on):
    name = "background-witch.webp"
    layout = _layout({("Witch", None): 1}, name)
    layout["portraits"][0].update(x=0, y=0, w=40, h=40)
    blobs = {name: hashlib.sha1(b"blob 7\0GIF89a!").hexdigest()}
    with pytest.raises(export.UnknownLayout) as exc:
        export.build(layout, COMMIT, blobs, lambda url, path, limit: path.write_bytes(b"GIF89a!"))
    assert "cannot identify image file the file" in str(exc.value) and "exalt-portraits-" not in str(exc.value)


def test_a_full_disk_isnt_taken_for_an_unknown_layout(on, monkeypatch):
    layers = _layers()

    def full(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(portraits, "cut", full)
    with pytest.raises(OSError, match="No space left"):
        _build(_layout({("Witch", None): 1}), _array(layers))


def test_an_unknown_layout_keeps_the_current_portraits_and_says_so(tmp_path, monkeypatch, capsys):
    out, summary = tmp_path / "portrait_art.json", tmp_path / "summary.md"
    out.write_text(json.dumps(_art()))
    monkeypatch.setattr(export, "OUT", out)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    kept = export.keep_current("no art\nfor Ranger")
    assert kept == {**_art(), "kept": "no art for Ranger"} and portraits.art(kept)  # still what players download
    printed = capsys.readouterr()
    assert printed.out.startswith("::warning title=Portraits kept::") and printed.out.count("\n") == 1
    assert "no art for Ranger" in printed.err and "Portraits kept" in summary.read_text()
    out.unlink()
    with pytest.raises(SystemExit, match="no current art file"):
        export.keep_current("x")


def test_every_system_reads_the_real_art(tmp_path):
    """Pillow cuts the shipped art file's real sheets here. CI downloads them on Linux, macOS and Windows."""
    folder = os.environ.get("EXALT_PORTRAIT_ART")
    if not folder:
        pytest.skip("EXALT_PORTRAIT_ART isn't set (scripts/fetch_portrait_art.py)")
    art = json.loads((ROOT / "src" / "exalt_engine" / "data" / "portrait_art.json").read_text(encoding="utf-8"))
    for name, sheet in art["sheets"].items():
        path = Path(folder) / name
        assert hashlib.sha256(path.read_bytes()).hexdigest() == sheet["sha256"]
        portraits.cut(path, name, sheet, [p for p in art["portraits"] if p["sheet"] == name], tmp_path)
    files = {f for p in art["portraits"] for f in portraits._files(p)}
    assert {p.name for p in tmp_path.iterdir()} == files
    for name in files:
        with Image.open(tmp_path / name) as im:
            lows, highs = zip(*im.convert("RGB").getextrema(), strict=True)
        assert max(highs) - min(lows) > 60, name  # a picture, not a flat square
    assert len({(tmp_path / f).read_bytes() for f in files}) == len(files) or not any(map(portraits.is_array, art["sheets"]))


def test_ci_cuts_the_real_art():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "scripts/fetch_portrait_art.py portrait-art" in ci and "EXALT_PORTRAIT_ART:" in ci
    # ci.yml may run an unreviewed Path of Building update, so it only restores the art. Another workflow,
    # which runs only for what is on main, saves it
    def saves(text):
        return re.findall(r"uses: actions/cache(?:/save)?@.*\n +with:\n +path: portrait-art\n", text)

    saver = (ROOT / ".github" / "workflows" / "portrait-art.yml").read_text(encoding="utf-8")
    assert "uses: actions/cache/restore@" in ci and not saves(ci) and len(saves(saver)) == 1
    assert "\non:\n  push:\n    branches: [main]\n\n" in saver and "ref:" not in saver
    for text in (ci, saver):  # the same key and folder in both
        assert "key=portrait-art-$(uv run " in text and "scripts/fetch_portrait_art.py --key)" in text
        assert "enableCrossOsArchive: true" in text
    assert "/portrait-art/" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
