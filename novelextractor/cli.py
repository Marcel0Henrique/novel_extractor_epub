from __future__ import annotations

import sys
from typing import Optional

from . import jobs, storage
from .extractors import get_extractor_for_url, supported_sites


def ask(prompt: str) -> str:
    return input(prompt).strip()


def ask_yes_no(prompt: str, default_yes: bool = True) -> bool:
    suffix = " [S/n] " if default_yes else " [s/N] "
    answer = ask(prompt + suffix).lower()
    if not answer:
        return default_yes
    return answer.startswith("s") or answer.startswith("y")


def ask_target_count(total_chapters: Optional[int]) -> str:
    """Fallback prompt used only when the total chapter count is unknown
    (so we can't offer range/list selection and must crawl sequentially).
    Returns a JobOptions.chapter_selection-compatible string."""
    hint = f" (disponível: {total_chapters})" if total_chapters else ""
    while True:
        raw = ask(
            f"Quantos capítulos deseja baixar{hint}? "
            "(Enter ou 'todos' para baixar tudo): "
        ).lower()
        if raw in ("", "todos", "all"):
            return "todos"
        if raw.isdigit() and int(raw) > 0:
            return raw
        print("Entrada inválida. Digite um número maior que zero, ou deixe em branco para 'todos'.")


def ask_translate() -> bool:
    return ask_yes_no(
        "Deseja também gerar uma versão traduzida para português (via Google "
        "Tradutor)? Isso deixa o download mais lento",
        default_yes=False,
    )


def ask_chapter_selection(total_chapters: int) -> str:
    from .selection import parse_chapter_selection

    while True:
        raw = ask(
            f"Quais capítulos deseja baixar (1-{total_chapters})?\n"
            "  Deixe em branco (Enter) para baixar todos, ou informe um "
            "intervalo — ex: '50' | '10-100' | '1,5,20-30'\n> "
        )
        try:
            parse_chapter_selection(raw, total_chapters)
        except ValueError as exc:
            print(f"{exc}\n")
            continue
        return raw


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

    force_restart = False

    if existing_progress and existing_meta and not existing_progress.get("completed"):
        print(f"\nFoi encontrado um download em andamento para '{existing_meta.title}'.")
        if not ask_yes_no("Deseja continuar de onde parou?", default_yes=True):
            if ask_yes_no(
                "Isso vai apagar o progresso salvo e recomeçar do zero. Confirma?",
                default_yes=False,
            ):
                force_restart = True
            else:
                print("Operação cancelada.")
                sys.exit(0)
    elif existing_progress and existing_progress.get("completed") and existing_meta:
        print(f"\n'{existing_meta.title}' já foi baixada por completo anteriormente.")
        if ask_yes_no("Deseja apenas gerar o epub novamente com os capítulos salvos?", default_yes=True):
            force_restart = False
        elif ask_yes_no("Deseja apagar tudo e baixar novamente do zero?", default_yes=False):
            force_restart = True
        else:
            print("Operação cancelada.")
            sys.exit(0)

    chapter_selection = "todos"
    translate_to_pt = False
    novel_info = None

    # Only prompt for chapter selection / translation when this is a fresh
    # download (resuming or rebuilding reuses whatever was chosen originally).
    is_fresh_download = force_restart or not existing_progress
    if is_fresh_download:
        translate_to_pt = ask_translate()

        print("\nBuscando informações da novel...")
        import requests

        try:
            novel_info = extractor.fetch_novel_info(url)
        except requests.RequestException as exc:
            print(f"Erro ao acessar a novel: {exc}")
            sys.exit(1)

        print(f"Título: {novel_info.title}")
        print(f"Autor: {novel_info.author}")
        if novel_info.total_chapters:
            print(f"Capítulos disponíveis: {novel_info.total_chapters}")

        can_go_parallel = bool(novel_info.total_chapters) and extractor.chapter_url_for_number(
            slug, 1
        ) is not None

        print()
        if can_go_parallel:
            chapter_selection = ask_chapter_selection(novel_info.total_chapters)
        else:
            print(
                "Não foi possível determinar o total de capítulos ou a URL direta de "
                "cada capítulo; baixando no modo sequencial (um capítulo por vez)."
            )
            chapter_selection = ask_target_count(novel_info.total_chapters)

    options = jobs.JobOptions(
        chapter_selection=chapter_selection,
        translate_to_pt=translate_to_pt,
        force_restart=force_restart,
    )

    print("\nIniciando download... (Ctrl+C para interromper com segurança)\n")
    try:
        jobs.run_job(url, options, jobs.JobCallbacks(log=print), prefetched_novel_info=novel_info)
    except (jobs.JobError, jobs.JobCancelled) as exc:
        print(f"\n{exc}")
        sys.exit(1)
    except KeyboardInterrupt:
        print(
            "\nDownload interrompido. O progresso foi salvo — execute o programa "
            "novamente com o mesmo link para continuar de onde parou."
        )
        sys.exit(1)

    print("Envie esse arquivo para o seu Kindle (Send to Kindle / e-mail / USB).")


if __name__ == "__main__":
    main()
