"""Adapter contract: discover() fetches raw payloads, parse() emits NormalizedEvents.

Resilience model (the honest anti-block strategy at our volume — ~150 req/day
total across all sources, which is indistinguishable from one human browsing):

1. Jittered throttle: request gaps are rate_limit + random(0..jitter) so the
   pattern never looks mechanical. Fixed intervals are what actually get
   automated traffic flagged, not IP reputation.
2. 429/5xx: back off honoring Retry-After (capped), retry up to max_retries.
3. Circuit breaker: a 403 (or exhausted retries) trips an exponential cooldown
   (30m -> 2h -> 8h -> 24h) persisted across runs in data/raw/.state/. Better
   to silently skip a source for an afternoon than hammer it while blocked.
4. Cookie persistence: each source keeps a real cookie jar on disk, so the
   session looks warm across runs like a returning browser.
5. Optional `proxy:` per-source config hook — EMPTY by default. A home
   residential IP is the best egress we can have; only wire a paid residential
   proxy if a specific source actually starts blocking (see README ladder).

Hard rules that also hold: JSON-first (one GET per listing page), and
archive-then-parse (parser bugs are fixed by re-reading disk, never by
re-hitting the site).
"""
from __future__ import annotations

import hashlib
import json
import random
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.cookiejar import MozillaCookieJar
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator

import requests

if TYPE_CHECKING:
    from app.models import NormalizedEvent

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)


class FetchBlocked(Exception):
    """Source answered 403 or exhausted retries. Pipeline skips this source
    for the rest of the run; the persisted cooldown handles the rest."""


@dataclass
class RawPayload:
    source: str
    city: str
    payload_id: str
    data: Any                       # parsed JSON, or raw text
    url: str | None = None
    fetched_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def content_hash(self) -> str:
        blob = json.dumps(self.data, sort_keys=True, default=str).encode("utf-8")
        return hashlib.sha256(blob).hexdigest()


class SourceAdapter(ABC):
    source: str = "base"
    rate_limit: float = 1.5         # baseline seconds between requests
    jitter: float = 1.5             # extra random 0..jitter seconds on top
    max_retries: int = 2
    cooldown_minutes: tuple[int, ...] = (30, 120, 480, 1440)

    def __init__(self, config: dict, raw_dir: Path):
        self.config = config
        self.raw_dir = raw_dir
        self.rate_limit = float(config.get("rate_limit", self.rate_limit))
        self.jitter = float(config.get("jitter", self.jitter))
        self.max_retries = int(config.get("max_retries", self.max_retries))
        self.cooldown_minutes = tuple(config.get("cooldown_minutes", self.cooldown_minutes))

        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": BROWSER_UA,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
        })
        if config.get("proxy"):
            self.session.proxies = {"http": config["proxy"], "https": config["proxy"]}

        self.state_dir = raw_dir / ".state"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.health_file = self.state_dir / f"{self.source}.health.json"
        self.cookie_file = self.state_dir / f"{self.source}.cookies.txt"
        self._load_cookies()
        self._last_request = 0.0

    # --- health / circuit breaker -----------------------------------------

    def health(self) -> dict:
        if self.health_file.exists():
            try:
                return json.loads(self.health_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                pass
        return {"consecutive_blocks": 0, "blocked_until": None, "last_success": None}

    def _write_health(self, state: dict) -> None:
        self.health_file.write_text(json.dumps(state, indent=1), encoding="utf-8")

    def is_blocked(self) -> bool:
        until = self.health().get("blocked_until")
        if not until:
            return False
        return datetime.fromisoformat(until) > datetime.now(timezone.utc)

    def _record_block(self) -> None:
        state = self.health()
        n = int(state.get("consecutive_blocks", 0))
        step = self.cooldown_minutes[min(n, len(self.cooldown_minutes) - 1)]
        state["consecutive_blocks"] = n + 1
        state["blocked_until"] = (
            datetime.now(timezone.utc) + timedelta(minutes=step)
        ).isoformat()
        self._write_health(state)

    def _record_success(self) -> None:
        state = self.health()
        if state.get("consecutive_blocks") or not state.get("last_success"):
            state["consecutive_blocks"] = 0
            state["blocked_until"] = None
            state["last_success"] = datetime.now(timezone.utc).isoformat()
            self._write_health(state)

    # --- fetch plumbing -----------------------------------------------------

    def _load_cookies(self) -> None:
        jar = MozillaCookieJar(self.cookie_file)
        try:
            jar.load()
        except OSError:
            pass  # first run or unreadable file — empty jar bound to the file is what we want
        self.session.cookies = jar

    def _save_cookies(self) -> None:
        try:
            self.session.cookies.save()
        except (OSError, ValueError):
            pass

    def _throttle(self) -> None:
        delay = self.rate_limit + random.uniform(0, self.jitter)
        wait = delay - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()

    def get(self, url: str, **kwargs) -> requests.Response:
        return self._request("GET", url, **kwargs)

    def post(self, url: str, **kwargs) -> requests.Response:
        return self._request("POST", url, **kwargs)

    def _request(self, method: str, url: str, **kwargs) -> requests.Response:
        if self.is_blocked():
            raise FetchBlocked(f"{self.source} in cooldown until {self.health()['blocked_until']}")
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self._throttle()
            try:
                resp = self.session.request(method, url, timeout=30, **kwargs)
            except requests.RequestException as exc:
                last_error = exc
                time.sleep(2**attempt)
                continue
            if resp.status_code == 429:
                try:
                    wait = min(float(resp.headers.get("Retry-After", 5 * (attempt + 1))), 90)
                except ValueError:
                    wait = 5 * (attempt + 1)
                time.sleep(wait)
                continue
            if resp.status_code in (401, 403):
                self._record_block()
                raise FetchBlocked(f"{url} -> {resp.status_code}")
            if resp.status_code >= 500:
                last_error = RuntimeError(f"HTTP {resp.status_code}")
                time.sleep(2**attempt)
                continue
            self._record_success()
            self._save_cookies()
            resp.raise_for_status()
            return resp
        self._record_block()
        raise FetchBlocked(f"retries exhausted for {url} ({last_error})")

    # --- persistence ---------------------------------------------------------

    def archive(self, raw: RawPayload) -> Path:
        day = raw.fetched_at.strftime("%Y-%m-%d")
        out_dir = self.raw_dir / raw.source / raw.city / day
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{raw.payload_id}.json"
        path.write_text(json.dumps(raw.data, indent=1, default=str), encoding="utf-8")
        return path

    # --- contract ------------------------------------------------------------

    @abstractmethod
    def discover(self, city: str) -> Iterator[RawPayload]:
        """Yield raw payloads for one city (one event, or one listing page)."""

    @abstractmethod
    def parse(self, raw: RawPayload) -> NormalizedEvent | None:
        """Raw payload -> NormalizedEvent. Return None for junk rows
        (ads, non-events) so the pipeline can count and skip them."""
