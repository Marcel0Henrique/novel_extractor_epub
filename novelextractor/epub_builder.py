from __future__ import annotations

from html import escape
from typing import Optional

from ebooklib import epub

from . import storage


def _paragraphs_html(paragraphs: list[str]) -> str:
    return "".join(f"<p>{escape(text)}</p>" for text in paragraphs)


def build_epub(slug: str, lang: Optional[str] = None) -> str:
    novel_info = storage.load_meta(slug, lang)
    if novel_info is None:
        raise RuntimeError(f"Nenhuma informação salva para '{slug}'. Baixe a novel antes de gerar o epub.")

    chapters = storage.load_all_chapters(slug, lang)
    if not chapters:
        raise RuntimeError("Nenhum capítulo baixado ainda, não é possível gerar o epub.")

    book_lang = lang or "en"
    synopsis_label = "Sinopse" if lang else "Synopsis"
    chapters_label = "Capítulos" if lang else "Chapters"

    book = epub.EpubBook()
    book.set_identifier(f"novel-extraction-{slug}{'-' + lang if lang else ''}")
    book.set_title(novel_info.title)
    book.set_language(book_lang)
    book.add_author(novel_info.author)

    cover_file = storage.find_cover(slug)
    if cover_file is not None:
        with open(cover_file, "rb") as f:
            book.set_cover(cover_file.name, f.read())

    synopsis_html = f"<h1>{escape(novel_info.title)}</h1>"
    synopsis_html += f"<p><em>{escape(novel_info.author)}</em></p>"
    synopsis_html += f"<h2>{synopsis_label}</h2>"
    synopsis_html += _paragraphs_html(novel_info.synopsis_paragraphs)

    synopsis_page = epub.EpubHtml(
        title=synopsis_label, file_name="synopsis.xhtml", lang=book_lang
    )
    synopsis_page.content = synopsis_html
    book.add_item(synopsis_page)

    chapter_items = []
    for chapter in chapters:
        html = f"<h1>{escape(chapter.title)}</h1>" + _paragraphs_html(chapter.paragraphs)
        item = epub.EpubHtml(
            title=chapter.title,
            file_name=f"chap_{chapter.number:05d}.xhtml",
            lang=book_lang,
        )
        item.content = html
        book.add_item(item)
        chapter_items.append(item)

    book.toc = (
        epub.Link("synopsis.xhtml", synopsis_label, "synopsis"),
        (epub.Section(chapters_label), chapter_items),
    )
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())

    spine = ["cover", synopsis_page, "nav"] if cover_file is not None else [synopsis_page, "nav"]
    book.spine = spine + chapter_items

    output_path = storage.output_epub_path(slug, lang)
    epub.write_epub(str(output_path), book)
    return str(output_path)
