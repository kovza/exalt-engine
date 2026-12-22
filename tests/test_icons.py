"""Skill icons: fetched onto the user's computer, never in the repository or a release; support gem colours.

Every test here uses a made-up icon sheet (a tiny BC1 texture array, packed with zstd) and a fake
download, so nothing reaches the network.
"""

import hashlib
import importlib.util
import io
import json
import re
import shutil
import struct
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import zstandard
from PIL import Image

from exalt_engine import build_links, icons, setup_clients

ROOT = Path(__file__).resolve().parent.parent
COMMIT = "0123456789abcdef0123456789abcdef01234567"
NAME = "gem-icons_64_64_BC1.dds.zst"
RED, GREEN, BLUE = 0xF800, 0x07E0, 0x001F  # RGB565


def _dds(colours, size=8, mips=4, dxgi=71, layers=None, extra=b"") -> bytes:
    """A DDS texture array: one solid colour per layer, with its mipmaps."""
    head = bytearray(128)
    head[:4] = b"DDS "
    struct.pack_into("<7I", head, 4, 124, 0x1007 | 0x20000 | 0x80000, size, size, 0, 0, mips)
    struct.pack_into("<2I4s", head, 76, 32, 0x4, b"DX10")
    struct.pack_into("<I", head, 108, 0x1000)
    dx10 = struct.pack("<5I", dxgi, 3, 0, len(colours) if layers is None else layers, 0)
    body = b""
    for colour in colours:
        side = size
        for _ in range(mips):
            body += struct.pack("<HHI", colour, colour, 0) * max(1, (side + 3) // 4) ** 2
            side = max(1, side // 2)
    return bytes(head) + dx10 + body + extra


def _pack(dds: bytes) -> bytes:
    return zstandard.ZstdCompressor().compress(dds)


SHEET = _pack(_dds([RED, GREEN, BLUE]))


def _art(sheet=SHEET, commit=COMMIT, layers=3) -> dict:
    return {
        "pobCommit": commit,
        "sheet": {"name": NAME, "sha256": hashlib.sha256(sheet).hexdigest(), "bytes": len(sheet)},
        "size": 8,
        "layers": layers,
        "icons": {"spark": 1, "fireball": 2, "ice-nova": 3},
        "skills": {"SparkPlayer": "spark", "FireballPlayer": "fireball", "IceNovaPlayer": "ice-nova",
                   "SparkFromAnItemPlayer": "spark"},
        "names": {"Spark": "spark", "Fireball": "fireball", "Ice Nova": "ice-nova"},
    }


ALL = {"spark.webp", "fireball.webp", "ice-nova.webp"}


class FakeFetch:
    """Serves one sheet and counts what was asked for."""

    def __init__(self, sheet=SHEET, fail=False):
        self.sheet, self.fail, self.urls = sheet, fail, []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        if self.fail:
            raise OSError("offline")
        return self.sheet


@pytest.fixture
def on(monkeypatch):
    monkeypatch.delenv("EXALT_ICONS", raising=False)  # tests/conftest.py switches them off


@pytest.fixture
def packaged(monkeypatch, on):
    """Make the fake art what the package ships."""
    art = _art()
    monkeypatch.setattr(icons, "_packaged_art", lambda: art)
    return art


def _files(base: Path) -> set[str]:
    folder = icons.cache_dir(base)
    return {p.name for p in folder.iterdir()} if folder.is_dir() else set()


def _colour(path: Path) -> tuple[int, ...]:
    with Image.open(path) as im:
        return im.convert("RGB").resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))


def _near(got, want, tolerance=24) -> bool:
    return all(abs(a - b) <= tolerance for a, b in zip(got, want, strict=True))


