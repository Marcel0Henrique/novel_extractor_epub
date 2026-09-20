from __future__ import annotations

import json
import shutil
from dataclasses import asdict
from pathlib import Path
from typing import Optional

from .models import Chapter, NovelInfo

LIBRARY_ROOT = Path(__file__).resolve().parent.parent / "library"


def novel_dir(slug: str) -> Path:
    path = LIBRARY_ROOT / slug
    path.mkdir(parents=True, exist_ok=True)
    (path / "chapters").mkdir(exist_ok=True)
    return path


def reset_novel(slug: str) -> None:
    path = LIBRARY_ROOT / slug
    if path.exists():
        shutil.rmtree(path)


def _lang_suffix(lang: Optional[str]) -> str:
    return f".{lang}" if lang else ""


def meta_path(slug: str, lang: Optional[str] = None) -> Path:
    return novel_dir(slug) / f"meta{_lang_suffix(lang)}.json"


def progress_path(slug: str) -> Path:
    return novel_dir(slug) / "progress.json"


def cover_path(slug: str, extension: str = ".jpg") -> Path:
    return novel_dir(slug) / f"cover{extension}"


def chapter_path(slug: str, number: int, lang: Optional[str] = None) -> Path:
    return novel_dir(slug) / "chapters" / f"chapter_{number:05d}{_lang_suffix(lang)}.json"


def output_epub_path(slug: str, lang: Optional[str] = None, file_suffix: str = "") -> Path:
    output_dir = LIBRARY_ROOT.parent / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    return output_dir / f"{slug}{file_suffix}{_lang_suffix(lang)}.epub"


def save_meta(novel_info: NovelInfo, lang: Optional[str] = None) -> None:
    with open(meta_path(novel_info.slug, lang), "w", encoding="utf-8") as f:
        json.dump(asdict(novel_info), f, ensure_ascii=False, indent=2)


def load_meta(slug: str, lang: Optional[str] = None) -> Optional[NovelInfo]:
    path = meta_path(slug, lang)
    if not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return NovelInfo(**data)


def save_cover(slug: str, content: bytes, extension: str = ".jpg") -> Path:
    path = cover_path(slug, extension)
    with open(path, "wb") as f:
        f.write(content)
    return path


def find_cover(slug: str) -> Optional[Path]:
    for path in novel_dir(slug).glob("cover.*"):
        return path
    return None


def save_chapter(slug: str, chapter: Chapter, lang: Optional[str] = None) -> None:
    with open(chapter_path(slug, chapter.number, lang), "w", encoding="utf-8") as f:
        json.dump(asdict(chapter), f, ensure_ascii=False, indent=2)


def load_chapter(slug: str, number: int, lang: Optional[str] = None) -> Optional[Chapter]:
    path = chapter_path(slug, number, lang)
    if not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return Chapter(**data)


def load_all_chapters(slug: str, lang: Optional[str] = None) -> list[Chapter]:
    # Exact 5-digit glob so an original-language lookup (lang=None) doesn't
    # also pick up translated variants like chapter_00001.pt.json.
    pattern = f"chapter_{'[0-9]' * 5}{_lang_suffix(lang)}.json"
    chapters = []
    for path in sorted((novel_dir(slug) / "chapters").glob(pattern)):
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        chapters.append(Chapter(**data))
    chapters.sort(key=lambda c: c.number)
    return chapters


def chapter_urls_path(slug: str) -> Path:
    return novel_dir(slug) / "chapter_urls.json"


def save_chapter_urls(slug: str, urls: dict[int, str]) -> None:
    """Persist the number->URL map produced by fetch_chapter_list so a resumed
    job doesn't need to refetch the site's catalog."""
    with open(chapter_urls_path(slug), "w", encoding="utf-8") as f:
        json.dump({str(number): url for number, url in urls.items()}, f, ensure_ascii=False, indent=2)


def load_chapter_urls(slug: str) -> Optional[dict[int, str]]:
    path = chapter_urls_path(slug)
    if not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as f:
        return {int(number): url for number, url in json.load(f).items()}


def chapter_volumes_path(slug: str) -> Path:
    return novel_dir(slug) / "chapter_volumes.json"


def save_chapter_volumes(slug: str, volumes: dict[int, str]) -> None:
    """Persist the number->volume-title map (only for chapters that belong to
    a volume/book) produced by fetch_chapter_manifest, so a resumed job knows
    how to split the EPUB by volume without refetching the site's catalog."""
    with open(chapter_volumes_path(slug), "w", encoding="utf-8") as f:
        json.dump({str(number): title for number, title in volumes.items()}, f, ensure_ascii=False, indent=2)


def load_chapter_volumes(slug: str) -> Optional[dict[int, str]]:
    path = chapter_volumes_path(slug)
    if not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return {int(number): title for number, title in data.items()} if data else None


def chapter_locked_path(slug: str) -> Path:
    return novel_dir(slug) / "chapter_locked.json"


def save_chapter_locked(slug: str, numbers: set[int]) -> None:
    """Persist chapter numbers known (from the site's own listing metadata) to
    be locked/paywalled, so a resumed job can skip them without re-requesting
    each one to find out."""
    with open(chapter_locked_path(slug), "w", encoding="utf-8") as f:
        json.dump(sorted(numbers), f)


def load_chapter_locked(slug: str) -> Optional[set[int]]:
    path = chapter_locked_path(slug)
    if not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return set(data) if data else None


def save_progress(slug: str, progress: dict) -> None:
    with open(progress_path(slug), "w", encoding="utf-8") as f:
        json.dump(progress, f, ensure_ascii=False, indent=2)


def load_progress(slug: str) -> Optional[dict]:
    path = progress_path(slug)
    if not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)
