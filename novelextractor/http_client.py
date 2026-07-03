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


class ChapterNotFound(Exception):
    """Raised when the server confirms a chapter/page does not exist (HTTP 404)."""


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
    min_delay: float = 0.4,
    max_delay: float = 1.1,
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

        return response

    assert last_error is not None
    raise last_error
