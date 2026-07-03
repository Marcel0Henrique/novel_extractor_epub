from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional
from urllib.parse import urlparse

from ..models import Chapter, NovelInfo


class BaseExtractor(ABC):
    """Common interface every site-specific extractor must implement."""

    domains: tuple[str, ...] = ()
    site_name: str = ""

    @classmethod
    def matches(cls, url: str) -> bool:
        netloc = urlparse(url).netloc.lower()
        if netloc.startswith("www."):
            netloc = netloc[4:]
        return netloc in cls.domains

    @abstractmethod
    def fetch_novel_info(self, url: str) -> NovelInfo:
        """Fetch title/author/synopsis/cover/chapter count from the novel's main page."""

    @abstractmethod
    def fetch_chapter(self, url: str, number: int) -> Chapter:
        """Fetch a single chapter's title/paragraphs and the URL of the next chapter (or None)."""

    def chapter_url_for_number(self, slug: str, number: int) -> Optional[str]:
        """Build the URL for a chapter directly from its number, if the site's URLs
        follow a predictable numeric pattern. Return None when not supported —
        callers should fall back to crawling via next-chapter links instead."""
        return None
