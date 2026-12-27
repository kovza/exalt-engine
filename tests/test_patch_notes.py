from exalt_engine import patch_notes

LISTING = """
<div class="title">
    <a href="/forum/view-thread/111">
      1.2.3 Patch Notes
    </a></div>
<div class="title"><a href="/forum/view-thread/110">Server Maintenance</a></div>
"""

SMALL_POST = """
<table class="forumTable forumPostListTable">
<tr class="staff"><td class="content-container">
<div class="contentStart"></div>
<div class="content"><h3>1.2.3 Patch Notes</h3><br>
<ul><li>Fixed a bug with Example Skill.</li><li>Example Skill now deals 10% more damage.</li></ul>
<a href="https://example.com/more">more</a></div>
<div class="signature">sig</div></td></tr>
<tr><td class="content-container"><div class="content">a reply</div></td></tr>
</table>
"""

NEWS_POST = """
<table class="forumTable forumPostListTable">
<tr class="newsPost"><td colspan="2"><div class="content"><div class="lbox">
<h2>Content Update 9.9</h2><style>.x { color: red }</style>
<h3>Skills</h3><ul><li>Example Skill: damage increased.</li></ul>
<h3>Bugs</h3><ul><li>Fixed a crash.</li></ul>
</div></div></td></tr>
<tr><td class="content-container"><div class="content">a reply</div></td></tr>
</table>
"""


def test_parse_thread_list():
    threads = patch_notes.parse_thread_list(LISTING)
    assert [t.title for t in threads] == ["1.2.3 Patch Notes", "Server Maintenance"]
    assert threads[0].url == "https://www.pathofexile.com/forum/view-thread/111"


def test_parse_small_post():
    text, links = patch_notes.parse_first_post(SMALL_POST)
    assert "Example Skill now deals 10% more damage." in text
    assert "a reply" not in text and "sig" not in text
    assert links == ["https://example.com/more"]


def test_parse_news_post_and_filter():
    text, _ = patch_notes.parse_first_post(NEWS_POST)
    assert "color: red" not in text and "a reply" not in text
    filtered = patch_notes.filter_lines(text, "example skill")
    assert filtered.splitlines() == ["## Skills", "- Example Skill: damage increased."]


def test_get_patch_notes_uses_newest_patch_thread(monkeypatch):
    pages = {patch_notes.FORUM_URL: LISTING, "https://www.pathofexile.com/forum/view-thread/111": SMALL_POST}
    monkeypatch.setattr(patch_notes, "_fetch", lambda url: pages[url])
    r = patch_notes.get_patch_notes(query="damage")
    assert r["title"] == "1.2.3 Patch Notes"
    assert "10% more damage" in r["text"] and "Fixed a bug" not in r["text"]


def test_pick_thread_prefers_exact_version_and_patch_notes():
    T = patch_notes.PatchThread
    threads = [
        T("Content Update 1.0.0 — Full Release", "u1"),
        T("0.5.5h Restart", "u2"),
        T("0.5.5h Patch Notes", "u3"),
        T("0.5.5 Hotfix 2", "u4"),
        T("0.5.5 Patch Notes", "u5"),
    ]
    assert patch_notes._pick_thread(threads, None).url == "u1"
    assert patch_notes._pick_thread(threads, "0.5.5h").url == "u3"
    assert patch_notes._pick_thread(threads, "0.5.5").url == "u5"
    assert patch_notes._pick_thread(threads, "hotfix 2").url == "u4"
    assert patch_notes._pick_thread(threads, "9.9") is None


def test_heading_match_keeps_whole_section():
    text = "## Stormweaver\n- Node A changed.\n- Node B changed.\n## Titan\n- Other."
    assert patch_notes.filter_lines(text, "stormweaver").splitlines() == ["## Stormweaver", "- Node A changed.", "- Node B changed."]


def test_a_partial_patch_check_says_so_in_one_line(monkeypatch):
    pages = {patch_notes.FORUM_URL: LISTING, "https://www.pathofexile.com/forum/view-thread/111": SMALL_POST}
    monkeypatch.setattr(patch_notes, "_fetch", lambda url: pages[url])
    assert patch_notes.get_patch_notes()["complete"] is True
    pages["https://www.pathofexile.com/forum/view-thread/111"] = SMALL_POST.replace(
        "https://example.com/more", "https://pathofexile2.com/patch-notes")
    r = patch_notes.get_patch_notes()
    assert r["complete"] is False and r["tell_user"] == (
        "Patch check incomplete: the full notes are on pathofexile2.com, which needs a browser "
        "(https://pathofexile2.com/patch-notes).")
    pages["https://www.pathofexile.com/forum/view-thread/111"] = SMALL_POST.replace(
        "https://example.com/more", "https://pathofexile2.com.example.net/patch-notes")
    r = patch_notes.get_patch_notes()  # a lookalike address isn't passed on as the game's own site
    assert r["complete"] is True and "note" not in r and "tell_user" not in r
    pages["https://www.pathofexile.com/forum/view-thread/111"] = SMALL_POST.replace("Fixed a bug", "x" * 3000)
    r = patch_notes.get_patch_notes(max_chars=1000)
    assert r["complete"] is False and r["tell_user"].startswith("Patch check incomplete: only the first 1,000 characters")


def test_only_the_games_own_site_counts():
    for link in ("https://pathofexile2.com/news/1", "https://www.pathofexile2.com", "https://PathOfExile2.com:443/x",
                 "https://pathofexile2.com./x"):
        assert patch_notes._on_game_site(link), link
    for link in ("https://pathofexile2.com.example.net/x", "https://notpathofexile2.com",
                 "https://example.net/pathofexile2.com", "https://pathofexile2.com@example.net/",
                 "https://example.net/?to=https://pathofexile2.com", "https://[bad", "",
                 "https://example.net\\.pathofexile2.com/x", "https://example.net\\@pathofexile2.com/"):
        assert not patch_notes._on_game_site(link), link
