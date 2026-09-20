from __future__ import annotations

import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable, Optional

import requests

from . import epub_builder, storage, translator
from .extractors import get_extractor_for_url
from .http_client import ChapterLocked, ChapterNotFound, EmptyChapterError, get_with_retry
from .models import Chapter
from .selection import parse_chapter_selection

TRANSLATION_LANG = "pt"
# None unless the user explicitly set it — needed to give an explicit env var
# precedence over an extractor's own default_workers, while an unset env var
# still falls behind it.
_WORKERS_ENV_OVERRIDE = os.environ.get("NOVEL_EXTRACTOR_WORKERS")
MAX_WORKERS = int(_WORKERS_ENV_OVERRIDE) if _WORKERS_ENV_OVERRIDE else 6
# Free Google Translate endpoint tolerated 8 concurrent requests with zero
# failures in testing; kept a bit under that for sustained, hours-long runs.
TRANSLATE_WORKERS = int(os.environ.get("NOVEL_EXTRACTOR_TRANSLATE_WORKERS", "6"))


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "volume"


def _resolve_chapter_manifest(
    extractor, url: str
) -> tuple[Optional[list[str]], dict[int, str], set[int]]:
    """Fetch the chapter listing via the richer fetch_chapter_manifest when the
    extractor supports it (URLs + per-chapter volume title + locked flag all
    from one parse), falling back to the plain fetch_chapter_list otherwise.
    Returns (urls_in_reading_order, {number: volume_title}, {locked numbers})."""
    manifest = extractor.fetch_chapter_manifest(url)
    if manifest is not None:
        urls = [entry.url for entry in manifest]
        volumes = {
            number: entry.volume_title
            for number, entry in enumerate(manifest, start=1)
            if entry.volume_title
        }
        locked = {number for number, entry in enumerate(manifest, start=1) if entry.locked}
        return urls, volumes, locked

    return extractor.fetch_chapter_list(url), {}, set()


def _resolve_workers(extractor, max_workers: Optional[int]) -> int:
    """Precedence: explicit JobOptions.max_workers > explicit
    NOVEL_EXTRACTOR_WORKERS env var > the extractor's own default_workers
    (tuned per site) > the hardcoded fallback."""
    if max_workers:
        return max_workers
    if _WORKERS_ENV_OVERRIDE:
        return int(_WORKERS_ENV_OVERRIDE)
    return getattr(extractor, "default_workers", None) or MAX_WORKERS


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
    on_title: Callable[[str], None] = field(default=lambda title: None)


def _translate_and_cache_chapter(slug: str, chapter: Chapter, lang: str = TRANSLATION_LANG) -> bool:
    if storage.load_chapter(slug, chapter.number, lang=lang) is not None:
        return True
    try:
        translated = translator.translate_chapter(chapter, target=lang)
    except Exception:  # noqa: BLE001 - unofficial translation API, errors vary widely
        return False
    storage.save_chapter(slug, translated, lang=lang)
    return True


def _finalize_translation(slug: str, callbacks: JobCallbacks, lang: str = TRANSLATION_LANG) -> bool:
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

    pending = [
        chapter
        for chapter in storage.load_all_chapters(slug)
        if storage.load_chapter(slug, chapter.number, lang=lang) is None
    ]
    if pending:
        callbacks.log(f"Traduzindo {len(pending)} capítulo(s) pendente(s)...")
        with ThreadPoolExecutor(max_workers=TRANSLATE_WORKERS) as pool:
            futures = {pool.submit(_translate_and_cache_chapter, slug, c, lang): c for c in pending}
            for future in as_completed(futures):
                chapter = futures[future]
                success = future.result()
                callbacks.log(
                    f"Capítulo {chapter.number} traduzido."
                    if success
                    else f"Capítulo {chapter.number}: falha ao traduzir."
                )
                ok = ok and success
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


