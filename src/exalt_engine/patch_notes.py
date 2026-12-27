"""Fetch official Path of Exile 2 patch notes from the pathofexile.com forum.

Read-only, public pages, cached in memory. Used so the AI can look for recent
buffs and nerfs before theorycrafting.
"""

from __future__ import annotations

import html
import re
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urlsplit

import httpx

FORUM_URL = "https://www.pathofexile.com/forum/view-forum/2212"  # PoE2 patch notes
BASE_URL = "https://www.pathofexile.com"
GAME_SITE = "pathofexile2.com"  # big updates put their full notes here
USER_AGENT = "exalt-engine/0.1 (open-source PoE2 theorycrafting tool)"
CACHE_SECONDS = 30 * 60
MAX_PAGE_BYTES = 5 * 1024 * 1024

_cache: dict[str, tuple[float, str]] = {}


@dataclass
class PatchThread:
    title: str
    url: str


def _fetch(url: str) -> str:
    hit = _cache.get(url)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1]
    with httpx.Client(timeout=20, headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        resp = client.get(url)
        resp.raise_for_status()
        if len(resp.content) > MAX_PAGE_BYTES:
            raise ValueError("page too large")
        text = resp.text
    _cache[url] = (time.time(), text)
    return text


def parse_thread_list(page: str) -> list[PatchThread]:
    threads = []
    for m in re.finditer(r'<div class="title">\s*<a href="(/forum/view-thread/\d+)"[^>]*>(.*?)</a>', page, re.S):
        title = html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        threads.append(PatchThread(title=title, url=BASE_URL + m.group(1)))
    return threads


class _FirstPostText(HTMLParser):
    """Collect readable text from the first post's <div class="content"> in a forum thread.

    Small patches put the post in <td class="content-container">; big content updates
    use a <tr class="newsPost"> row. Both live inside <table class="forumPostListTable">.
    """

    BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "tr", "ul", "ol"}
    SKIP = {"style", "script"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_table = False
        self.depth = 0  # div depth inside the content div; 0 = not inside
        self.skip = 0
        self.done = False
        self.parts: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag, attrs):
        if self.done:
            return
        attr = dict(attrs)
        classes = (attr.get("class") or "").split()
        if tag == "table" and "forumPostListTable" in classes:
            self.in_table = True
            return
        if tag == "div" and self.in_table and self.depth == 0 and "content" in classes:
            self.depth = 1
            return
        if not self.depth:
            return
        if tag in self.SKIP:
            self.skip += 1
        href = attr.get("href") if tag == "a" else None
        if href and href.startswith("https://"):
            self.links.append(href)
        if tag == "div":
            self.depth += 1
        if tag == "li":
            self.parts.append("\n- ")
        elif tag in ("h1", "h2", "h3", "h4", "h5"):
            self.parts.append("\n\n## ")
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.done or not self.depth:
            return
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag == "div":
            self.depth -= 1
            if self.depth == 0:
                self.done = True
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self.depth and not self.done and not self.skip:
            self.parts.append(data)


def parse_first_post(page: str) -> tuple[str, list[str]]:
    """Return (readable text, absolute links) of the first post in a forum thread."""
    parser = _FirstPostText()
    parser.feed(page)
    text = "".join(parser.parts)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip(), list(dict.fromkeys(parser.links))


def filter_lines(text: str, query: str) -> str:
    """Keep lines that mention every query word, each preceded by its nearest heading.

    If a heading itself matches (e.g. a "Stormweaver" section), its whole section is kept.
    """
    words = [w.lower() for w in query.split() if w.strip()]
    if not words:
        return text
    out: list[str] = []
    heading = None
    heading_matches = False
    last_heading_written = None
    for line in text.splitlines():
        if line.startswith("## "):
            heading = line
            heading_matches = all(w in line.lower() for w in words)
            continue
        if not line.strip():
            continue
        if heading_matches or all(w in line.lower() for w in words):
            if heading and heading != last_heading_written:
                out.append(heading)
                last_heading_written = heading
            out.append(line)
    return "\n".join(out)


