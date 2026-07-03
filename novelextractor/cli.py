from __future__ import annotations

import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional

import requests

from . import epub_builder, storage
from .extractors import get_extractor_for_url, supported_sites
from .http_client import ChapterNotFound, get_with_retry, make_session
from .models import NovelInfo
from .selection import parse_chapter_selection

CHAPTER_DELAY_SECONDS = 1.0
MAX_WORKERS = int(os.environ.get("NOVEL_EXTRACTOR_WORKERS", "4"))


def ask(prompt: str) -> str:
    return input(prompt).strip()


def ask_yes_no(prompt: str, default_yes: bool = True) -> bool:
    suffix = " [S/n] " if default_yes else " [s/N] "
    answer = ask(prompt + suffix).lower()
    if not answer:
        return default_yes
    return answer.startswith("s") or answer.startswith("y")


def ask_target_count(total_chapters: Optional[int]) -> Optional[int]:
    """Fallback prompt used only when the total chapter count is unknown
    (so we can't offer range/list selection and must crawl sequentially)."""
    hint = f" (disponível: {total_chapters})" if total_chapters else ""
    while True:
        raw = ask(
            f"Quantos capítulos deseja baixar{hint}? "
            "(Enter ou 'todos' para baixar tudo): "
        ).lower()
        if raw in ("", "todos", "all"):
            return None
        if raw.isdigit() and int(raw) > 0:
            return int(raw)
        print("Entrada inválida. Digite um número maior que zero, ou deixe em branco para 'todos'.")


def ask_chapter_selection(total_chapters: int) -> list[int]:
    while True:
        raw = ask(
            f"Quais capítulos deseja baixar (1-{total_chapters})?\n"
            "  Exemplos: '50' | '10-100' | '1,5,20-30' | 'todos'\n> "
        )
        try:
            return parse_chapter_selection(raw, total_chapters)
        except ValueError as exc:
            print(f"{exc}\n")


def download_cover(session: requests.Session, slug: str, cover_url: str) -> None:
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


def run_sequential_download_loop(
    extractor,
    slug: str,
    next_url: Optional[str],
    start_number: int,
    target_count: Optional[int],
) -> None:
    number = start_number
    current_url = next_url

    try:
        while current_url and (target_count is None or number <= target_count):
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
                    },
                )
                print(f"\nErro ao baixar o capítulo {number}: {exc}")
                print(
                    "O progresso foi salvo. Execute o programa novamente com o mesmo "
                    "link da novel para continuar de onde parou."
                )
                sys.exit(1)

            storage.save_chapter(slug, chapter)
            completed = chapter.next_url is None
            storage.save_progress(
                slug,
                {
                    "mode": "sequential",
                    "requested_count": target_count,
                    "last_number": number,
                    "next_url": chapter.next_url,
                    "completed": completed,
                },
            )
            print(f"Capítulo {number} baixado: {chapter.title}")

            number += 1
            current_url = chapter.next_url
            if current_url:
                time.sleep(CHAPTER_DELAY_SECONDS)
    except KeyboardInterrupt:
        storage.save_progress(
            slug,
            {
                "mode": "sequential",
                "requested_count": target_count,
                "last_number": number - 1,
                "next_url": current_url,
                "completed": False,
            },
        )
        print(
            "\nDownload interrompido. O progresso foi salvo — execute o programa "
            "novamente com o mesmo link para continuar de onde parou."
        )
        sys.exit(1)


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
) -> None:
    storage.save_progress(
        slug,
        {
            "mode": "numbered",
            "requested_numbers": requested_numbers,
            "completed_numbers": sorted(completed_numbers),
            "completed": completed,
        },
    )


def run_numbered_download(
    extractor,
    slug: str,
    requested_numbers: list[int],
    completed_numbers: set[int],
) -> None:
    pending = [n for n in requested_numbers if n not in completed_numbers]
    total = len(requested_numbers)

    if not pending:
        _save_numbered_progress(slug, requested_numbers, completed_numbers, completed=True)
        return

    print(f"Baixando {len(pending)} capítulo(s) com até {MAX_WORKERS} downloads em paralelo...\n")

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

    pool = ThreadPoolExecutor(max_workers=MAX_WORKERS)
    futures = {pool.submit(worker, number): number for number in pending}

    try:
        for future in as_completed(futures):
            status, number, payload = future.result()
            if status == "ok":
                storage.save_chapter(slug, payload)
                with lock:
                    completed_numbers.add(number)
                    _save_numbered_progress(slug, requested_numbers, completed_numbers)
                print(f"Capítulo {number} baixado: {payload.title} ({len(completed_numbers)}/{total})")
            elif status == "not_found":
                with lock:
                    completed_numbers.add(number)
                    _save_numbered_progress(slug, requested_numbers, completed_numbers)
                print(f"Capítulo {number}: não encontrado no site (ignorado).")
            else:
                with lock:
                    failures.append((number, payload))
    except KeyboardInterrupt:
        pool.shutdown(wait=False, cancel_futures=True)
        _save_numbered_progress(slug, requested_numbers, completed_numbers)
        print(
            "\nInterrompido. O progresso foi salvo — execute o programa novamente "
            "com o mesmo link para continuar de onde parou."
        )
        sys.exit(1)

    pool.shutdown(wait=True)

    if failures:
        _save_numbered_progress(slug, requested_numbers, completed_numbers)
        failed_numbers = sorted(n for n, _ in failures)
        print(f"\n{len(failures)} capítulo(s) falharam mesmo após tentativas: {failed_numbers}")
        print(
            "O site pode estar bloqueando o acesso automatizado. O progresso foi "
            "salvo — execute o programa novamente mais tarde com o mesmo link para "
            "tentar baixar o que falta."
        )
        sys.exit(1)

    _save_numbered_progress(slug, requested_numbers, completed_numbers, completed=True)


