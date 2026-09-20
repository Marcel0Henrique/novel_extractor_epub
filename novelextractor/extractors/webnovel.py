from __future__ import annotations

import json
import re
import time
from html import unescape
from typing import Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ..http_client import ChapterLocked, EmptyChapterError, get_with_retry, make_session
from ..models import Chapter, NovelInfo
from .base import BaseExtractor

BASE_URL = "https://www.webnovel.com"

# Webnovel embeds its data as JS object literals (g_data.book = {...}) whose
# strings use escapes that are invalid in strict JSON (e.g. "\ " and "\'").
# This strips the backslash from any escape that isn't a valid JSON one.
_INVALID_JSON_ESCAPE_RE = re.compile(r'\\([^"\\/bfnrtu])')


def _js_json_loads(raw: str):
    return json.loads(_INVALID_JSON_ESCAPE_RE.sub(r"\1", raw))


def _extract_json_object(text: str, start: int) -> str:
    """Return the balanced {...} object starting at text[start] (must be '{'),
    honoring strings and escape sequences."""
    depth = 0
    in_string = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    raise ValueError("Objeto JSON não balanceado no HTML da página.")


def _find_embedded_object(html: str, marker: str) -> Optional[dict]:
    idx = html.find(marker)
    if idx < 0:
        return None
    brace = html.find("{", idx)
    if brace < 0:
        return None
    return _js_json_loads(_extract_json_object(html, brace))