def test_update_cuts_each_icon_from_its_layer_and_keeps_no_sheet(tmp_path, on):
    fetch = FakeFetch()
    result = icons.update(tmp_path, fetch=fetch, manifest=_art())
    assert result == {"updated": [NAME], "unchanged": 0, "failed": []}
    assert fetch.urls == [icons.SOURCE.format(commit=COMMIT, sheet=NAME)]
    assert fetch.urls[0].startswith("https://raw.githubusercontent.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/")
    assert _files(tmp_path) == ALL | {"index.json"}  # the sheet itself is never saved
    folder = icons.cache_dir(tmp_path)
    assert _near(_colour(folder / "spark.webp"), (255, 0, 0))  # layer 1
    assert _near(_colour(folder / "fireball.webp"), (0, 255, 0))  # layer 2
    assert _near(_colour(folder / "ice-nova.webp"), (0, 0, 255))  # layer 3
    with Image.open(folder / "spark.webp") as im:
        assert im.format == "WEBP" and im.size == (8, 8)


def test_unchanged_art_is_not_downloaded_again_even_for_a_new_pob_version(tmp_path, on):
    icons.update(tmp_path, fetch=FakeFetch(), manifest=_art())
    fetch = FakeFetch()
    newer = _art(commit="f" * 40)  # the same sheet at a newer PoB commit
    assert icons.update(tmp_path, fetch=fetch, manifest=newer) == {"updated": [], "unchanged": 1, "failed": []}
    assert fetch.urls == []
    (icons.cache_dir(tmp_path) / "fireball.webp").unlink()  # an icon gone missing: made again
    assert icons.update(tmp_path, fetch=fetch, manifest=newer)["updated"] == [NAME]
    changed = _pack(_dds([BLUE, GREEN, RED]))  # new art
    assert icons.update(tmp_path, fetch=FakeFetch(changed), manifest=_art(changed))["updated"] == [NAME]
    assert _near(_colour(icons.cache_dir(tmp_path) / "spark.webp"), (0, 0, 255))


def test_a_download_that_doesnt_match_the_fingerprint_is_refused(tmp_path, on):
    other = _pack(_dds([GREEN, GREEN, GREEN]))
    assert icons.update(tmp_path, fetch=FakeFetch(other), manifest=_art())["failed"] == [NAME]
    assert not any(name.endswith(".webp") for name in _files(tmp_path))


@pytest.mark.parametrize("sheet", [
    _pack(_dds([RED, GREEN])),  # fewer layers than the art file says
    _pack(_dds([RED, GREEN, BLUE], dxgi=98)),  # BC7, not BC1
    _pack(_dds([RED, GREEN, BLUE], size=16)),  # another size
    _pack(_dds([RED, GREEN, BLUE])[:-8]),  # cut short
    _pack(_dds([RED, GREEN, BLUE], extra=b"\0" * 8)),  # extra bytes
    _pack(b"not a DDS file at all, just some text"),
    b"not zstd either",
], ids=["layers", "format", "size", "short", "long", "not-dds", "not-zstd"])
def test_a_sheet_with_another_layout_is_refused(tmp_path, on, sheet):
    assert icons.update(tmp_path, fetch=FakeFetch(sheet), manifest=_art(sheet))["failed"] == [NAME]
    assert not any(name.endswith(".webp") for name in _files(tmp_path))


def test_a_sheet_that_unpacks_to_too_much_is_refused_before_it_is_all_unpacked(tmp_path, on, monkeypatch):
    monkeypatch.setattr(icons, "MAX_UNPACKED_BYTES", 300)  # the fake sheet unpacks to 148 + 3 x 56 bytes
    assert icons.update(tmp_path, fetch=FakeFetch(), manifest=_art())["failed"] == [NAME]
    bomb = _pack(b"\0" * 2_000_000)  # tiny packed, big unpacked
    with pytest.raises(ValueError, match="unpacks to more"):
        icons._unpack(bomb)


