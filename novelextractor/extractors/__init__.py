from __future__ import annotations

from typing import Optional

from .base import BaseExtractor
from .novelfire import NovelFireExtractor

EXTRACTORS: list[type[BaseExtractor]] = [
    NovelFireExtractor,
]


def get_extractor_for_url(url: str) -> Optional[BaseExtractor]:
    for extractor_cls in EXTRACTORS:
        if extractor_cls.matches(url):
            return extractor_cls()
    return None


def supported_sites() -> list[str]:
    sites = []
    for extractor_cls in EXTRACTORS:
        sites.append(f"{extractor_cls.site_name} ({', '.join(extractor_cls.domains)})")
    return sites