def _repair_empty_chapters(extractor, slug: str, callbacks: JobCallbacks) -> None:
    """Re-download chapters that were saved without any content (the site served
    a block page with HTTP 200 before that was detected) and drop their stale
    translations so the finalize sweep re-translates them. Runs before every
    epub build, so libraries downloaded by older versions get fixed too."""
    broken = [c for c in storage.load_all_chapters(slug) if not c.paragraphs]

    # Translations saved empty (translated from an already-empty original) are
    # stale even when the original is about to be repaired — always drop them.
    for chapter in storage.load_all_chapters(slug, lang=TRANSLATION_LANG):
        if not chapter.paragraphs:
            storage.chapter_path(slug, chapter.number, lang=TRANSLATION_LANG).unlink(missing_ok=True)

    if not broken:
        return

    callbacks.log(f"{len(broken)} capítulo(s) salvos sem conteúdo; baixando novamente...")
    failures: list[int] = []

    def worker(chapter: Chapter) -> Chapter:
        url = extractor.chapter_url_for_number(slug, chapter.number) or chapter.url
        return extractor.fetch_chapter(url, chapter.number)

    pool = ThreadPoolExecutor(max_workers=_resolve_workers(extractor, None))
    futures = {pool.submit(worker, chapter): chapter for chapter in broken}
    try:
        for future in as_completed(futures):
            if callbacks.should_cancel():
                pool.shutdown(wait=False, cancel_futures=True)
                raise JobCancelled(f"Job de '{slug}' cancelado; progresso salvo.")
            chapter = futures[future]
            try:
                fixed = future.result()
            except ChapterNotFound:
                # The chapter no longer exists on the site; the empty file only
                # produces a blank page, so remove it instead of keeping it.
                storage.chapter_path(slug, chapter.number).unlink(missing_ok=True)
                callbacks.log(f"Capítulo {chapter.number} não existe mais no site; removido.")
            except (requests.RequestException, EmptyChapterError):
                failures.append(chapter.number)
            else:
                storage.save_chapter(slug, fixed)
                callbacks.log(f"Capítulo {chapter.number} recuperado: {fixed.title}")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    if failures:
        raise JobError(
            f"{len(failures)} capítulo(s) continuam sem conteúdo: {sorted(failures)}. "
            "O site pode estar bloqueando o acesso agora. Rode novamente com o mesmo "
            "link mais tarde para recuperá-los."
        )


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
        except (requests.RequestException, ChapterNotFound, EmptyChapterError, ChapterLocked) as exc:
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
    chapter_urls: Optional[dict[int, str]] = None,
    locked_numbers: Optional[set[int]] = None,
) -> None:
    pending = [n for n in requested_numbers if n not in completed_numbers]
    total = len(requested_numbers)
    workers = _resolve_workers(extractor, max_workers)

    if not pending:
        _save_numbered_progress(
            slug, requested_numbers, completed_numbers, completed=True, translate_to_pt=translate_to_pt
        )
        return

    callbacks.log(f"Baixando {len(pending)} capítulo(s) com até {workers} downloads em paralelo...")

    lock = threading.Lock()
    failures: list[tuple[int, str]] = []

    def worker(number: int):
        url = (chapter_urls or {}).get(number) or extractor.chapter_url_for_number(slug, number)
        if locked_numbers and number in locked_numbers:
            # Known locked/paywalled from the site's own listing metadata —
            # skip without even trying to fetch it.
            return "locked", number, url
        if url is None:
            return "error", number, "URL do capítulo desconhecida"
        try:
            chapter = extractor.fetch_chapter(url, number)
        except ChapterNotFound:
            return "not_found", number, None
        except ChapterLocked:
            return "locked", number, url
        except (requests.RequestException, EmptyChapterError) as exc:
            return "error", number, str(exc)
        return "ok", number, chapter

    pool = ThreadPoolExecutor(max_workers=workers)
    futures = {pool.submit(worker, number): number for number in pending}

    # Translations run in their own small pool so they overlap with the
    # downloads instead of serializing behind them, while still keeping the
    # concurrency against the free translation endpoint low.
    translate_pool = ThreadPoolExecutor(max_workers=TRANSLATE_WORKERS) if translate_to_pt else None
    translate_futures = []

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
                if translate_pool is not None:
                    callbacks.log(f"Traduzindo capítulo {number}...")
                    translate_futures.append(
                        translate_pool.submit(_translate_and_cache_chapter, slug, payload, TRANSLATION_LANG)
                    )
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
            elif status == "locked":
                # Paywalled chapter: skip entirely — not saved, not in the epub,
                # not translated — but marked completed so it isn't retried forever.
                with lock:
                    completed_numbers.add(number)
                    _save_numbered_progress(
                        slug, requested_numbers, completed_numbers, translate_to_pt=translate_to_pt
                    )
                callbacks.log(f"Capítulo {number}: bloqueado no site (conteúdo pago); ignorado.")
                callbacks.on_progress(len(completed_numbers), total)
            else:
                with lock:
                    failures.append((number, payload))
    except JobCancelled:
        if translate_pool is not None:
            # Cancelled translations are retried by the finalize sweep later.
            translate_pool.shutdown(wait=False, cancel_futures=True)
        raise
    except BaseException:
        pool.shutdown(wait=False, cancel_futures=True)
        if translate_pool is not None:
            translate_pool.shutdown(wait=False, cancel_futures=True)
        raise

    pool.shutdown(wait=True)

    if failures:
        failed_numbers = sorted(n for n, _ in failures)
        if not completed_numbers:
            # Nothing at all succeeded this run — there's no partial epub to
            # fall back to either, so this is still a hard failure.
            if translate_pool is not None:
                translate_pool.shutdown(wait=False, cancel_futures=True)
            _save_numbered_progress(slug, requested_numbers, completed_numbers, translate_to_pt=translate_to_pt)
            raise JobError(
                f"{len(failures)} capítulo(s) falharam mesmo após tentativas: {failed_numbers}. "
                "O site pode estar bloqueando o acesso automatizado. O progresso foi salvo — "
                "rode novamente mais tarde com o mesmo link para tentar baixar o que falta."
            )
        # Some chapters failed permanently but most succeeded — don't block
        # the epub for the whole novel over a handful of stuck chapters.
        # completed stays False so a future run retries just these numbers;
        # the epub is still built from everything that did succeed below.
        callbacks.log(
            f"Aviso: {len(failures)} capítulo(s) não puderam ser baixados mesmo após tentativas "
            f"({failed_numbers}) e ficarão de fora do epub por enquanto. Rode novamente mais "
            "tarde com o mesmo link para tentar recuperá-los."
        )
        _save_numbered_progress(slug, requested_numbers, completed_numbers, translate_to_pt=translate_to_pt)
    else:
        _save_numbered_progress(
            slug, requested_numbers, completed_numbers, completed=True, translate_to_pt=translate_to_pt
        )

    if translate_pool is not None:
        remaining = sum(1 for f in translate_futures if not f.done())
        if remaining:
            callbacks.log(f"Aguardando {remaining} tradução(ões) em andamento...")
        for future in as_completed(translate_futures):
            if callbacks.should_cancel():
                translate_pool.shutdown(wait=False, cancel_futures=True)
                raise JobCancelled(f"Download de '{slug}' cancelado; progresso salvo.")
            future.result()
        translate_pool.shutdown(wait=True)