def test_offline_means_dots_now_and_another_try_next_start(tmp_path, packaged):
    assert icons.update(tmp_path, fetch=FakeFetch(fail=True))["failed"] == [NAME]
    assert icons.stale(tmp_path) is True
    assert icons.viewer_manifest(tmp_path)["skills"] == {}
    assert "couldn't download" in icons.setup_message({"updated": [], "unchanged": 0, "failed": [NAME]})
    assert icons.update(tmp_path, fetch=FakeFetch())["updated"] == [NAME]
    assert icons.stale(tmp_path) is False
    assert icons.setup_message({"updated": [NAME], "unchanged": 0, "failed": []}).startswith("Skill icons: downloaded")


def test_switched_off_means_no_download_and_no_icons_but_the_support_colours_stay(tmp_path, packaged, monkeypatch):
    icons.update(tmp_path, fetch=FakeFetch())
    monkeypatch.setenv("EXALT_ICONS", "off")
    fetch = FakeFetch()
    (icons.cache_dir(tmp_path) / "index.json").unlink()
    assert icons.update(tmp_path, fetch=fetch) == {"updated": [], "unchanged": 0, "failed": []}
    assert fetch.urls == []
    assert icons.file_for("spark.webp", tmp_path) is None
    assert icons.data_uri("Spark", base=tmp_path) is None
    manifest = icons.viewer_manifest(tmp_path)
    assert manifest["skills"] == {} and manifest["names"] == {}
    assert manifest["supports"] and manifest["supportIds"]  # game data, not art
    assert icons.ensure_in_background(tmp_path) is False
    assert "switched off" in icons.setup_message({"updated": [], "unchanged": 0, "failed": []})
    for value in ("0", "false", "No", " OFF "):
        assert not icons.enabled({"EXALT_ICONS": value})
    assert icons.enabled({}) and icons.enabled({"EXALT_ICONS": "on"}) and icons.enabled({"EXALT_PORTRAITS": "off"})


def test_lookups_serve_only_our_own_icons(tmp_path, packaged):
    icons.update(tmp_path, fetch=FakeFetch())
    assert icons.file_for("ice-nova.webp", tmp_path) == icons.cache_dir(tmp_path) / "ice-nova.webp"
    (icons.cache_dir(tmp_path) / "stray.webp").write_bytes(b"x")
    for bad in ("stray.webp", "../index.json", "index.json", "Spark.webp", "spark.webp/", "..%2Fspark.webp",
                "spark.png", "spark", ".webp", ""):
        assert icons.file_for(bad, tmp_path) is None, bad
    manifest = icons.viewer_manifest(tmp_path)
    assert manifest["skills"] == {"FireballPlayer": "icons/fireball.webp", "IceNovaPlayer": "icons/ice-nova.webp",
                                  "SparkFromAnItemPlayer": "icons/spark.webp", "SparkPlayer": "icons/spark.webp"}
    assert manifest["names"] == {"Fireball": "icons/fireball.webp", "Ice Nova": "icons/ice-nova.webp",
                                 "Spark": "icons/spark.webp"}
    urls = [*manifest["skills"].values(), *manifest["names"].values()]
    assert all(re.fullmatch(r"icons/[a-z0-9]+(?:-[a-z0-9]+)*\.webp", u) for u in urls)  # what icons.js accepts
    assert manifest["credit"] == icons.CREDIT
    assert icons.stem_for(skill_id="SparkFromAnItemPlayer") == "spark"
    assert icons.stem_for("ice  NOVA") == "ice-nova" and icons.stem_for("Nothing") is None and icons.stem_for("") is None
    uri = icons.data_uri("Ice Nova", base=tmp_path)
    assert uri.startswith("data:image/webp;base64,") and len(uri) < 20_000  # what the card accepts
    assert icons.data_uri("Nothing", base=tmp_path) is None and icons.data_uri(None, base=tmp_path) is None
    (icons.cache_dir(tmp_path) / "ice-nova.webp").write_bytes(b"x" * (icons.MAX_CARD_ICON_BYTES + 1))
    assert icons.data_uri("Ice Nova", base=tmp_path) is None  # too big for the card: its name alone


