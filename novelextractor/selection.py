from __future__ import annotations

import re


def parse_chapter_selection(raw: str, total_chapters: int) -> list[int]:
    """Parse a user-provided chapter selection into a sorted list of chapter numbers.

    Accepts:
      - '' / 'todos' / 'all' / 'tudo'  -> every chapter from 1 to total_chapters
      - a single number, e.g. '50'      -> just chapter 50
      - a range, e.g. '10-100'          -> chapters 10 through 100
      - an open range, e.g. '500-'      -> chapter 500 through the last available
      - a comma-separated mix, e.g. '1,5,20-30,100'
    """
    text = raw.strip().lower()
    if text in ("", "todos", "all", "tudo"):
        return list(range(1, total_chapters + 1))

    numbers: set[int] = set()
    for token in text.split(","):
        token = token.strip()
        if not token:
            continue
        match = re.fullmatch(r"(\d+)\s*-\s*(\d+)?", token)
        if match:
            start = int(match.group(1))
            end = int(match.group(2)) if match.group(2) else total_chapters
            if end < start:
                raise ValueError(f"Intervalo inválido: '{token}' (fim menor que início).")
            numbers.update(range(start, end + 1))
        elif token.isdigit():
            numbers.add(int(token))
        else:
            raise ValueError(
                f"Não entendi '{token}'. Use números, intervalos (ex: 10-50) ou 'todos'."
            )

    if not numbers:
        raise ValueError("Nenhum capítulo válido informado.")

    invalid = sorted(n for n in numbers if n < 1 or n > total_chapters)
    if invalid:
        raise ValueError(
            f"Capítulo(s) fora do intervalo disponível (1-{total_chapters}): {invalid}"
        )

    return sorted(numbers)
