from __future__ import annotations

import random
import time
from typing import Optional

import requests

try:
    import cloudscraper

    _HAS_CLOUDSCRAPER = True
except ImportError:
    _HAS_CLOUDSCRAPER = False

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
}

# Status codes that usually mean "temporarily blocked / rate limited" rather than
# "this resource doesn't exist" — worth a longer, more patient backoff.
_BLOCKED_STATUS_CODES = {403, 429, 503}

# Snippets that identify an anti-bot/challenge page served with HTTP 200. Parsing
# one of these as if it were the real page yields a chapter with no content, so
# they must be treated as a block (retry with backoff), not as a success.
_BLOCK_PAGE_MARKERS = (
    "just a moment",
    "checking your browser",
    "cf-browser-verification",
    "cf-challenge",
    "attention required! | cloudflare",
    "verifying you are human",
    "enable javascript and cookies to continue",
    "ddos protection by",
)


def looks_like_block_page(html: str) -> bool:
    sample = html[:4000].lower()
    return any(marker in sample for marker in _BLOCK_PAGE_MARKERS)


class ChapterNotFound(Exception):
    """Raised when the server confirms a chapter/page does not exist (HTTP 404)."""


class EmptyChapterError(Exception):
    """Raised when a chapter page was fetched with HTTP 200 but no readable
    content could be parsed from it (disguised block page or site layout
    change). Retryable — the same URL usually works on a later attempt."""


class ChapterLocked(Exception):
    """Raised when the site confirms the chapter exists but its content is
    paywalled/locked (e.g. Webnovel premium chapters). Not retryable — the
    job records it with a placeholder page instead of failing the novel."""


def make_session() -> requests.Session:
    """Build the HTTP session used for all requests.

    Uses cloudscraper when available so that Cloudflare's basic JS/IUAM
    challenges are solved automatically; falls back to a plain requests
    session otherwise (works fine for sites without that protection).
    """
    if _HAS_CLOUDSCRAPER:
        session = cloudscraper.create_scraper(
            browser={"browser": "chrome", "platform": "windows", "mobile": False}
        )
    else:
        session = requests.Session()
    session.headers.update(DEFAULT_HEADERS)
    return session


def get_with_retry(
    session: requests.Session,
    url: str,
    max_attempts: int = 5,
    timeout: int = 20,
    min_delay: float = 0.2,
    max_delay: float = 0.6,
) -> requests.Response:
    """GET a URL with retries, politeness delay and jitter.

    Raises ChapterNotFound immediately on HTTP 404 (no point retrying).
    Retries with a longer backoff on 403/429/503 (likely bot-protection /
    rate limiting) and with a shorter backoff on other transient errors.
    """
    last_error: Optional[Exception] = None
    for attempt in range(1, max_attempts + 1):
        time.sleep(random.uniform(min_delay, max_delay))
        try:
            response = session.get(url, timeout=timeout)
        except requests.RequestException as exc:
            last_error = exc
            if attempt < max_attempts:
                time.sleep(2 ** attempt)
            continue

        if response.status_code == 404:
            raise ChapterNotFound(url)

        if response.status_code in _BLOCKED_STATUS_CODES:
            last_error = requests.HTTPError(
                f"HTTP {response.status_code} ao acessar {url} "
                "(possível bloqueio/rate limit do site)",
                response=response,
            )
            if attempt < max_attempts:
                time.sleep(5 * attempt)
            continue

        try:
            response.raise_for_status()
        except requests.HTTPError as exc:
            last_error = exc
            if attempt < max_attempts:
                time.sleep(2 ** attempt)
            continue

        content_type = response.headers.get("Content-Type", "")
        if "html" in content_type and looks_like_block_page(response.text):
            last_error = requests.HTTPError(
                f"Página de bloqueio/desafio anti-bot recebida em {url}",
                response=response,
            )
            if attempt < max_attempts:
                time.sleep(5 * attempt)
            continue

        return response

    assert last_error is not None
    raise last_error
