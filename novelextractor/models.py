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
