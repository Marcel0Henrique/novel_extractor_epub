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

# deep_translator's GoogleTranslator hard-rejects any single request whose
# text is >= 5000 chars (see is_input_valid in the library). Stay a bit under
# that so a whole chapter can go out as one request whenever it fits, and
# chunks (used as a fallback for longer chapters) can be as large as possible
# too — fewer, bigger requests instead of many small ones.
_MAX_REQUEST_CHARS = 4900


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


def _split_oversized_text(text: str, max_chars: int = _MAX_REQUEST_CHARS) -> list[str]:
    """Split a single paragraph too long for one request into pieces that
    fit, preferring to cut at a sentence or word boundary so translation
    quality isn't hurt by an arbitrary mid-word cut. Some sites hand back a
    whole chapter as one giant paragraph (no <p> boundaries in the source
    HTML) — without this, that paragraph would hard-fail translation every
    single time (deep_translator's free endpoint rejects anything >= 5000
    chars), not just as a transient/retryable error."""
    pieces: list[str] = []
    remaining = text
    while len(remaining) > max_chars:
        cut = remaining.rfind(". ", 0, max_chars)
        if cut == -1:
            cut = remaining.rfind(" ", 0, max_chars)
        if cut == -1:
            cut = max_chars
        else:
            cut += 1  # keep the boundary character with the piece being cut
        pieces.append(remaining[:cut])
        remaining = remaining[cut:]
    if remaining:
        pieces.append(remaining)
    return pieces


def _chunk_paragraphs(paragraphs: list[str]) -> list[list[str]]:
    chunks: list[list[str]] = []
    current: list[str] = []
    current_len = 0
    for paragraph in paragraphs:
        added_len = len(paragraph) + (len(_SEPARATOR) if current else 0)
        if current and current_len + added_len > _MAX_REQUEST_CHARS:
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

    # Try the whole chapter as a single request first — one HTTP call instead
    # of several is both faster and less likely to trip the free endpoint's
    # rate limiting. Only falls back to chunking when it doesn't fit or the
    # separator doesn't survive translation intact.
    whole_text = _SEPARATOR.join(paragraphs)
    if len(whole_text) < _MAX_REQUEST_CHARS:
        result = _translate_with_retry(translator, whole_text)
        parts = _SEPARATOR_RE.split(result)
        if len(parts) == len(paragraphs):
            return parts

    translated: list[str] = []
    for chunk in _chunk_paragraphs(paragraphs):
        if len(chunk) == 1:
            text = chunk[0]
            if len(text) > _MAX_REQUEST_CHARS:
                pieces = [_translate_with_retry(translator, piece) for piece in _split_oversized_text(text)]
                translated.append("".join(pieces))
            else:
                translated.append(_translate_with_retry(translator, text))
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


def translate_title(title: str, target: str = "pt") -> str:
    return _translate_with_retry(_new_translator(target), title)


def translate_chapter(chapter: Chapter, target: str = "pt") -> Chapter:
    translator = _new_translator(target)
    # The title rides along in the same batch as the body, so it doesn't cost
    # an extra request per chapter.
    texts = translate_paragraphs(
        [chapter.title] + chapter.paragraphs, target=target, translator=translator
    )
    return Chapter(
        number=chapter.number,
        title=texts[0],
        url=chapter.url,
        paragraphs=texts[1:],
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
