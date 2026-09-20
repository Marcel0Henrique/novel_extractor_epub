from __future__ import annotations

import json
import re
import time
from typing import Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ..http_client import EmptyChapterError, get_with_retry, make_session
from ..models import Chapter, ChapterListEntry, NovelInfo
from .base import BaseExtractor

BASE_URL = "https://www.royalroad.com"

# Royal Road is known to sometimes seed chapter bodies with extra paragraphs
# hidden via inline CSS (a chaff/anti-scraping trick) — never seen on the
# handful of fictions used to build this extractor, but cheap to guard
# against so a future occurrence doesn't silently poison a chapter's text.
_HIDDEN_STYLE_RE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)

# The fiction page embeds the full chapter listing (with id, volumeId, title,
# reading `order` and lock status) and the volume/book titles as JS array
# literals rather than in the static HTML table — much more robust to parse
# than the table markup, and it's the only way to get volume names at all.
_CHAPTERS_VAR_RE = re.compile(r"window\.chapters\s*=\s*(\[.*?\]);", re.S)
_VOLUMES_VAR_RE = re.compile(r"window\.volumes\s*=\s*(\[.*?\]);", re.S)


class RoyalRoadExtractor(BaseExtractor):
    domains = ("royalroad.com",)
    site_name = "Royal Road"

    # Measured empirically: no Cloudflare challenge here (plain HTTP), but the
    # site itself rate-limits by request rate — 6 workers at a 0.1-0.3s delay
    # started returning 429s under sustained load (~8 req/s), while 5-6
    # workers at a 0.3-0.6s delay ran clean at ~7 req/s across 40-50 requests.
    # Keeping a safety margin below that for long, sustained downloads.
    default_workers = 5
    _CHAPTER_MIN_DELAY = 0.3
    _CHAPTER_MAX_DELAY = 0.6

    def __init__(self) -> None:
        self.session = make_session()
        # fetch_novel_info and fetch_chapter_manifest both need the fiction
        # page; caching its HTML means a fresh download only fetches it once
        # instead of twice (jobs.py calls both back to back).
        self._page_cache: dict[str, str] = {}

    @staticmethod
    def _parse_url(url: str) -> tuple[str, str]:
        parts = urlparse(url).path.strip("/").split("/")
        # Expected shapes: fiction/<id>/<name-slug>,
        # fiction/<id>/<name-slug>/chapter/<chapterId>/<chapter-slug>
        if len(parts) >= 3 and parts[0] == "fiction" and parts[1] and parts[2]:
            return parts[1], parts[2]
        raise ValueError(f"Não foi possível identificar a fiction na URL: {url}")

    @classmethod
    def slug_from_url(cls, url: str) -> str:
        fiction_id, name_slug = cls._parse_url(url)
        return f"{name_slug}-{fiction_id}"

    def _get_fiction_page(self, url: str) -> str:
        fiction_id, name_slug = self._parse_url(url)
        fiction_url = urljoin(BASE_URL, f"/fiction/{fiction_id}/{name_slug}")
        if fiction_url not in self._page_cache:
            response = get_with_retry(
                self.session, fiction_url, min_delay=self._CHAPTER_MIN_DELAY, max_delay=self._CHAPTER_MAX_DELAY
            )
            self._page_cache[fiction_url] = response.text
        return self._page_cache[fiction_url]

    def fetch_novel_info(self, url: str) -> NovelInfo:
        fiction_id, name_slug = self._parse_url(url)
        slug = f"{name_slug}-{fiction_id}"
        fiction_url = urljoin(BASE_URL, f"/fiction/{fiction_id}/{name_slug}")
        soup = BeautifulSoup(self._get_fiction_page(url), "lxml")

        title_tag = soup.select_one("h1.font-white")
        title = title_tag.get_text(strip=True) if title_tag else name_slug

        author_tag = soup.select_one("meta[property='books:author']")
        author = author_tag.get("content", "").strip() if author_tag else "Desconhecido"

        cover_tag = soup.select_one("meta[property='og:image']")
        cover_url = cover_tag.get("content", "") if cover_tag else ""

        synopsis_paragraphs: list[str] = []
        description = soup.select_one(".description .hidden-content")
        if description:
            for p in description.find_all("p"):
                text = p.get_text(strip=True)
                if text:
                    synopsis_paragraphs.append(text)

        total_chapters: Optional[int] = None
        chapters_table = soup.select_one("#chapters")
        if chapters_table:
            digits = chapters_table.get("data-chapters", "")
            if digits and digits.isdigit():
                total_chapters = int(digits)

        return NovelInfo(
            slug=slug,
            source_url=fiction_url,
            title=title,
            author=author,
            synopsis_paragraphs=synopsis_paragraphs,
            cover_url=cover_url,
            total_chapters=total_chapters,
            # Chapters are reached via fetch_chapter_manifest; there is no cheap
            # first-chapter URL needed on the fiction page itself.
            first_chapter_url="",
        )

    def fetch_chapter_manifest(self, url: str) -> Optional[list[ChapterListEntry]]:
        html = self._get_fiction_page(url)

        chapters_match = _CHAPTERS_VAR_RE.search(html)
        if not chapters_match:
            return None
        chapters = json.loads(chapters_match.group(1))

        volumes_match = _VOLUMES_VAR_RE.search(html)
        volume_titles = {v["id"]: v["title"] for v in json.loads(volumes_match.group(1))} if volumes_match else {}

        chapters.sort(key=lambda c: c.get("order", 0))

        entries: list[ChapterListEntry] = []
        for chapter in chapters:
            href = chapter.get("url")
            if not href:
                continue
            entries.append(
                ChapterListEntry(
                    url=urljoin(BASE_URL, href),
                    volume_title=volume_titles.get(chapter.get("volumeId")),
                    # subscriptionTiers gates early-access chapters behind a
                    # Patreon tier; isUnlocked reflects whether the (anonymous)
                    # session can actually read it.
                    locked=chapter.get("isUnlocked") is False,
                )
            )
        return entries or None

    def fetch_chapter(self, url: str, number: int) -> Chapter:
        for attempt in range(3):
            if attempt:
                time.sleep(3 * attempt)

            response = get_with_retry(
                self.session, url, min_delay=self._CHAPTER_MIN_DELAY, max_delay=self._CHAPTER_MAX_DELAY
            )
            soup = BeautifulSoup(response.text, "lxml")

            content_div = soup.select_one(".chapter-inner.chapter-content")
            title_tag = soup.select_one("h1.font-white")
            if content_div is None or title_tag is None:
                # Not a chapter page at all (layout change, transient error
                # page, ...) — refetch.
                continue

            paragraphs: list[str] = []
            for tag in content_div.find_all("p"):
                style = tag.get("style") or ""
                if _HIDDEN_STYLE_RE.search(style):
                    continue
                text = tag.get_text(" ", strip=True)
                if text:
                    paragraphs.append(text)
            if not paragraphs:
                paragraphs = ["(This chapter has no text content on the source site.)"]

            title = title_tag.get_text(strip=True) or f"Chapter {number}"

            next_url: Optional[str] = None
            next_tag = soup.select_one("div.nav-buttons a[href] i.fa-chevron-double-right")
            if next_tag:
                next_link = next_tag.find_parent("a")
                if next_link and next_link.get("href"):
                    next_url = urljoin(BASE_URL, next_link["href"])

            return Chapter(
                number=number,
                title=title,
                url=url,
                paragraphs=paragraphs,
                next_url=next_url,
            )

        raise EmptyChapterError(f"Capítulo {number} veio sem conteúdo mesmo após novas tentativas: {url}")