def build_and_report(slug: str) -> None:
    print("\nGerando epub...")
    path = epub_builder.build_epub(slug)
    print(f"\nConcluído! Epub salvo em: {path}")
    print("Envie esse arquivo para o seu Kindle (Send to Kindle / e-mail / USB).")


def main() -> None:
    print("=== Novel Extractor -> EPUB ===")
    print("Sites suportados:", ", ".join(supported_sites()))

    if len(sys.argv) > 1:
        url = sys.argv[1].strip()
    else:
        url = ask("Cole o link da novel: ")

    extractor = get_extractor_for_url(url)
    if extractor is None:
        print("Este site não é suportado ainda.")
        print("Sites disponíveis no momento:", ", ".join(supported_sites()))
        sys.exit(1)

    slug = extractor.slug_from_url(url)
    existing_progress = storage.load_progress(slug)
    existing_meta = storage.load_meta(slug)

    if existing_progress and existing_meta and not existing_progress.get("completed"):
        mode = existing_progress.get("mode", "sequential")
        print(f"\nFoi encontrado um download em andamento para '{existing_meta.title}'.")
        if ask_yes_no("Deseja continuar de onde parou?", default_yes=True):
            if mode == "numbered":
                requested_numbers = existing_progress["requested_numbers"]
                completed_numbers = set(existing_progress["completed_numbers"])
                run_numbered_download(extractor, slug, requested_numbers, completed_numbers)
            else:
                target_count = existing_progress.get("requested_count")
                start_number = existing_progress["last_number"] + 1
                next_url = existing_progress["next_url"]
                print("\nContinuando download... (Ctrl+C para interromper com segurança)\n")
                run_sequential_download_loop(extractor, slug, next_url, start_number, target_count)
            build_and_report(slug)
            return
        if ask_yes_no(
            "Isso vai apagar o progresso salvo e recomeçar do zero. Confirma?",
            default_yes=False,
        ):
            storage.reset_novel(slug)
        else:
            print("Operação cancelada.")
            sys.exit(0)
    elif existing_progress and existing_progress.get("completed") and existing_meta:
        print(f"\n'{existing_meta.title}' já foi baixada por completo anteriormente.")
        if ask_yes_no("Deseja apenas gerar o epub novamente com os capítulos salvos?", default_yes=True):
            path = epub_builder.build_epub(slug)
            print(f"\nEpub gerado em: {path}")
            sys.exit(0)
        if ask_yes_no("Deseja apagar tudo e baixar novamente do zero?", default_yes=False):
            storage.reset_novel(slug)
        else:
            print("Operação cancelada.")
            sys.exit(0)

    print("\nBuscando informações da novel...")
    try:
        novel_info = extractor.fetch_novel_info(url)
    except requests.RequestException as exc:
        print(f"Erro ao acessar a novel: {exc}")
        sys.exit(1)

    print(f"Título: {novel_info.title}")
    print(f"Autor: {novel_info.author}")
    if novel_info.total_chapters:
        print(f"Capítulos disponíveis: {novel_info.total_chapters}")

    storage.save_meta(novel_info)
    print("Baixando capa...")
    try:
        download_cover(extractor.session, slug, novel_info.cover_url)
    except requests.RequestException as exc:
        print(f"Aviso: não foi possível baixar a capa ({exc}). Continuando sem capa.")

    can_go_parallel = bool(novel_info.total_chapters) and extractor.chapter_url_for_number(
        slug, 1
    ) is not None

    print()
    if can_go_parallel:
        requested_numbers = ask_chapter_selection(novel_info.total_chapters)
        completed_numbers: set[int] = set()
        _save_numbered_progress(slug, requested_numbers, completed_numbers)
        run_numbered_download(extractor, slug, requested_numbers, completed_numbers)
    else:
        print(
            "Não foi possível determinar o total de capítulos ou a URL direta de "
            "cada capítulo; baixando no modo sequencial (um capítulo por vez)."
        )
        target_count = ask_target_count(novel_info.total_chapters)
        next_url = novel_info.first_chapter_url
        storage.save_progress(
            slug,
            {
                "mode": "sequential",
                "requested_count": target_count,
                "last_number": 0,
                "next_url": next_url,
                "completed": False,
            },
        )
        print("\nIniciando download dos capítulos... (Ctrl+C para interromper com segurança)\n")
        run_sequential_download_loop(extractor, slug, next_url, 1, target_count)

    build_and_report(slug)


if __name__ == "__main__":
    main()