def test_icons_the_art_no_longer_lists_are_cleaned_up(tmp_path, on):
    icons.update(tmp_path, fetch=FakeFetch(), manifest=_art())
    fewer = _art()
    del fewer["icons"]["ice-nova"]
    del fewer["skills"]["IceNovaPlayer"], fewer["names"]["Ice Nova"]
    icons.update(tmp_path, fetch=FakeFetch(), manifest=fewer)
    assert _files(tmp_path) == ALL - {"ice-nova.webp"} | {"index.json"}


def test_a_broken_art_file_means_no_icons(tmp_path, on):
    good = _art()
    for broken in ({}, {**good, "pobCommit": "main"}, {**good, "sheet": {**good["sheet"], "name": "../evil.dds.zst"}},
                   {**good, "sheet": {**good["sheet"], "sha256": "x"}}, {**good, "size": 6}, {**good, "layers": 0},
                   {**good, "icons": {"spark": 4}}, {**good, "icons": {"../spark": 1}}, {**good, "icons": {"spark": True}},
                   {**good, "skills": {"SparkPlayer": "missing"}}, {**good, "names": {"": "spark"}}):
        fetch = FakeFetch()
        assert icons.update(tmp_path, fetch=fetch, manifest=broken)["updated"] == []
        assert fetch.urls == []


def test_the_background_download_never_waits_and_starts_once(tmp_path, packaged, monkeypatch):
    release, started = threading.Event(), threading.Event()

    def slow(url):
        started.set()
        release.wait(10)
        return SHEET

    monkeypatch.setattr(icons.portraits, "_download", slow)
    monkeypatch.setattr(icons, "_started", set())
    assert icons.ensure_in_background(tmp_path) is True  # returned while the download waits
    assert started.wait(5)
    assert icons.ensure_in_background(tmp_path) is False  # one at a time
    release.set()
    for t in threading.enumerate():
        if t.name == "exalt-icons":
            t.join(10)
    assert _files(tmp_path) == ALL | {"index.json"}
    monkeypatch.setattr(icons, "_started", set())
    assert icons.ensure_in_background(tmp_path) is False  # nothing stale: nothing to do


def test_the_local_viewer_serves_the_icons_this_computer_has(tmp_path, packaged, monkeypatch):
    monkeypatch.setattr(icons, "ensure_in_background", lambda base=None: False)
    icons.update(tmp_path, fetch=FakeFetch())
    viewer = build_links.LocalViewer(build_links.BuildStore(tmp_path))
    try:
        base = viewer.base()
        if base is None:
            pytest.skip("no local port for the viewer here")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"{base}/data/icons.json", timeout=5) as r:
            manifest = json.loads(r.read())
        assert manifest["names"]["Spark"] == "icons/spark.webp" and manifest["supports"]
        with opener.open(f"{base}/icons/spark.webp", timeout=5) as r:
            assert r.headers["Content-Type"] == "image/webp" and r.read()[:4] == b"RIFF"
        for bad in ("stray.webp", "..%2Findex.json", "index.json"):
            with pytest.raises(urllib.error.HTTPError) as err:
                opener.open(f"{base}/icons/{bad}", timeout=5)
            assert err.value.code == 404
        monkeypatch.setenv("EXALT_ICONS", "off")  # dots again, the colours stay
        with opener.open(f"{base}/data/icons.json", timeout=5) as r:
            manifest = json.loads(r.read())
        assert manifest["names"] == {} and manifest["supports"]
    finally:
        viewer.close()


