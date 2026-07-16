from __future__ import annotations

import random
import re
import time
from typing import Optional

from .models import Chapter, NovelInfo

# Invisible separator unlikely to be altered or "translated away", used to join
# several paragraphs into one request and split them back afterwards — this
# keeps the number of HTTP calls to the free Google Translate endpoint low.
_SEPARATOR = "\n⁣⁣⁣\n"
_SEPARATOR_RE = re.compile(r"\s*⁣⁣⁣\s*")
_MAX_CHUNK_CHARS = 4500


def _new_translator(target: str):
    from deep_translator import GoogleTranslator

    return GoogleTranslator(source="auto", target=target)


def _translate_with_retry(translator, text: str, max_attempts: int = 5) -> str:
    if not text.strip():
        return text
    last_error: Optional[Exception] = None
    for attempt in range(1, max_attempts + 1):
        try:
            result = translator.translate(text)
            if not result:
                raise RuntimeError("Tradução retornou vazia")
            return result
        except Exception as exc:  # noqa: BLE001 - unofficial API, errors vary widely
            last_error = exc
            if attempt < max_attempts:
                time.sleep((2**attempt) + random.uniform(0, 1))
    assert last_error is not None
    raise last_error


def _chunk_paragraphs(paragraphs: list[str]) -> list[list[str]]:
    chunks: list[list[str]] = []
    current: list[str] = []
    current_len = 0
    for paragraph in paragraphs:
        added_len = len(paragraph) + (len(_SEPARATOR) if current else 0)
        if current and current_len + added_len > _MAX_CHUNK_CHARS:
            chunks.append(current)
            current = []
            current_len = 0
            added_len = len(paragraph)
        current.append(paragraph)
        current_len += added_len
    if current:
        chunks.append(current)
    return chunks


def translate_paragraphs(paragraphs: list[str], target: str = "pt", translator=None) -> list[str]:
    if not paragraphs:
        return []

    translator = translator or _new_translator(target)
    translated: list[str] = []

    for chunk in _chunk_paragraphs(paragraphs):
        if len(chunk) == 1:
            translated.append(_translate_with_retry(translator, chunk[0]))
            continue

        joined = _SEPARATOR.join(chunk)
        result = _translate_with_retry(translator, joined)
        parts = _SEPARATOR_RE.split(result)

        if len(parts) != len(chunk):
            # The separator didn't survive translation intact; fall back to
            # translating this chunk's paragraphs one by one to keep them aligned.
            parts = [_translate_with_retry(translator, paragraph) for paragraph in chunk]

        translated.extend(parts)

    return translated


def translate_chapter(chapter: Chapter, target: str = "pt") -> Chapter:
    translator = _new_translator(target)
    title = _translate_with_retry(translator, chapter.title)
    paragraphs = translate_paragraphs(chapter.paragraphs, target=target, translator=translator)
    return Chapter(
        number=chapter.number,
        title=title,
        url=chapter.url,
        paragraphs=paragraphs,
        next_url=chapter.next_url,
    )


def translate_novel_info(novel_info: NovelInfo, target: str = "pt") -> NovelInfo:
    translator = _new_translator(target)
    title = _translate_with_retry(translator, novel_info.title)
    synopsis_paragraphs = translate_paragraphs(
        novel_info.synopsis_paragraphs, target=target, translator=translator
    )
    return NovelInfo(
        slug=novel_info.slug,
        source_url=novel_info.source_url,
        title=title,
        author=novel_info.author,
        synopsis_paragraphs=synopsis_paragraphs,
        cover_url=novel_info.cover_url,
        total_chapters=novel_info.total_chapters,
        first_chapter_url=novel_info.first_chapter_url,
    )
