from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class NovelInfo:
    slug: str
    source_url: str
    title: str
    author: str
    synopsis_paragraphs: list[str]
    cover_url: str
    total_chapters: Optional[int]
    first_chapter_url: str


@dataclass
class Chapter:
    number: int
    title: str
    url: str
    paragraphs: list[str]
    next_url: Optional[str]


@dataclass
class ChapterListEntry:
    """One entry of BaseExtractor.fetch_chapter_manifest's result: a richer
    alternative to fetch_chapter_list for sites that can also report, up
    front, which volume/book a chapter belongs to and whether it's locked."""

    url: str
    volume_title: Optional[str] = None
    locked: bool = False
