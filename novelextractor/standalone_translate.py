from __future__ import annotations

from pathlib import Path
from typing import Callable

from . import epub_builder, translator
from .epub_import import parse_epub


class StandaloneTranslateCancelled(Exception):
    """Raised when should_cancel() fires mid-translation."""


def translate_epub_file(
    path: str,
    log: Callable[[str], None] = print,
    on_progress: Callable[[int, int], None] = lambda done, total: None,
    on_title: Callable[[str], None] = lambda title: None,
    should_cancel: Callable[[], bool] = lambda: False,
) -> str:
    """Translate a standalone EPUB file on disk into a new '<name>.pt.epub'
    saved alongside it. Unlike jobs.run_job, this doesn't touch library/ or
    progress.json at all — it works purely off the file itself, for EPUBs
    the user has moved/renamed since downloading (so they're no longer
    tracked by the app) or that came from somewhere else entirely."""
    log("Lendo o epub...")
    title, author, synopsis_paragraphs, chapters, cover_bytes, cover_filename = parse_epub(path)
    on_title(title)
    log(f"'{title}' — {len(chapters)} capítulo(s) encontrados. Traduzindo...")

    translated_title = translator.translate_title(title, target="pt")
    translated_synopsis = (
        translator.translate_paragraphs(synopsis_paragraphs, target="pt") if synopsis_paragraphs else []
    )

    translated_chapters = []
    for chapter in chapters:
        if should_cancel():
            raise StandaloneTranslateCancelled("Tradução cancelada pelo usuário.")
        translated = translator.translate_chapter(chapter, target="pt")
        translated_chapters.append(translated)
        log(f"Capítulo {chapter.number} traduzido: {translated.title}")
        on_progress(len(translated_chapters), len(chapters))

    input_path = Path(path)
    output_path = input_path.with_name(input_path.stem + ".pt.epub")
    epub_builder.build_epub_from_data(
        identifier=f"novel-translation-{input_path.stem}",
        title=translated_title,
        author=author,
        synopsis_paragraphs=translated_synopsis,
        chapters=translated_chapters,
        output_path=str(output_path),
        lang="pt",
        cover_bytes=cover_bytes,
        cover_filename=cover_filename,
    )
    log(f"Epub traduzido salvo em: {output_path}")
    return str(output_path)
