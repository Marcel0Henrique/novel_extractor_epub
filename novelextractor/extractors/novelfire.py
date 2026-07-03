from __future__ import annotations

import re
from typing import Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ..http_client import get_with_retry, make_session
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
        response = get_with_retry(self.session, url)
        soup = BeautifulSoup(response.text, "lxml")

        title_tag = soup.select_one(".titles .chapter-title")
        title = title_tag.get_text(strip=True) if title_tag else f"Chapter {number}"

        content_div = soup.select_one("#content")
        paragraphs: list[str] = []
        if content_div:
            for tag in content_div.find_all(["p", "h3", "h4"], recursive=False):
                text = tag.get_text(strip=True)
                if text:
                    paragraphs.append(text)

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
