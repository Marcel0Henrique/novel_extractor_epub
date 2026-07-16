from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable, Optional

import requests

from . import epub_builder, storage, translator
from .extractors import get_extractor_for_url
from .http_client import ChapterNotFound, get_with_retry
from .models import Chapter
from .selection import parse_chapter_selection

TRANSLATION_LANG = "pt"
MAX_WORKERS = int(os.environ.get("NOVEL_EXTRACTOR_WORKERS", "4"))


class JobError(Exception):
    """Raised for any unrecoverable failure while running a job."""


class JobCancelled(Exception):
    """Raised when should_cancel() returns True mid-job. Progress up to that
    point has already been persisted, so the job is safely resumable later."""


@dataclass
class JobOptions:
    chapter_selection: str = "todos"  # string accepted by parse_chapter_selection
    translate_to_pt: bool = False
    force_restart: bool = False
    max_workers: Optional[int] = None  # defaults to MAX_WORKERS (env override) when None


@dataclass
class JobCallbacks:
    log: Callable[[str], None] = print
    on_progress: Callable[[int, int], None] = field(default=lambda done, total: None)
    should_cancel: Callable[[], bool] = field(default=lambda: False)


def _translate_and_cache_chapter(slug: str, chapter: Chapter, lang: str = TRANSLATION_LANG) -> bool:
    if storage.load_chapter(slug, chapter.number, lang=lang) is not None:
        return True
    try:
        translated = translator.translate_chapter(chapter, target=lang)
    except Exception:  # noqa: BLE001 - unofficial translation API, errors vary widely
        return False
    storage.save_chapter(slug, translated, lang=lang)
    return True


def _finalize_translation(slug: str, lang: str = TRANSLATION_LANG) -> bool:
    """Sweep pass run before building the translated epub: retries the meta
    info and any chapters whose translation failed or was never attempted,
    without re-touching what's already cached."""
    ok = True
    if storage.load_meta(slug, lang) is None:
        meta = storage.load_meta(slug)
        if meta is not None:
            try:
                storage.save_meta(translator.translate_novel_info(meta, target=lang), lang=lang)
            except Exception:  # noqa: BLE001 - unofficial translation API
                ok = False

    for chapter in storage.load_all_chapters(slug):
        if not _translate_and_cache_chapter(slug, chapter, lang):
            ok = False
    return ok


def _download_cover(session: requests.Session, slug: str, cover_url: str) -> None:
    if not cover_url:
        return
    extension = ".jpg"
    for candidate in (".jpg", ".jpeg", ".png", ".webp"):
        if cover_url.lower().split("?")[0].endswith(candidate):
            extension = candidate
            break
    response = get_with_retry(session, cover_url)
    storage.save_cover(slug, response.content, extension)


# ---------------------------------------------------------------------------
# Sequential mode: used as a fallback when the total chapter count can't be
# determined, so chapter URLs must be discovered one at a time by following
# each page's "next chapter" link.
# ---------------------------------------------------------------------------


def _run_sequential_download(
    extractor,
    slug: str,
    next_url: Optional[str],
    start_number: int,
    target_count: Optional[int],
    translate_to_pt: bool,
    callbacks: JobCallbacks,
) -> None:
    number = start_number
    current_url = next_url

    while current_url and (target_count is None or number <= target_count):
        if callbacks.should_cancel():
            storage.save_progress(
                slug,
                {
                    "mode": "sequential",
                    "requested_count": target_count,
                    "last_number": number - 1,
                    "next_url": current_url,
                    "completed": False,
                    "translate": translate_to_pt,
                },
            )
            raise JobCancelled(f"Download de '{slug}' cancelado; progresso salvo.")

        try:
            chapter = extractor.fetch_chapter(current_url, number)
        except (requests.RequestException, ChapterNotFound) as exc:
            storage.save_progress(
                slug,
                {
                    "mode": "sequential",
                    "requested_count": target_count,
                    "last_number": number - 1,
                    "next_url": current_url,
                    "completed": False,
                    "translate": translate_to_pt,
                },
            )
            raise JobError(
                f"Erro ao baixar o capítulo {number}: {exc}. Progresso salvo — "
                "rode novamente com o mesmo link para continuar."
            ) from exc

        storage.save_chapter(slug, chapter)
        if translate_to_pt:
            _translate_and_cache_chapter(slug, chapter, TRANSLATION_LANG)
        completed = chapter.next_url is None
        storage.save_progress(
            slug,
            {
                "mode": "sequential",
                "requested_count": target_count,
                "last_number": number,
                "next_url": chapter.next_url,
                "completed": completed,
                "translate": translate_to_pt,
            },
        )
        callbacks.log(f"Capítulo {number} baixado: {chapter.title}")
        callbacks.on_progress(number, target_count or number)

        number += 1
        current_url = chapter.next_url


