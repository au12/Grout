"""HTTP plumbing tuned for GigaPan's servers.

GigaPan's tile servers are old lighttpd boxes that only offer TLS 1.2 with RSA key exchange,
which Python's default cipher list refuses. The context below re-enables OpenSSL's broader
default list while keeping certificate verification on. Plain HTTP stays available as a
last-resort fallback host.
"""

from __future__ import annotations

import asyncio
import random
import ssl
import time
from dataclasses import dataclass

import aiohttp

from . import __version__

USER_AGENT = f"Grout/{__version__} (+https://github.com/au12/Grout)"


def gigapan_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if hasattr(ssl, "VERIFY_X509_STRICT"):
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return ctx


def make_session(concurrency: int = 32) -> aiohttp.ClientSession:
    connector = aiohttp.TCPConnector(
        limit=max(8, concurrency + 8), limit_per_host=0, ssl=gigapan_ssl_context(), ttl_dns_cache=600,
        keepalive_timeout=30, enable_cleanup_closed=True,
    )
    timeout = aiohttp.ClientTimeout(total=60, connect=10, sock_connect=10, sock_read=20)
    return aiohttp.ClientSession(connector=connector, timeout=timeout, headers={"User-Agent": USER_AGENT})


class HttpError(Exception):
    def __init__(self, status: int, url: str, message: str = ""):
        super().__init__(f"HTTP {status} for {url}{': ' + message if message else ''}")
        self.status = status
        self.url = url


RETRY_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524})


async def fetch(session: aiohttp.ClientSession, url: str, *, attempts: int = 4, as_text: bool = False,
                ok404: bool = False, attempt_timeout: float | None = None) -> bytes | str | None:
    """GET with retries on network errors and retryable statuses. 404 returns None if ``ok404``."""
    delay = 0.6
    last: Exception | None = None
    kw = {"timeout": aiohttp.ClientTimeout(total=attempt_timeout)} if attempt_timeout else {}
    for attempt in range(attempts):
        try:
            async with session.get(url, **kw) as r:
                if r.status == 200:
                    return await (r.text() if as_text else r.read())
                if r.status in (404, 410) and ok404:
                    return None
                if r.status not in RETRY_STATUS:
                    raise HttpError(r.status, url)
                last = HttpError(r.status, url)
                retry_after = r.headers.get("Retry-After")
                if retry_after and retry_after.isdigit():
                    delay = max(delay, min(30.0, float(retry_after)))
        except HttpError:
            raise
        except (TimeoutError, aiohttp.ClientError, ssl.SSLError, OSError) as e:
            last = e
        if attempt < attempts - 1:
            await asyncio.sleep(delay * (0.75 + random.random() / 2))
            delay = min(delay * 2, 20)
    raise last if last else RuntimeError(f"failed to fetch {url}")


@dataclass
class Rate:
    """Rolling throughput over the last few seconds."""

    window: float = 6.0

    def __post_init__(self):
        self._events: list[tuple[float, int]] = []

    def add(self, nbytes: int) -> None:
        now = time.monotonic()
        self._events.append((now, nbytes))
        cutoff = now - self.window
        if len(self._events) > 4096 or self._events[0][0] < cutoff:
            self._events = [e for e in self._events if e[0] >= cutoff]

    def per_second(self) -> tuple[float, float]:
        now = time.monotonic()
        ev = [e for e in self._events if e[0] >= now - self.window]
        if not ev:
            return 0.0, 0.0
        span = max(1.0, now - ev[0][0]) if len(ev) > 1 else self.window
        return len(ev) / span, sum(b for _, b in ev) / span


class AdaptiveLimit:
    """Additive-increase / multiplicative-decrease concurrency target.

    Workers above the current limit idle, so the download backs off on its own when the
    server starts refusing or timing out, then creeps back up while requests succeed.
    """

    def __init__(self, start: int, maximum: int, minimum: int = 2):
        self.maximum = max(1, maximum)
        self.minimum = max(1, min(minimum, self.maximum))
        self.limit = max(self.minimum, min(start, self.maximum))
        self._ok = 0
        self._last_cut = 0.0

    def success(self) -> None:
        self._ok += 1
        if self._ok >= self.limit * 4 and self.limit < self.maximum:
            self.limit += 1
            self._ok = 0

    def failure(self, throttled: bool = False) -> None:
        now = time.monotonic()
        if now - self._last_cut < 2.0:  # one cut per burst of errors
            return
        self._last_cut = now
        self._ok = 0
        self.limit = max(self.minimum, int(self.limit * (0.5 if throttled else 0.75)))
