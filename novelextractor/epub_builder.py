from __future__ import annotations

from html import escape
from typing import Optional

from ebooklib import epub

from . import storage
from .models import Chapter


def _paragraphs_html(paragraphs: list[str]) -> str:
    return "".join(f"<p>{escape(text)}</p>" for text in paragraphs)


def _assemble_epub(
    identifier: str,
    title: str,
    author: str,
    lang: Optional[str],
    synopsis_paragraphs: list[str],
    chapters: list[Chapter],
    cover_bytes: Optional[bytes],
    cover_filename: str,
) -> epub.EpubBook:
    book_lang = lang or "en"
    synopsis_label = "Sinopse" if lang else "Synopsis"
    chapters_label = "Capítulos" if lang else "Chapters"

    book = epub.EpubBook()
    book.set_identifier(identifier)
    book.set_title(title)
    book.set_language(book_lang)
    book.add_author(author)

    if cover_bytes is not None:
        book.set_cover(cover_filename, cover_bytes)

    synopsis_html = f"<h1>{escape(title)}</h1>"
    synopsis_html += f"<p><em>{escape(author)}</em></p>"
    synopsis_html += f"<h2>{synopsis_label}</h2>"
    synopsis_html += _paragraphs_html(synopsis_paragraphs)

    synopsis_page = epub.EpubHtml(title=synopsis_label, file_name="synopsis.xhtml", lang=book_lang)
    synopsis_page.content = synopsis_html
    book.add_item(synopsis_page)

    chapter_items = []
    for chapter in chapters:
        html = f"<h1>{escape(chapter.title)}</h1>" + _paragraphs_html(chapter.paragraphs)
        item = epub.EpubHtml(title=chapter.title, file_name=f"chap_{chapter.number:05d}.xhtml", lang=book_lang)
        item.content = html
        book.add_item(item)
        chapter_items.append(item)

    book.toc = (
        epub.Link("synopsis.xhtml", synopsis_label, "synopsis"),
        (epub.Section(chapters_label), chapter_items),
    )
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())

    spine = ["cover", synopsis_page, "nav"] if cover_bytes is not None else [synopsis_page, "nav"]
    book.spine = spine + chapter_items
    return book


def build_epub(
    slug: str,
    lang: Optional[str] = None,
    chapter_numbers: Optional[set[int]] = None,
    title_suffix: str = "",
    file_suffix: str = "",
) -> str:
    """Build the EPUB for a novel. `chapter_numbers`/`title_suffix`/`file_suffix`
    let a caller build just one volume's worth of chapters as its own file
    (see jobs._build_and_report_by_volume) — left at their defaults, this
    builds the whole novel as a single EPUB exactly as before."""
    novel_info = storage.load_meta(slug, lang)
    if novel_info is None:
        raise RuntimeError(f"Nenhuma informação salva para '{slug}'. Baixe a novel antes de gerar o epub.")

    chapters = storage.load_all_chapters(slug, lang)
    if chapter_numbers is not None:
        chapters = [c for c in chapters if c.number in chapter_numbers]
    if not chapters:
        raise RuntimeError("Nenhum capítulo baixado ainda, não é possível gerar o epub.")

    cover_file = storage.find_cover(slug)
    cover_bytes = cover_file.read_bytes() if cover_file is not None else None
    cover_filename = cover_file.name if cover_file is not None else "cover.jpg"

    book = _assemble_epub(
        identifier=f"novel-extraction-{slug}{file_suffix}{'-' + lang if lang else ''}",
        title=novel_info.title + title_suffix,
        author=novel_info.author,
        lang=lang,
        synopsis_paragraphs=novel_info.synopsis_paragraphs,
        chapters=chapters,
        cover_bytes=cover_bytes,
        cover_filename=cover_filename,
    )

    output_path = storage.output_epub_path(slug, lang, file_suffix)
    epub.write_epub(str(output_path), book)
    return str(output_path)


def build_epub_from_data(
    identifier: str,
    title: str,
    author: str,
    synopsis_paragraphs: list[str],
    chapters: list[Chapter],
    output_path: str,
    lang: Optional[str] = None,
    cover_bytes: Optional[bytes] = None,
    cover_filename: str = "cover.jpg",
) -> str:
    """Build an EPUB straight from in-memory data instead of storage/slug —
    used to translate a standalone EPUB file the user points at directly
    (see standalone_translate.py), which isn't necessarily tracked in
    library/ at all."""
    if not chapters:
        raise RuntimeError("Nenhum capítulo para gerar o epub.")
    book = _assemble_epub(
        identifier=identifier,
        title=title,
        author=author,
        lang=lang,
        synopsis_paragraphs=synopsis_paragraphs,
        chapters=chapters,
        cover_bytes=cover_bytes,
        cover_filename=cover_filename,
    )
    epub.write_epub(output_path, book)
    return output_path