# ---------------------------------------------------------------------------
# Numbered mode: used whenever the extractor knows both the total chapter
# count and how to build a chapter URL directly from its number. This lets us
# download chapters concurrently instead of one at a time.
# ---------------------------------------------------------------------------


def _save_numbered_progress(
    slug: str,
    requested_numbers: list[int],
    completed_numbers: set[int],
    completed: bool = False,
    translate_to_pt: bool = False,
) -> None:
    storage.save_progress(
        slug,
        {
            "mode": "numbered",
            "requested_numbers": requested_numbers,
            "completed_numbers": sorted(completed_numbers),
            "completed": completed,
            "translate": translate_to_pt,
        },
    )


def _run_numbered_download(
    extractor,
    slug: str,
    requested_numbers: list[int],
    completed_numbers: set[int],
    translate_to_pt: bool,
    callbacks: JobCallbacks,
    max_workers: Optional[int] = None,
) -> None:
    pending = [n for n in requested_numbers if n not in completed_numbers]
    total = len(requested_numbers)
    workers = max_workers or MAX_WORKERS

    if not pending:
        _save_numbered_progress(
            slug, requested_numbers, completed_numbers, completed=True, translate_to_pt=translate_to_pt
        )
        return

    callbacks.log(f"Baixando {len(pending)} capítulo(s) com até {workers} downloads em paralelo...")

    lock = threading.Lock()
    failures: list[tuple[int, str]] = []

    def worker(number: int):
        url = extractor.chapter_url_for_number(slug, number)
        try:
            chapter = extractor.fetch_chapter(url, number)
        except ChapterNotFound:
            return "not_found", number, None
        except requests.RequestException as exc:
            return "error", number, str(exc)
        return "ok", number, chapter

    pool = ThreadPoolExecutor(max_workers=workers)
    futures = {pool.submit(worker, number): number for number in pending}

    try:
        for future in as_completed(futures):
            if callbacks.should_cancel():
                pool.shutdown(wait=False, cancel_futures=True)
                _save_numbered_progress(
                    slug, requested_numbers, completed_numbers, translate_to_pt=translate_to_pt
                )
                raise JobCancelled(f"Download de '{slug}' cancelado; progresso salvo.")

            status, number, payload = future.result()
            if status == "ok":
                storage.save_chapter(slug, payload)
                if translate_to_pt:
                    # Translated in the main thread (not in `worker`) so calls to
                    # the free translation endpoint stay serialized instead of
                    # running with the same concurrency as the downloads.
                    _translate_and_cache_chapter(slug, payload, TRANSLATION_LANG)
                with lock:
                    completed_numbers.add(number)
                    _save_numbered_progress(
                        slug, requested_numbers, completed_numbers, translate_to_pt=translate_to_pt
                    )
                callbacks.log(f"Capítulo {number} baixado: {payload.title} ({len(completed_numbers)}/{total})")
                callbacks.on_progress(len(completed_numbers), total)
            elif status == "not_found":
                with lock:
                    completed_numbers.add(number)
                    _save_numbered_progress(
                        slug, requested_numbers, completed_numbers, translate_to_pt=translate_to_pt
                    )
                callbacks.log(f"Capítulo {number}: não encontrado no site (ignorado).")
                callbacks.on_progress(len(completed_numbers), total)
            else:
                with lock:
                    failures.append((number, payload))
    except JobCancelled:
        raise
    except BaseException:
        pool.shutdown(wait=False, cancel_futures=True)
        raise

    pool.shutdown(wait=True)

    if failures:
        _save_numbered_progress(slug, requested_numbers, completed_numbers, translate_to_pt=translate_to_pt)
        failed_numbers = sorted(n for n, _ in failures)
        raise JobError(
            f"{len(failures)} capítulo(s) falharam mesmo após tentativas: {failed_numbers}. "
            "O site pode estar bloqueando o acesso automatizado. O progresso foi salvo — "
            "rode novamente mais tarde com o mesmo link para tentar baixar o que falta."
        )

    _save_numbered_progress(
        slug, requested_numbers, completed_numbers, completed=True, translate_to_pt=translate_to_pt
    )


def _build_and_report(slug: str, translate_to_pt: bool, callbacks: JobCallbacks) -> str:
    callbacks.log("Gerando epub...")
    path = epub_builder.build_epub(slug)
    callbacks.log(f"Concluído! Epub salvo em: {path}")

    if translate_to_pt:
        callbacks.log("Finalizando traduções pendentes...")
        if _finalize_translation(slug, TRANSLATION_LANG):
            pt_path = epub_builder.build_epub(slug, lang=TRANSLATION_LANG)
            callbacks.log(f"Epub traduzido salvo em: {pt_path}")
        else:
            callbacks.log(
                "Alguns capítulos não puderam ser traduzidos. Rode novamente com o "
                "mesmo link para tentar completar a tradução e gerar o epub traduzido."
            )

    return path