def test_setup_downloads_the_icons_only_when_it_really_sets_up(tmp_path):
    calls = []
    uvx = tmp_path / "bin" / "uvx"

    def no_commands(cmd):
        raise AssertionError(f"a test must not run {cmd}")

    ctx = setup_clients.Context(home=tmp_path, platform="linux", env={},
                                which=lambda name: str(uvx) if name == "uvx" else None,
                                run=no_commands, version=lambda: None,
                                icons=lambda: calls.append(1) or "Skill icons: already up to date.")
    out = io.StringIO()
    setup_clients.main(["--client", "cursor"], ctx=ctx, out=out)
    assert calls == [1] and "Skill icons: already up to date." in out.getvalue()
    for flags in (["--dry-run"], ["--remove"], ["--list"], ["--print-config"]):
        setup_clients.main(["--client", "cursor", *flags], ctx=ctx, out=io.StringIO())
    assert calls == [1]
    assert setup_clients.Context(home=tmp_path, platform="linux").icons is None  # tests never download
    assert setup_clients.Context.from_system().icons is setup_clients._fetch_icons


def test_the_shipped_art_file_names_the_gems_and_holds_no_art():
    art = json.loads(icons.ART_FILE.read_text(encoding="utf-8"))
    assert icons.art(art) == art  # valid
    assert f"POB_COMMIT={art['pobCommit']}" in (ROOT / "scripts" / "pins.env").read_text(encoding="utf-8")
    assert art["sheet"]["name"] == NAME and art["size"] == 64 and art["sheet"]["bytes"] <= icons.MAX_SHEET_BYTES
    gems = {g["name"]: g["skillId"] for g in json.loads((icons.DATA / "skills.json").read_text(encoding="utf-8"))}
    assert set(art["names"]) <= set(gems)  # only real gems, each by the same icon as its skill id
    assert all(art["skills"].get(gems[name]) == stem for name, stem in art["names"].items())
    assert len(art["names"]) >= 0.95 * len(gems)  # nearly every gem has one (all of them at the time of writing)
    assert set(art["skills"].values()) <= set(art["icons"]) and len(set(art["icons"].values())) == len(art["icons"])
    # (release wheels carry Path of Building's files as text only: tests/test_hatch_build.py)


def test_support_colours_come_from_the_game_data_and_the_public_site_has_them_without_icons(tmp_path):
    colours = icons.support_colours()
    rows = json.loads(icons.SUPPORTS_FILE.read_text(encoding="utf-8"))
    coloured = [r for r in rows if r.get("color") in icons.COLOURS]
    assert len(coloured) >= 0.9 * len(rows) and set(colours["supports"].values()) == set(icons.COLOURS)
    for r in coloured:
        assert colours["supports"][r["name"].lower()] == r["color"] and colours["supportIds"][r["skillId"]] == r["color"]
    spec = importlib.util.spec_from_file_location("build_site_icons_test", ROOT / "scripts" / "build_site.py")
    site = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(site)
    assert site.support_colours() == colours  # the site's copy of the rule (it runs without the package)
    site.build(tmp_path / "_site")
    public = json.loads((tmp_path / "_site" / "data" / "icons.json").read_text(encoding="utf-8"))
    assert public["skills"] == {} and public["names"] == {}  # never the art
    assert public["supports"] == colours["supports"] and public["supportIds"] == colours["supportIds"]
    shipped = json.loads((ROOT / "viewer" / "data" / "icons.json").read_text(encoding="utf-8"))
    assert all(shipped[k] == {} for k in ("skills", "names", "supports", "supportIds"))
    # even if icons were written into the viewer's copy by mistake, the site never lists them
    viewer = tmp_path / "viewer"
    shutil.copytree(ROOT / "viewer", viewer, ignore=shutil.ignore_patterns("tests"))
    (viewer / "data" / "icons.json").write_text(json.dumps({**shipped, "skills": {"SparkPlayer": "icons/spark.webp"},
                                                           "names": {"Spark": "icons/spark.webp"}}), encoding="utf-8")
    site.build(tmp_path / "_site2", viewer=viewer)
    public = json.loads((tmp_path / "_site2" / "data" / "icons.json").read_text(encoding="utf-8"))
    assert public["skills"] == {} and public["names"] == {} and public["supports"] == colours["supports"]