_PATCH_TITLE = re.compile(r"patch notes|content update", re.I)


def _pick_thread(threads: list[PatchThread], version: str | None) -> PatchThread | None:
    """Newest patch-notes thread, or the best match for a version ("0.5.5" must not pick "0.5.5h Restart")."""
    if not version:
        return next((t for t in threads if _PATCH_TITLE.search(t.title)), threads[0] if threads else None)
    exact = re.compile(r"(?<![\w.])" + re.escape(version.strip()) + r"(?![\w.])", re.I)
    best, best_rank = None, None
    for t in threads:  # newest first; keep the first thread of the best rank
        is_patch = bool(_PATCH_TITLE.search(t.title))
        if exact.search(t.title):
            rank = 0 if is_patch else 1
        elif version.strip().lower() in t.title.lower():
            rank = 2 if is_patch else 3
        else:
            continue
        if best_rank is None or rank < best_rank:
            best, best_rank = t, rank
    return best


def list_patch_notes(limit: int = 10) -> list[dict]:
    threads = parse_thread_list(_fetch(FORUM_URL))
    return [{"title": t.title, "url": t.url} for t in threads[: max(1, min(limit, 50))]]


def _on_game_site(link: str) -> bool:
    """True for a link to pathofexile2.com or a subdomain, not one that only has the name somewhere in it."""
    if "\\" in link:  # a browser reads it as "/", so it would open another site than the one read here
        return False
    try:
        host = (urlsplit(link).hostname or "").removesuffix(".")
    except ValueError:  # not a usable address
        return False
    return host == GAME_SITE or host.endswith("." + GAME_SITE)


def get_patch_notes(version: str | None = None, query: str | None = None, max_chars: int = 20000) -> dict:
    """Return the text of a patch-notes thread.

    version: substring of the thread title (e.g. "1.0.0", "0.5.5h"); default = newest
             thread whose title mentions patch notes or a content update.
    query:   optional keywords; only matching lines (with their section heading) are returned.
    """
    threads = parse_thread_list(_fetch(FORUM_URL))
    if not threads:
        raise RuntimeError("could not read the patch notes forum (layout may have changed)")
    chosen = _pick_thread(threads, version)
    if not chosen:
        raise ValueError(f"no patch-notes thread with '{version}' in its title on the first forum page")
    text, links = parse_first_post(_fetch(chosen.url))
    if query:
        text = filter_lines(text, query) or f"(no lines mention: {query})"
    max_chars = max(1000, min(max_chars, 100_000))
    truncated = len(text) > max_chars
    result = {
        "title": chosen.title,
        "url": chosen.url,
        "text": text[:max_chars],
        "truncated": truncated,
        "links": links[:20],
        "source": "Official Path of Exile forum (Grinding Gear Games)",
    }
    if version and not re.search(r"(?<![\w.])" + re.escape(version.strip()) + r"(?![\w.])", chosen.title, re.I):
        result["note_version"] = f"No thread title has exactly '{version}'; returned the closest match."
    game_site_links = [link for link in links if _on_game_site(link)]
    elsewhere = bool(game_site_links)
    if elsewhere:
        result["note"] = (
            "This thread points to pathofexile2.com, which needs a browser to read. Ask the user to open "
            "the link, or pass an older version (e.g. '0.5.5') to read notes that are on the forum."
        )
    if truncated or elsewhere:
        # one line to pass on as it is, rather than a paragraph about what couldn't be read
        why = "the full notes are on pathofexile2.com, which needs a browser" if elsewhere else (
            f"only the first {max_chars:,} characters were read")
        result["complete"] = False
        where = game_site_links[0] if elsewhere else chosen.url
        result["tell_user"] = f"Patch check incomplete: {why} ({where})."
    else:
        result["complete"] = True
    return result