def run_job(
    url: str,
    options: JobOptions,
    callbacks: Optional[JobCallbacks] = None,
    prefetched_novel_info=None,
) -> str:
    """Run the full pipeline for one novel: resolve the extractor, decide
    whether to resume/restart/just-rebuild, download chapters, translate if
    requested, and build the epub. Returns the epub path.

    `prefetched_novel_info` lets a caller that already fetched the novel's
    info (e.g. to show a chapter-count prompt) pass it in so it isn't fetched
    twice; only used for a fresh (non-resume, non-rebuild) download.

    Raises JobError on unrecoverable failures, JobCancelled if
    callbacks.should_cancel() fires mid-job (progress is saved either way).
    """
    callbacks = callbacks or JobCallbacks()

    extractor = get_extractor_for_url(url)
    if extractor is None:
        raise JobError(f"Site não suportado: {url}")

    slug = extractor.slug_from_url(url)

    if options.force_restart:
        storage.reset_novel(slug)

    existing_progress = storage.load_progress(slug)
    existing_meta = storage.load_meta(slug)

    if existing_progress and existing_meta and not existing_progress.get("completed"):
        # Resume an interrupted download using the same options it was
        # started with, so a job re-added to the queue behaves consistently.
        translate_to_pt = existing_progress.get("translate", options.translate_to_pt)
        mode = existing_progress.get("mode", "sequential")
        callbacks.log(f"Retomando download em andamento de '{existing_meta.title}'...")
        if mode == "numbered":
            requested_numbers = existing_progress["requested_numbers"]
            completed_numbers = set(existing_progress["completed_numbers"])
            _run_numbered_download(
                extractor, slug, requested_numbers, completed_numbers, translate_to_pt, callbacks,
                max_workers=options.max_workers,
            )
        else:
            target_count = existing_progress.get("requested_count")
            start_number = existing_progress["last_number"] + 1
            next_url = existing_progress["next_url"]
            _run_sequential_download(
                extractor, slug, next_url, start_number, target_count, translate_to_pt, callbacks
            )
        return _build_and_report(slug, translate_to_pt, callbacks)

    if existing_progress and existing_progress.get("completed") and existing_meta:
        # Already fully downloaded: just make sure the epub exists, don't
        # re-download anything.
        translate_to_pt = existing_progress.get("translate", options.translate_to_pt)
        callbacks.log(f"'{existing_meta.title}' já foi baixada por completo anteriormente.")
        return _build_and_report(slug, translate_to_pt, callbacks)

    if prefetched_novel_info is not None:
        novel_info = prefetched_novel_info
    else:
        callbacks.log("Buscando informações da novel...")
        try:
            novel_info = extractor.fetch_novel_info(url)
        except requests.RequestException as exc:
            raise JobError(f"Erro ao acessar a novel: {exc}") from exc

    callbacks.log(f"Título: {novel_info.title}")
    translate_to_pt = options.translate_to_pt

    storage.save_meta(novel_info)
    if translate_to_pt:
        try:
            storage.save_meta(
                translator.translate_novel_info(novel_info, target=TRANSLATION_LANG),
                lang=TRANSLATION_LANG,
            )
        except Exception as exc:  # noqa: BLE001 - unofficial translation API, errors vary widely
            callbacks.log(f"Aviso: não foi possível traduzir os dados da novel agora ({exc}).")

    callbacks.log("Baixando capa...")
    try:
        _download_cover(extractor.session, slug, novel_info.cover_url)
    except requests.RequestException as exc:
        callbacks.log(f"Aviso: não foi possível baixar a capa ({exc}). Continuando sem capa.")

    can_go_parallel = bool(novel_info.total_chapters) and extractor.chapter_url_for_number(
        slug, 1
    ) is not None

    if can_go_parallel:
        requested_numbers = parse_chapter_selection(options.chapter_selection, novel_info.total_chapters)
        completed_numbers: set[int] = set()
        _save_numbered_progress(slug, requested_numbers, completed_numbers, translate_to_pt=translate_to_pt)
        _run_numbered_download(
            extractor, slug, requested_numbers, completed_numbers, translate_to_pt, callbacks,
            max_workers=options.max_workers,
        )
    else:
        callbacks.log(
            "Não foi possível determinar o total de capítulos ou a URL direta de "
            "cada capítulo; baixando no modo sequencial (um capítulo por vez)."
        )
        target_count = None
        raw_selection = options.chapter_selection.strip().lower()
        if raw_selection not in ("", "todos", "all", "tudo"):
            try:
                target_count = int(raw_selection)
            except ValueError:
                target_count = None
        next_url = novel_info.first_chapter_url
        storage.save_progress(
            slug,
            {
                "mode": "sequential",
                "requested_count": target_count,
                "last_number": 0,
                "next_url": next_url,
                "completed": False,
                "translate": translate_to_pt,
            },
        )
        callbacks.log("Iniciando download dos capítulos...")
        _run_sequential_download(extractor, slug, next_url, 1, target_count, translate_to_pt, callbacks)

    return _build_and_report(slug, translate_to_pt, callbacks)