class WebnovelExtractor(BaseExtractor):
    domains = ("webnovel.com", "m.webnovel.com")
    site_name = "Webnovel"

    # Measured empirically: 12 concurrent workers with a 0.05-0.15s per-request
    # delay downloaded 150 chapters with zero failures; 16 workers tripped the
    # anti-bot block-page detector. These settings (10 workers, 0.1-0.3s delay)
    # keep a safety margin below that ceiling for long, sustained downloads —
    # still well above the generic defaults (6 workers, 0.2-0.6s) tuned for
    # NovelFire, which hasn't been load-tested at this level.
    default_workers = 10
    _CHAPTER_MIN_DELAY = 0.1
    _CHAPTER_MAX_DELAY = 0.3

    def __init__(self) -> None:
        self.session = make_session()

    @staticmethod
    def slug_from_url(url: str) -> str:
        path = urlparse(url).path.strip("/")
        parts = path.split("/")
        # Expected shapes: book/<name>_<bookId>, book/<bookId>,
        # book/<name>_<bookId>/<chapter>_<chapterId>
        if len(parts) >= 2 and parts[0] == "book" and parts[1]:
            return parts[1]
        raise ValueError(f"Não foi possível identificar a novel na URL: {url}")

    @staticmethod
    def _book_id(slug: str) -> str:
        return slug.rsplit("_", 1)[-1]

    def fetch_novel_info(self, url: str) -> NovelInfo:
        slug = self.slug_from_url(url)
        book_url = urljoin(BASE_URL, f"/book/{slug}")
        response = get_with_retry(self.session, book_url)
        html = response.text

        data = _find_embedded_object(html, "g_data.book")
        if not data or "bookInfo" not in data:
            raise RuntimeError("Não foi possível localizar os dados da novel na página (g_data.book).")
        info = data["bookInfo"]

        title = info.get("bookName") or slug
        author = info.get("authorName") or "Desconhecido"

        synopsis_paragraphs = [
            line.strip()
            for line in (info.get("description") or "").replace("\r", "").split("\n")
            if line.strip()
        ]

        soup = BeautifulSoup(html, "lxml")
        cover_tag = soup.select_one("meta[property='og:image']")
        cover_url = cover_tag.get("content", "") if cover_tag else ""
        if cover_url.startswith("//"):
            cover_url = "https:" + cover_url

        total_chapters = info.get("totalChapterNum") or info.get("chapterNum")

        return NovelInfo(
            slug=slug,
            source_url=book_url,
            title=title,
            author=author,
            synopsis_paragraphs=synopsis_paragraphs,
            cover_url=cover_url,
            total_chapters=int(total_chapters) if total_chapters else None,
            # Chapters are reached via fetch_chapter_list; there is no cheap
            # first-chapter URL on the book page itself.
            first_chapter_url="",
        )

    def fetch_chapter_list(self, url: str) -> Optional[list[str]]:
        slug = self.slug_from_url(url)
        book_id = self._book_id(slug)
        catalog_url = urljoin(BASE_URL, f"/book/{book_id}/catalog")
        response = get_with_retry(
            self.session, catalog_url, min_delay=self._CHAPTER_MIN_DELAY, max_delay=self._CHAPTER_MAX_DELAY
        )
        html = response.text

        # The catalog page has a couple of unrelated links before the real
        # chapter grid (a "start reading" button pointing at chapter 1, a
        # "Latest Release" link pointing at the newest chapter out of order).
        # The actual grid — the only part with every chapter in reading order
        # — starts at the `data-firstchapurl` marker on its wrapping element.
        grid_start = html.find("data-firstchapurl")
        scoped_html = html[grid_start:] if grid_start >= 0 else html

        # Chapter links look like /book/<name>_<bookId>/<chapter-name>_<chapterId>.
        hrefs = re.findall(r'href="(/book/[^"]+_%s/[^"]+_\d+)"' % re.escape(book_id), scoped_html)
        if not hrefs:
            # Looser fallback for a slightly different href shape, but still
            # scoped to this book's ID — never match another novel's links.
            hrefs = [
                h
                for h in re.findall(r'href="(/book/[^"]+_\d+)"', scoped_html)
                if h.count("/") == 3 and f"_{book_id}/" in h
            ]

        seen: set[str] = set()
        urls: list[str] = []
        for href in hrefs:
            href = unescape(href)  # hrefs come HTML-escaped (e.g. &#39; for ')
            if href not in seen:
                seen.add(href)
                urls.append(urljoin(BASE_URL, href))
        return urls or None

    def fetch_chapter(self, url: str, number: int) -> Chapter:
        for attempt in range(3):
            if attempt:
                time.sleep(3 * attempt)

            response = get_with_retry(
                self.session, url, min_delay=self._CHAPTER_MIN_DELAY, max_delay=self._CHAPTER_MAX_DELAY
            )
            data = _find_embedded_object(response.text, '"chapterInfo"')
            if not data:
                # Not a chapter page (block page or layout change) — refetch.
                continue

            title = data.get("chapterName") or f"Chapter {number}"

            # Locked/premium chapters still come with a truncated preview in
            # `contents`, so the lock fields must be checked before the content
            # is trusted — otherwise the preview would be saved as the chapter.
            if data.get("isAuth") == 0 or (data.get("price") or 0) > 0:
                raise ChapterLocked(f"Capítulo {number} é pago/bloqueado no site: {url}")

            contents = data.get("contents") or []
            if contents:
                content_html = "".join(item.get("content", "") for item in contents)
            else:
                content_html = data.get("content", "")

            paragraphs: list[str] = []
            if "<p" in content_html or "<P" in content_html:
                content_soup = BeautifulSoup(content_html, "lxml")
                for tag in content_soup.find_all("p"):
                    text = tag.get_text(" ", strip=True)
                    if text:
                        paragraphs.append(text)
            else:
                paragraphs = [
                    line.strip()
                    for line in content_html.replace("\r", "").split("\n")
                    if line.strip()
                ]

            if not paragraphs:
                # A real, free chapter whose body is genuinely empty on the
                # site — keep a note instead of failing forever.
                paragraphs = ["(This chapter has no text content on the source site.)"]

            next_url: Optional[str] = None
            next_id = str(data.get("nextChapterId") or "")
            if next_id and next_id not in ("-1", "0"):
                slug = self.slug_from_url(url)
                next_url = urljoin(BASE_URL, f"/book/{self._book_id(slug)}/{next_id}")

            return Chapter(
                number=number,
                title=title,
                url=url,
                paragraphs=paragraphs,
                next_url=next_url,
            )

        raise EmptyChapterError(f"Capítulo {number} veio sem conteúdo mesmo após novas tentativas: {url}")