def _group_chapters_by_volume(slug: str, chapter_volumes: dict[int, str]) -> list[tuple[str, set[int]]]:
    """Group this novel's downloaded chapter numbers by volume, in the order
    each volume first appears. Only chapters actually downloaded so far are
    considered — chapter_volumes maps the whole site listing, but a given run
    may have requested just a subset, and volumes with nothing downloaded yet
    shouldn't get an (empty, failing) EPUB build attempt. Chapters with no
    assigned volume (a site reporting volumes only for some of its chapters)
    are kept together as a trailing group instead of silently vanishing."""
    downloaded_numbers = {c.number for c in storage.load_all_chapters(slug)}

    order: list[str] = []
    numbers_by_volume: dict[str, list[int]] = {}
    for number in sorted(chapter_volumes):
        if number not in downloaded_numbers:
            continue
        title = chapter_volumes[number]
        if title not in numbers_by_volume:
            numbers_by_volume[title] = []
            order.append(title)
        numbers_by_volume[title].append(number)

    ungrouped = sorted(downloaded_numbers - set(chapter_volumes))
    if ungrouped:
        numbers_by_volume["Outros capítulos"] = ungrouped
        order.append("Outros capítulos")

    return [(title, set(numbers_by_volume[title])) for title in order]


def _build_and_report_by_volume(
    slug: str, translate_to_pt: bool, callbacks: JobCallbacks, chapter_volumes: dict[int, str]
) -> str:
    groups = _group_chapters_by_volume(slug, chapter_volumes)
    callbacks.log(f"Gerando {len(groups)} epub(s) (um por volume)...")

    last_path = ""
    for index, (title, numbers) in enumerate(groups, start=1):
        file_suffix = f"-{index:02d}-{_slugify(title)}"
        path = epub_builder.build_epub(
            slug, chapter_numbers=numbers, title_suffix=f" — {title}", file_suffix=file_suffix
        )
        callbacks.log(f"Epub do volume '{title}' salvo em: {path}")
        last_path = path

    if translate_to_pt:
        callbacks.log("Finalizando traduções pendentes...")
        if _finalize_translation(slug, callbacks, TRANSLATION_LANG):
            for index, (title, numbers) in enumerate(groups, start=1):
                file_suffix = f"-{index:02d}-{_slugify(title)}"
                pt_path = epub_builder.build_epub(
                    slug,
                    lang=TRANSLATION_LANG,
                    chapter_numbers=numbers,
                    title_suffix=f" — {title}",
                    file_suffix=file_suffix,
                )
                callbacks.log(f"Epub traduzido do volume '{title}' salvo em: {pt_path}")
        else:
            callbacks.log(
                "Alguns capítulos não puderam ser traduzidos. Rode novamente com o "
                "mesmo link para tentar completar a tradução e gerar os epubs traduzidos."
            )

    return last_path


