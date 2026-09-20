from __future__ import annotations

import re
import time
from typing import Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ..http_client import EmptyChapterError, get_with_retry, make_session
from ..models import Chapter, NovelInfo
from .base import BaseExtractor

BASE_URL = "https://novelfire.net"


class NovelFireExtractor(BaseExtractor):
    domains = ("novelfire.net",)
    site_name = "Novel Fire"

    def __init__(self) -> None:
        self.session = make_session()

    def chapter_url_for_number(self, slug: str, number: int) -> Optional[str]:
        return urljoin(BASE_URL, f"/book/{slug}/chapter-{number}")

    @staticmethod
    def slug_from_url(url: str) -> str:
        path = urlparse(url).path.strip("/")
        parts = path.split("/")
        # Expected shapes: book/<slug>  or  book/<slug>/chapter-N
        if len(parts) >= 2 and parts[0] == "book":
            return parts[1]
        raise ValueError(f"Não foi possível identificar o slug da novel na URL: {url}")

    def fetch_novel_info(self, url: str) -> NovelInfo:
        slug = self.slug_from_url(url)
        novel_url = urljoin(BASE_URL, f"/book/{slug}")
        response = get_with_retry(self.session, novel_url)
        soup = BeautifulSoup(response.text, "lxml")

        title_tag = soup.select_one("h1.novel-title")
        title = title_tag.get_text(strip=True) if title_tag else slug

        author_tag = soup.select_one(".novel-info .author span[itemprop='author']")
        author = author_tag.get_text(strip=True) if author_tag else "Desconhecido"

        cover_tag = soup.select_one(".fixed-img .cover img") or soup.select_one(
            "meta[property='og:image']"
        )
        if cover_tag and cover_tag.name == "meta":
            cover_url = cover_tag.get("content", "")
        elif cover_tag:
            cover_url = cover_tag.get("src", "")
        else:
            cover_url = ""
        if cover_url:
            cover_url = urljoin(BASE_URL, cover_url)

        synopsis_paragraphs: list[str] = []
        summary_content = soup.select_one(".summary .content.expand-wrapper")
        if summary_content:
            for p in summary_content.find_all("p", recursive=False):
                text = p.get_text(strip=True)
                if text:
                    synopsis_paragraphs.append(text)

        total_chapters: Optional[int] = None
        for span in soup.select(".header-stats > span"):
            small = span.find("small")
            strong = span.find("strong")
            if small and strong and "chapter" in small.get_text(strip=True).lower():
                digits = re.sub(r"[^\d]", "", strong.get_text())
                if digits:
                    total_chapters = int(digits)
                break

        read_now = soup.select_one(".novel-info .links a.button")
        if not read_now or not read_now.get("href"):
            raise RuntimeError("Não foi possível localizar o link do primeiro capítulo.")
        first_chapter_url = urljoin(BASE_URL, read_now["href"])

        return NovelInfo(
            slug=slug,
            source_url=novel_url,
            title=title,
            author=author,
            synopsis_paragraphs=synopsis_paragraphs,
            cover_url=cover_url,
            total_chapters=total_chapters,
            first_chapter_url=first_chapter_url,
        )

    def fetch_chapter(self, url: str, number: int) -> Chapter:
        # A page can come back as HTTP 200 and still not be the chapter (block
        # page not caught by the marker list, or a truncated response). Never
        # accept a chapter without content: refetch a few times, then fail loud
        # so the job records it as pending instead of saving an empty chapter.
        for attempt in range(3):
            if attempt:
                time.sleep(3 * attempt)

            response = get_with_retry(self.session, url)
            soup = BeautifulSoup(response.text, "lxml")

            content_div = soup.select_one("#content")
            title_tag = soup.select_one(".titles .chapter-title")
            if content_div is None or title_tag is None:
                # Not a chapter page at all (block page that slipped past the
                # marker list, truncated response, ...) — refetch.
                continue

            paragraphs: list[str] = []
            tags = content_div.find_all(["p", "h3", "h4"], recursive=False)
            if not tags:
                # Some chapters wrap the text in nested divs.
                tags = content_div.find_all(["p", "h3", "h4"])
            for tag in tags:
                text = tag.get_text(" ", strip=True)
                if text:
                    paragraphs.append(text)
            if not tags and content_div.get_text(strip=True):
                paragraphs = [
                    line.strip() for line in content_div.get_text("\n").splitlines() if line.strip()
                ]
            if not paragraphs:
                # A real chapter page whose body is genuinely empty on the site
                # (author placeholders like "Not A Chapter"). Keep a note instead
                # of an empty body so it isn't flagged as broken forever.
                paragraphs = ["(This chapter has no text content on the source site.)"]

            title = title_tag.get_text(strip=True) or f"Chapter {number}"

            next_url: Optional[str] = None
            next_tag = soup.select_one("a.nextchap")
            if next_tag and "isDisabled" not in (next_tag.get("class") or []):
                href = next_tag.get("href")
                if href and href != "javascript:;":
                    next_url = urljoin(BASE_URL, href)

            return Chapter(
                number=number,
                title=title,
                url=url,
                paragraphs=paragraphs,
                next_url=next_url,
            )

        raise EmptyChapterError(f"Capítulo {number} veio sem conteúdo mesmo após novas tentativas: {url}")
