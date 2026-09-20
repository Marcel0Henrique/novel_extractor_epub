from __future__ import annotations

from pathlib import Path
from typing import Optional

import ebooklib
from bs4 import BeautifulSoup
from ebooklib import epub

from .models import Chapter

# Front-matter documents to exclude from the chapter list, by filename: this
# tool's own epub_builder.py uses "synopsis.xhtml", fichub.net-exported
# EPUBs use "introduction.xhtml". Everything else in spine order (besides
# the nav document, excluded separately below) is treated as a chapter.
_FRONT_MATTER_NAMES = {"synopsis.xhtml", "introduction.xhtml", "cover.xhtml", "titlepage.xhtml"}


def _find_cover(book: epub.EpubBook) -> tuple[Optional[bytes], str]:
    """Return (cover image bytes, filename), or (None, "cover.jpg") if the
    EPUB has none. This tool's own output (and most well-formed EPUBs) tags
    the cover image as ITEM_COVER; a few instead only mark it via an OPF
    <meta name="cover" content="<item-id>"/>, so that's tried as a fallback."""
    cover_items = list(book.get_items_of_type(ebooklib.ITEM_COVER))
    if cover_items:
        item = cover_items[0]
        return item.get_content(), (item.get_name() or "cover.jpg")

    try:
        for meta in book.get_metadata("OPF", "cover") or []:
            cover_id = meta[1].get("content") if isinstance(meta, tuple) and len(meta) > 1 else None
            if cover_id:
                item = book.get_item_with_id(cover_id)
                if item is not None:
                    return item.get_content(), (item.get_name() or "cover.jpg")
    except Exception:  # noqa: BLE001 - best-effort fallback for non-standard EPUBs; missing cover is fine
        pass

    return None, "cover.jpg"


def parse_epub(path: str) -> tuple[str, str, list[str], list[Chapter], Optional[bytes], str]:
    """Parse an arbitrary, already-downloaded EPUB file — produced by this
    tool, by fichub.net, or any other reasonably well-formed EPUB — into
    (title, author, synopsis_paragraphs, chapters, cover_bytes, cover_filename).
    Used to translate a file the user points at directly, which may no
    longer be tracked in library/ (moved, renamed, downloaded elsewhere)."""
    book = epub.read_epub(path)

    title_meta = book.get_metadata("DC", "title")
    title = title_meta[0][0] if title_meta else Path(path).stem
    author_meta = book.get_metadata("DC", "creator")
    author = author_meta[0][0] if author_meta else "Desconhecido"
    cover_bytes, cover_filename = _find_cover(book)

    synopsis_paragraphs: list[str] = []
    chapters: list[Chapter] = []
    number = 0

    for item_id, _linear in book.spine:
        item = book.get_item_with_id(item_id)
        if item is None or item.get_type() != ebooklib.ITEM_DOCUMENT or isinstance(item, epub.EpubNav):
            continue

        # These are XHTML documents (they carry an <?xml ?> declaration);
        # "lxml-xml" avoids bs4's XMLParsedAsHTMLWarning for that reason.
        soup = BeautifulSoup(item.get_content(), "lxml-xml")

        if item.get_name() in _FRONT_MATTER_NAMES:
            # This tool's own synopsis.xhtml puts the author credit line
            # before an <h2> synopsis heading — only take <p>s after it.
            # Other sources (e.g. fichub.net's introduction.xhtml) have no
            # such heading, so fall back to every <p> but drop anything that
            # looks like the author credit line itself.
            heading = soup.find("h2")
            candidates = heading.find_all_next("p") if heading else soup.find_all("p")
            synopsis_paragraphs = []
            for p in candidates:
                text = p.get_text(strip=True)
                if not text or text == author or text.lower() == f"by: {author}".lower():
                    continue
                synopsis_paragraphs.append(text)
            continue

        number += 1
        title_tag = soup.find(["h1", "h2"])
        chapter_title = title_tag.get_text(strip=True) if title_tag else (item.title or f"Chapter {number}")
        paragraphs = [text for p in soup.find_all("p") if (text := p.get_text(" ", strip=True))]
        if not paragraphs:
            paragraphs = ["(This chapter has no text content on the source file.)"]
        chapters.append(Chapter(number=number, title=chapter_title, url="", paragraphs=paragraphs, next_url=None))

    if not chapters:
        raise ValueError("Nenhum capítulo encontrado neste epub — verifique se o arquivo não está corrompido.")

    return title, author, synopsis_paragraphs, chapters, cover_bytes, cover_filename