def _build_and_report(extractor, slug: str, translate_to_pt: bool, callbacks: JobCallbacks) -> str:
    _repair_empty_chapters(extractor, slug, callbacks)

    chapter_volumes = storage.load_chapter_volumes(slug)
    if chapter_volumes:
        return _build_and_report_by_volume(slug, translate_to_pt, callbacks, chapter_volumes)

    callbacks.log("Gerando epub...")
    path = epub_builder.build_epub(slug)
    callbacks.log(f"Concluído! Epub salvo em: {path}")

    if translate_to_pt:
        callbacks.log("Finalizando traduções pendentes...")
        if _finalize_translation(slug, callbacks, TRANSLATION_LANG):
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

    if existing_progress and existing_meta and existing_progress.get("mode", "sequential") == "numbered":
        # Numbered/chapter-list mode: merge any newly requested chapters into
        # what was already requested, whether the previous run is still in
        # progress or was already marked completed. Without this, re-adding
        # the same novel with a wider selection (e.g. chapter "100" the first
        # time, "1-100" later) would silently keep whatever was downloaded
        # before — a prior narrower request being "completed" doesn't mean
        # the current, wider one is.
        translate_to_pt = existing_progress.get("translate", False) or options.translate_to_pt
        saved_chapter_urls = storage.load_chapter_urls(slug)
        total_for_selection = len(saved_chapter_urls) if saved_chapter_urls else existing_meta.total_chapters
        requested_numbers = list(existing_progress["requested_numbers"])
        if total_for_selection:
            new_numbers = set(parse_chapter_selection(options.chapter_selection, total_for_selection))
            extra = new_numbers - set(requested_numbers)
            if extra:
                requested_numbers = sorted(set(requested_numbers) | extra)
                callbacks.log(f"Seleção ampliada: {len(extra)} capítulo(s) novo(s) adicionados ao pedido.")
        completed_numbers = set(existing_progress["completed_numbers"])
        locked_numbers = storage.load_chapter_locked(slug)
        callbacks.on_title(existing_meta.title)
        if set(requested_numbers) <= completed_numbers:
            callbacks.log(f"'{existing_meta.title}' já foi baixada por completo anteriormente.")
        else:
            callbacks.log(f"Retomando download de '{existing_meta.title}'...")
        _run_numbered_download(
            extractor, slug, requested_numbers, completed_numbers, translate_to_pt, callbacks,
            max_workers=options.max_workers,
            chapter_urls=saved_chapter_urls,
            locked_numbers=locked_numbers,
        )
        return _build_and_report(extractor, slug, translate_to_pt, callbacks)

    if existing_progress and existing_meta and not existing_progress.get("completed"):
        # Resume an interrupted sequential download using the same options it
        # was started with, so a job re-added to the queue behaves consistently.
        translate_to_pt = existing_progress.get("translate", options.translate_to_pt)
        callbacks.on_title(existing_meta.title)
        callbacks.log(f"Retomando download em andamento de '{existing_meta.title}'...")
        target_count = existing_progress.get("requested_count")
        start_number = existing_progress["last_number"] + 1
        next_url = existing_progress["next_url"]
        _run_sequential_download(
            extractor, slug, next_url, start_number, target_count, translate_to_pt, callbacks
        )
        return _build_and_report(extractor, slug, translate_to_pt, callbacks)

    if existing_progress and existing_progress.get("completed") and existing_meta:
        # Already fully downloaded (sequential mode): just make sure the epub
        # exists, don't re-download anything.
        translate_to_pt = existing_progress.get("translate", options.translate_to_pt)
        callbacks.on_title(existing_meta.title)
        callbacks.log(f"'{existing_meta.title}' já foi baixada por completo anteriormente.")
        return _build_and_report(extractor, slug, translate_to_pt, callbacks)

    if prefetched_novel_info is not None:
        novel_info = prefetched_novel_info
    else:
        callbacks.log("Buscando informações da novel...")
        try:
            novel_info = extractor.fetch_novel_info(url)
        except requests.RequestException as exc:
            raise JobError(f"Erro ao acessar a novel: {exc}") from exc

    callbacks.on_title(novel_info.title)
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

    chapter_urls: Optional[dict[int, str]] = None
    locked_numbers: set[int] = set()
    if not can_go_parallel:
        # Sites without a predictable URL pattern may still expose the full
        # chapter list up front (e.g. a catalog page), which also enables the
        # parallel download path.
        try:
            listing, chapter_volumes, locked_numbers = _resolve_chapter_manifest(extractor, url)
        except requests.RequestException as exc:
            raise JobError(f"Erro ao buscar a lista de capítulos: {exc}") from exc
        if listing:
            chapter_urls = {number: chapter_url for number, chapter_url in enumerate(listing, start=1)}
            storage.save_chapter_urls(slug, chapter_urls)
            if chapter_volumes:
                storage.save_chapter_volumes(slug, chapter_volumes)
            if locked_numbers:
                storage.save_chapter_locked(slug, locked_numbers)
            can_go_parallel = True
            if novel_info.total_chapters and len(chapter_urls) < novel_info.total_chapters:
                callbacks.log(
                    f"Aviso: o site informa {novel_info.total_chapters} capítulo(s), mas a lista "
                    f"obtida trouxe apenas {len(chapter_urls)}. O catálogo pode estar incompleto "
                    "(paginação não suportada) — baixando o que foi encontrado."
                )

    if can_go_parallel:
        total_chapters = len(chapter_urls) if chapter_urls else novel_info.total_chapters
        requested_numbers = parse_chapter_selection(options.chapter_selection, total_chapters)
        completed_numbers: set[int] = set()
        _save_numbered_progress(slug, requested_numbers, completed_numbers, translate_to_pt=translate_to_pt)
        _run_numbered_download(
            extractor, slug, requested_numbers, completed_numbers, translate_to_pt, callbacks,
            max_workers=options.max_workers,
            chapter_urls=chapter_urls,
            locked_numbers=locked_numbers,
        )
    else:
        if not novel_info.first_chapter_url:
            raise JobError(
                "Não foi possível obter nem a lista de capítulos nem o link do primeiro "
                "capítulo desta novel; nada para baixar."
            )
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

    return _build_and_report(extractor, slug, translate_to_pt, callbacks)
