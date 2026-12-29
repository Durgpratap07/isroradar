"""Polite HTTP client with timeouts, retries, rate limiting, robots.txt checking, and secret redaction."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import re
import time
from typing import Iterable, Protocol
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import requests

from isro_radar.normalize import normalize_url

logger = logging.getLogger(__name__)


@dataclass
class FetchResult:
    url: str
    final_url: str
    status_code: int | None
    content: bytes
    content_type: str
    error: str | None = None
    unverified: bool = False
    robots_note: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.status_code is not None and 200 <= self.status_code < 300

    def text(self, encoding: str | None = None) -> str:
        if encoding:
            return self.content.decode(encoding, errors="replace")
        return self.content.decode("utf-8", errors="replace")


class Fetcher(Protocol):
    def get(self, url: str, *, max_bytes: int | None = None, is_pdf: bool = False) -> FetchResult:
        ...


def redact_secrets(text: str, secrets: Iterable[str] = ()) -> str:
    """Strip bot tokens or caller-supplied secrets from logs/error messages."""
    if not text:
        return text
    out = re.sub(r"bot\d+:[A-Za-z0-9_\-]{20,}", "bot<REDACTED>", text)
    for sec in secrets:
        if sec:
            out = out.replace(sec, "<REDACTED>")
    return out


class PoliteHttpFetcher:
    """HTTP client that respects timeouts, rate limits, robots.txt, and never bypasses access controls."""

    def __init__(
        self,
        *,
        user_agent: str = "isro-radar/0.1 (personal recruitment monitor)",
        connect_timeout_s: float = 10.0,
        read_timeout_s: float = 25.0,
        max_retries: int = 2,
        rate_limit_delay_s: float = 1.2,
        max_pdf_bytes: int = 15 * 1024 * 1024,
        respect_robots_txt: bool = True,
        session: requests.Session | None = None,
    ) -> None:
        self.user_agent = user_agent
        self.connect_timeout_s = connect_timeout_s
        self.read_timeout_s = read_timeout_s
        self.max_retries = max_retries
        self.rate_limit_delay_s = rate_limit_delay_s
        self.max_pdf_bytes = max_pdf_bytes
        self.respect_robots_txt = respect_robots_txt
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": user_agent})
        self._last_host_request: dict[str, float] = {}
        self._robots_cache: dict[str, tuple[RobotFileParser | None, str]] = {}

    def _wait_rate_limit(self, host: str) -> None:
        if self.rate_limit_delay_s <= 0:
            return
        last = self._last_host_request.get(host)
        if last is not None:
            elapsed = time.monotonic() - last
            remaining = self.rate_limit_delay_s - elapsed
            if remaining > 0:
                time.sleep(remaining)
        self._last_host_request[host] = time.monotonic()

    def _check_robots(self, url: str) -> tuple[bool, str | None]:
        if not self.respect_robots_txt:
            return True, "robots_check_disabled"
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        cached = self._robots_cache.get(origin)
        if cached is None:
            robots_url = f"{origin}/robots.txt"
            self._wait_rate_limit(parts.netloc.lower())
            try:
                resp = self.session.get(
                    robots_url,
                    timeout=(self.connect_timeout_s, min(self.read_timeout_s, 10.0)),
                    allow_redirects=True,
                )
                if resp.status_code == 200:
                    rp = RobotFileParser()
                    rp.parse(resp.text.splitlines())
                    cached = (rp, "robots_ok")
                else:
                    # 404 or 5xx means no readable robots.txt rules published.
                    cached = (None, f"robots_http_{resp.status_code}")
            except requests.RequestException as exc:
                cached = (None, f"robots_unreachable:{type(exc).__name__}")
            self._robots_cache[origin] = cached
        rp, note = cached
        if rp is None:
            return True, note
        allowed = rp.can_fetch(self.user_agent, url)
        return allowed, note if allowed else "robots_disallowed"

    def get(self, url: str, *, max_bytes: int | None = None, is_pdf: bool = False) -> FetchResult:
        safe_url = normalize_url(url)
        parts = urlsplit(safe_url)
        if parts.scheme not in {"http", "https"}:
            return FetchResult(
                url=safe_url,
                final_url=safe_url,
                status_code=None,
                content=b"",
                content_type="",
                error=f"Unsupported URL scheme: {parts.scheme}",
                unverified=True,
            )

        allowed, robots_note = self._check_robots(safe_url)
        if not allowed:
            return FetchResult(
                url=safe_url,
                final_url=safe_url,
                status_code=None,
                content=b"",
                content_type="",
                error="Disallowed by robots.txt — skipped without bypassing",
                unverified=True,
                robots_note=robots_note,
            )

        cap = max_bytes if max_bytes is not None else (self.max_pdf_bytes if is_pdf else 10 * 1024 * 1024)
        last_error: str | None = None
        last_status: int | None = None

        for attempt in range(self.max_retries + 1):
            self._wait_rate_limit(parts.netloc.lower())
            try:
                with self.session.get(
                    safe_url,
                    timeout=(self.connect_timeout_s, self.read_timeout_s),
                    stream=True,
                    allow_redirects=True,
                ) as resp:
                    last_status = resp.status_code
                    ctype = resp.headers.get("Content-Type", "")
                    if resp.status_code in {401, 403, 429, 451}:
                        return FetchResult(
                            url=safe_url,
                            final_url=resp.url,
                            status_code=resp.status_code,
                            content=b"",
                            content_type=ctype,
                            error=f"Access restricted/rate-limited (HTTP {resp.status_code}); recorded as unverified",
                            unverified=True,
                            robots_note=robots_note,
                        )
                    if resp.status_code in {500, 502, 503, 504} and attempt < self.max_retries:
                        last_error = f"HTTP {resp.status_code}"
                        time.sleep(1.5 * (attempt + 1))
                        continue
                    if not (200 <= resp.status_code < 300):
                        return FetchResult(
                            url=safe_url,
                            final_url=resp.url,
                            status_code=resp.status_code,
                            content=b"",
                            content_type=ctype,
                            error=f"HTTP {resp.status_code}",
                            unverified=resp.status_code >= 400,
                            robots_note=robots_note,
                        )

                    # Read bounded payload
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in resp.iter_content(chunk_size=65536):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > cap:
                            return FetchResult(
                                url=safe_url,
                                final_url=resp.url,
                                status_code=resp.status_code,
                                content=b"",
                                content_type=ctype,
                                error=f"Response exceeded size cap ({cap} bytes)",
                                unverified=True,
                                robots_note=robots_note,
                            )
                        chunks.append(chunk)
                    return FetchResult(
                        url=safe_url,
                        final_url=resp.url,
                        status_code=resp.status_code,
                        content=b"".join(chunks),
                        content_type=ctype,
                        error=None,
                        unverified=False,
                        robots_note=robots_note,
                    )
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_error = f"{type(exc).__name__}: {redact_secrets(str(exc))}"
                if attempt < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
            except requests.RequestException as exc:
                last_error = f"{type(exc).__name__}: {redact_secrets(str(exc))}"
                break

        return FetchResult(
            url=safe_url,
            final_url=safe_url,
            status_code=last_status,
            content=b"",
            content_type="",
            error=last_error or "Unknown network error",
            unverified=True,
            robots_note=robots_note,
        )
