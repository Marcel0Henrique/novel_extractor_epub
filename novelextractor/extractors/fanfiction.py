from __future__ import annotations

import re
import tempfile
import threading
from typing import Optional
from urllib.parse import urljoin, urlparse

import ebooklib
import requests
from bs4 import BeautifulSoup
from ebooklib import epub

from ..http_client import ChapterNotFound, get_with_retry, make_session
from ..models import Chapter, NovelInfo
from .base import BaseExtractor

FICHUB_BASE = "https://fichub.net"
FICHUB_API = f"{FICHUB_BASE}/api/v0/epub"
FF_BASE = "https://www.fanfiction.net"

# fetch_chapter never actually hits the network — chapter_url_for_number
# hands out one of these per chapter number, and fetch_chapter just decodes
# the story id/number back out of it to index into the already-parsed cache.
_SYNTHETIC_URL_RE = re.compile(r"^fichub-chapter://(\d+)/(\d+)$")

# Non-story documents present in every fichub-generated EPUB (a metadata page
# and the nav doc) that must be excluded from the actual chapter list.
_NON_CHAPTER_DOCS = {"introduction.xhtml", "nav.xhtml"}


class FanFictionExtractor(BaseExtractor):
    domains = ("fanfiction.net",)
    site_name = "FanFiction.net"

    def __init__(self) -> None:
        # fanfiction.net itself sits behind an interactive Cloudflare
        # challenge (Turnstile) that can't be solved without a real browser,
        # and even then doesn't survive being reused across separate
        # requests (tested: cookies extracted from a real Playwright session
        # still get 403'd through requests/cloudscraper). So this extractor
        # doesn't scrape fanfiction.net at all — it goes through fichub.net,
        # a fanfic-to-EPUB export service, which already has its own way
        # past that and hands back a ready-made EPUB. The whole book is
        # fetched once (see _load_chapters) and cached; every "chapter
        # fetch" below just reads from that already-parsed list, so there's
        # no per-chapter HTTP request or rate limit to tune here.
        self.session = make_session()
        self._chapters_cache: dict[str, list[Chapter]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _story_id_from_url(url: str) -> str:
        parts = urlparse(url).path.strip("/").split("/")
        # Expected shape: s/<story-id>/<chapter-number>/<title-slug>
        if len(parts) >= 2 and parts[0] == "s" and parts[1].isdigit():
            return parts[1]
        raise ValueError(f"Não foi possível identificar o id da fic na URL: {url}")

    @classmethod
    def slug_from_url(cls, url: str) -> str:
        return f"ff-{cls._story_id_from_url(url)}"

    @staticmethod
    def _canonical_url(story_id: str) -> str:
        return f"{FF_BASE}/s/{story_id}/1/"

    def _fetch_fichub_data(self, story_id: str) -> dict:
        response = get_with_retry(self.session, f"{FICHUB_API}?q={self._canonical_url(story_id)}")
        data = response.json()
        if data.get("err") != 0 or not (data.get("urls") or {}).get("epub"):
            message = data.get("msg") or "fichub.net não conseguiu processar esta fanfic."
            raise requests.HTTPError(f"fichub.net: {message}")
        return data

    def _load_chapters(self, story_id: str) -> list[Chapter]:
        with self._lock:
            if story_id in self._chapters_cache:
                return self._chapters_cache[story_id]
            data = self._fetch_fichub_data(story_id)
            epub_url = urljoin(FICHUB_BASE, data["urls"]["epub"])
            response = get_with_retry(self.session, epub_url)
            chapters = self._parse_epub(response.content, story_id)
            self._chapters_cache[story_id] = chapters
            return chapters

    @staticmethod
    def _parse_epub(epub_bytes: bytes, story_id: str) -> list[Chapter]:
        with tempfile.NamedTemporaryFile(suffix=".epub") as tmp:
            tmp.write(epub_bytes)
            tmp.flush()
            book = epub.read_epub(tmp.name)

        chapters: list[Chapter] = []
        number = 0
        for item in book.get_items():
            if item.get_type() != ebooklib.ITEM_DOCUMENT or item.get_name() in _NON_CHAPTER_DOCS:
                continue
            number += 1
            # These are XHTML documents (they carry an <?xml ?> declaration);
            # parsing with "lxml-xml" instead of "lxml" avoids bs4's
            # XMLParsedAsHTMLWarning and is what it recommends for this case.
            soup = BeautifulSoup(item.get_content(), "lxml-xml")
            title_tag = soup.find(["h1", "h2"])
            title = title_tag.get_text(strip=True) if title_tag else f"Chapter {number}"
            paragraphs = [text for p in soup.find_all("p") if (text := p.get_text(" ", strip=True))]
            if not paragraphs:
                paragraphs = ["(This chapter has no text content on the source site.)"]
            chapters.append(
                Chapter(
                    number=number,
                    title=title,
                    url=f"{FF_BASE}/s/{story_id}/{number}/",
                    paragraphs=paragraphs,
                    next_url=None,
                )
            )
        return chapters

    def fetch_novel_info(self, url: str) -> NovelInfo:
        story_id = self._story_id_from_url(url)
        data = self._fetch_fichub_data(story_id)
        meta = data.get("meta") or {}

        title = meta.get("title") or story_id
        author = meta.get("author") or "Desconhecido"

        synopsis_paragraphs: list[str] = []
        description_html = meta.get("description") or ""
        if description_html:
            desc_soup = BeautifulSoup(description_html, "lxml")
            synopsis_paragraphs = [
                text for p in desc_soup.find_all("p") if (text := p.get_text(strip=True))
            ]
            if not synopsis_paragraphs:
                flat_text = desc_soup.get_text(strip=True)
                if flat_text:
                    synopsis_paragraphs = [flat_text]

        cover_url = ""
        cimage = (meta.get("rawExtendedMeta") or {}).get("cimage")
        if cimage:
            cover_url = urljoin(FF_BASE, cimage)

        total_chapters = meta.get("chapters")

        return NovelInfo(
            slug=f"ff-{story_id}",
            source_url=self._canonical_url(story_id),
            title=title,
            author=author,
            synopsis_paragraphs=synopsis_paragraphs,
            cover_url=cover_url,
            total_chapters=int(total_chapters) if total_chapters else None,
            # Chapters come from the bulk EPUB (see _load_chapters), not a
            # per-chapter URL crawl — nothing cheap to put here.
            first_chapter_url="",
        )

    def chapter_url_for_number(self, slug: str, number: int) -> Optional[str]:
        story_id = slug.split("-", 1)[1] if slug.startswith("ff-") else slug
        return f"fichub-chapter://{story_id}/{number}"

    def fetch_chapter(self, url: str, number: int) -> Chapter:
        match = _SYNTHETIC_URL_RE.match(url)
        if not match:
            raise ChapterNotFound(url)
        story_id, requested_number = match.group(1), int(match.group(2))
        chapters = self._load_chapters(story_id)
        if requested_number < 1 or requested_number > len(chapters):
            raise ChapterNotFound(url)
        return chapters[requested_number - 1]
