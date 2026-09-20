from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional
from urllib.parse import urlparse

from ..models import Chapter, ChapterListEntry, NovelInfo


class BaseExtractor(ABC):
    """Common interface every site-specific extractor must implement."""

    domains: tuple[str, ...] = ()
    site_name: str = ""

    # Overridable per-site concurrency default for numbered/chapter-list mode
    # downloads, used when neither JobOptions.max_workers nor the
    # NOVEL_EXTRACTOR_WORKERS env var was explicitly set. None falls back to
    # jobs.MAX_WORKERS. Tune per site based on how much load its anti-bot
    # protection actually tolerates — don't raise this without testing.
    default_workers: Optional[int] = None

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

    def fetch_chapter_list(self, url: str) -> Optional[list[str]]:
        """Fetch the full list of chapter URLs in reading order, for sites whose
        chapter URLs are unpredictable but enumerable up front (e.g. a catalog
        page). Chapter numbers are assigned from the list position (1-based).
        Return None when not supported — callers fall back to sequential mode."""
        return None

    def fetch_chapter_manifest(self, url: str) -> Optional[list[ChapterListEntry]]:
        """Richer alternative to fetch_chapter_list, for sites that can also
        report — up front, from the same listing — which volume/book each
        chapter belongs to and whether it's locked (paywalled/early-access).
        When this returns something, callers use it instead of
        fetch_chapter_list (which such an extractor doesn't need to
        implement). Return None when not supported."""
        return None
