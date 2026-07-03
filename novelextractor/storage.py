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


def meta_path(slug: str) -> Path:
    return novel_dir(slug) / "meta.json"


def progress_path(slug: str) -> Path:
    return novel_dir(slug) / "progress.json"


def cover_path(slug: str, extension: str = ".jpg") -> Path:
    return novel_dir(slug) / f"cover{extension}"


def chapter_path(slug: str, number: int) -> Path:
    return novel_dir(slug) / "chapters" / f"chapter_{number:05d}.json"


def output_epub_path(slug: str) -> Path:
    output_dir = LIBRARY_ROOT.parent / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    return output_dir / f"{slug}.epub"


def save_meta(novel_info: NovelInfo) -> None:
    with open(meta_path(novel_info.slug), "w", encoding="utf-8") as f:
        json.dump(asdict(novel_info), f, ensure_ascii=False, indent=2)


def load_meta(slug: str) -> Optional[NovelInfo]:
    path = meta_path(slug)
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


def save_chapter(slug: str, chapter: Chapter) -> None:
    with open(chapter_path(slug, chapter.number), "w", encoding="utf-8") as f:
        json.dump(asdict(chapter), f, ensure_ascii=False, indent=2)


def load_chapter(slug: str, number: int) -> Optional[Chapter]:
    path = chapter_path(slug, number)
    if not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return Chapter(**data)


def load_all_chapters(slug: str) -> list[Chapter]:
    chapters = []
    for path in sorted((novel_dir(slug) / "chapters").glob("chapter_*.json")):
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        chapters.append(Chapter(**data))
    chapters.sort(key=lambda c: c.number)
    return chapters


def save_progress(slug: str, progress: dict) -> None:
    with open(progress_path(slug), "w", encoding="utf-8") as f:
        json.dump(progress, f, ensure_ascii=False, indent=2)


def load_progress(slug: str) -> Optional[dict]:
    path = progress_path(slug)
    if not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)
