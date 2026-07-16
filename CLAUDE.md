# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A tool that scrapes web novels from supported sites and packages them as EPUB files, targeting Kindle delivery. It has both a CLI (single novel, interactive prompts) and a GUI (paste many novel URLs into a queue, downloaded one at a time in the background). Interaction and progress messages are in Portuguese.

## Commands

```bash
# Setup (project uses a .venv already checked out at .venv/)
source .venv/bin/activate
pip install -r requirements.txt

# Run — CLI (one novel at a time, interactive prompts)
python main.py                      # prompts for the novel URL interactively
python main.py <novel-url>          # or pass it as an argument

# Run — GUI (paste several novel URLs, queued and downloaded sequentially)
python gui_main.py
```

The GUI requires a Python built with a working Tk (8.6+). The macOS
system Python's bundled Tk 8.5 crashes on newer macOS versions; if
`import tkinter` fails or crashes, install a modern one via
`brew install python-tk@3.12` and recreate `.venv` with that Python.

There is no test suite, linter, or build step configured in this repo.

## Architecture

The pipeline is: extractor (site-specific scraping) -> storage (JSON on disk) -> epub_builder (assembles the final EPUB). `novelextractor/jobs.py` orchestrates the actual download/translate/build pipeline for one novel; `cli.py` and `gui.py` are two different front ends over it.

- **`novelextractor/jobs.py`** — the shared, non-interactive pipeline: `run_job(url, options, callbacks)` resolves the extractor, decides whether to resume an in-progress download, restart from scratch, or just rebuild the EPUB from what's already saved, then downloads/translates/builds. Takes a `JobOptions` (chapter selection string, translate flag, force-restart flag, optional worker count) and `JobCallbacks` (`log`, `on_progress`, `should_cancel`) instead of doing `input()`/`print()`/`sys.exit()` directly, so both the CLI and the GUI can drive it. Raises `JobError` (unrecoverable failure) or `JobCancelled` (stopped via `should_cancel`, but progress up to that point is already saved and resumable).
- **`novelextractor/cli.py`** — interactive front end: gathers answers via `input()` (novel URL, chapter selection, translate y/n, continue/restart on existing progress) and calls `jobs.run_job` once for that single novel.
- **`novelextractor/gui.py`** — tkinter/ttk front end: a queue of novel URLs (paste many at once, one per line) processed sequentially by a background thread calling `jobs.run_job` per item, with a `queue.Queue` of events polled by the Tk main loop to update a status table and log without touching Tk widgets off the main thread. Pending/failed/cancelled queue items are persisted to `library/gui_queue.json` so they survive closing the app; per-novel download progress is separately durable via `progress.json` as usual. `gui_main.py` at the repo root is its entrypoint.
- **`novelextractor/extractors/`** — one class per supported site, subclassing `BaseExtractor` (`extractors/base.py`). Each extractor implements `fetch_novel_info(url)` and `fetch_chapter(url, number)`, using BeautifulSoup to parse site-specific HTML. `extractors/__init__.py` holds the `EXTRACTORS` registry list; `get_extractor_for_url` dispatches by matching domain. **To add a new site**: create a new extractor module and add it to `EXTRACTORS`.
- **Two download strategies**, chosen in `jobs.py` based on what the extractor can determine:
  - **Numbered/parallel mode**: used when `total_chapters` is known and the extractor implements `chapter_url_for_number(slug, number)` (predictable numeric chapter URLs — see `NovelFireExtractor`). Downloads chapters concurrently via a `ThreadPoolExecutor` (`jobs.MAX_WORKERS`, override with the `NOVEL_EXTRACTOR_WORKERS` env var or `JobOptions.max_workers`).
  - **Sequential mode**: fallback used when chapter count/URL pattern isn't known. Crawls one chapter at a time by following each page's "next chapter" link (`Chapter.next_url`).
  - Both modes are resumable: progress is persisted to `library/<slug>/progress.json` after every chapter and reloaded on the next call to `run_job` for the same URL — resumed automatically unless `force_restart` is set.
- **`novelextractor/http_client.py`** — shared `requests`/`cloudscraper` session with retry/backoff logic. `cloudscraper` is used when available to get past basic Cloudflare challenges. `get_with_retry` distinguishes hard failures (`ChapterNotFound` on HTTP 404, no retry) from soft failures (403/429/503 treated as rate-limiting/blocking, retried with longer backoff).
- **`novelextractor/storage.py`** — all on-disk persistence. Everything lives under `library/<slug>/`: `meta.json` (`NovelInfo`), `progress.json` (download state), `chapters/chapter_NNNNN.json` (one `Chapter` per file), and a `cover.*` image. Final EPUBs are written to `output/<slug>.epub`. `library/` and `output/` are gitignored — treat them as runtime data, not source. All meta/chapter read/write helpers take an optional `lang` param that namespaces a parallel set of files (`meta.pt.json`, `chapter_NNNNN.pt.json`, `output/<slug>.pt.epub`) used for translated content.
- **`novelextractor/models.py`** — the two core dataclasses (`NovelInfo`, `Chapter`) shared across extractors, storage, and the EPUB builder.
- **`novelextractor/selection.py`** — parses user chapter-range input (e.g. `10-100`, `1,5,20-30`, `todos`) into a list of chapter numbers; only used in numbered/parallel mode since it requires knowing the total chapter count up front.
- **`novelextractor/epub_builder.py`** — reads persisted meta + chapters from `storage` and assembles the EPUB via `ebooklib`, including cover, synopsis page, and per-chapter XHTML. Takes an optional `lang` to build the translated EPUB variant instead of the original.
- **`novelextractor/translator.py`** — optional Portuguese translation via `deep-translator`'s free Google Translate endpoint. Chapters/synopsis paragraphs are batched into requests (joined with an invisible separator, under a char-limit cap) to keep the request count down, with retry/backoff since it's an unofficial API. If `JobOptions.translate_to_pt` is set, each chapter is translated right after download and cached under the `pt` lang suffix in `storage`; a `_finalize_translation` sweep in `jobs.py` retries anything that failed before the translated EPUB is built.
