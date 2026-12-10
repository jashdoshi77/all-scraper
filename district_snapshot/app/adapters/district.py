"""District adapter — render + scroll the per-city category listing, capturing the
discovery API responses.

Recon 2026-08-28: District's guest discovery API (POST /gw/web/get_discovery_results)
geo-locks the *first* page to the caller's IP city, but the per-city listing URL
    district.in/events/{category}-in-{city}-book-tickets
loads the right city as you SCROLL — each scroll fires a paginated
get_discovery_results whose EDSResponse.rails[].items[].ItemDetails.EventData holds
name / venue_name / date_string / start_time_epoch / city / price_string /
event_slug / image. So we open the URL headless, scroll to load everything, and
keep only the events whose city actually matches the target (dropping the few
geo-contaminated first-page rows).

District is our own site and low volume (nightlife+music per city, once/day), so a
browser here is fine; every other source in this project is plain requests.
"""
from __future__ import annotations

import asyncio
import concurrent.futures as cf
import json
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone

# District timestamps are epochs; read them in IST (not UTC) so an after-midnight
# club night lands on the same calendar day the competitors (and users) label it.
IST = timezone(timedelta(hours=5, minutes=30))
from typing import Iterator

from app.cities import city_from_text, normalize_city
from app.dates import MONTHS
from app.models import NormalizedEvent

from .base import RawPayload, SourceAdapter

LISTING_URL = "https://www.district.in/events/{cat}-in-{city}-book-tickets"

# our city slug -> the city name District uses in its listing URLs.
# Core 9 KAM markets + emerging tier-2 markets: District is our own platform and
# operates in many tier-2 cities, so we scrape those too as the BASELINE — a gap in
# an emerging city is only real if District doesn't already list it there. Cities
# District doesn't serve simply return no events (=> every competitor event = gap).
DISTRICT_CITY_NAME = {
    # core
    "bengaluru": "bengaluru", "delhi-ncr": "delhi", "mumbai": "mumbai",
    "hyderabad": "hyderabad", "goa": "goa", "pune": "pune",
    "kolkata": "kolkata", "chennai": "chennai", "ahmedabad": "ahmedabad",
    # emerging
    "jaipur": "jaipur", "chandigarh": "chandigarh", "vadodara": "vadodara",
    "surat": "surat", "indore": "indore", "lucknow": "lucknow", "kanpur": "kanpur",
    "ludhiana": "ludhiana", "kochi": "kochi", "dehradun": "dehradun", "nagpur": "nagpur",
    "coimbatore": "coimbatore", "bhubaneswar": "bhubaneswar", "guwahati": "guwahati",
    "raipur": "raipur", "nashik": "nashik", "udaipur": "udaipur",
}


def _events_from_body(body: str):
    try:
        j = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        return
    for rail in j.get("EDSResponse", {}).get("rails", []) or []:
        items = rail.get("items")
        if isinstance(items, list) and items and isinstance(items[0], dict) and "ItemDetails" in items[0]:
            for it in items:
                ed = (it.get("ItemDetails") or {}).get("EventData")
                if ed:
                    yield ed


async def _render(url: str, ua: str, max_scrolls: int, patience: int = 3) -> list[str]:
    from playwright.async_api import async_playwright
    tasks: list = []
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True)
        pg = await (await b.new_context(user_agent=ua, locale="en-IN")).new_page()
        pg.on("response", lambda r: tasks.append(asyncio.ensure_future(r.text()))
              if "get_discovery_results" in r.url else None)
        try:
            await pg.goto(url, timeout=45000, wait_until="domcontentloaded")
        except Exception:
            pass
        await pg.wait_for_timeout(4000)
        # Scroll until the listing stops firing NEW discovery pages, not a fixed
        # count: a fixed count silently truncated busy cities (missing baseline ->
        # false gaps). Each scroll that loads more fires another get_discovery_results,
        # so len(tasks) grows; stop once `patience` consecutive scrolls add nothing,
        # capped at max_scrolls. A quiet city exits in ~patience scrolls.
        last, stale = len(tasks), 0
        for _ in range(max_scrolls):
            await pg.mouse.wheel(0, 6000)
            await pg.wait_for_timeout(1200)
            if len(tasks) > last:
                last, stale = len(tasks), 0
            else:
                stale += 1
                if stale >= patience:
                    break
        results = await asyncio.gather(*tasks, return_exceptions=True)
        await b.close()
    return [r for r in results if isinstance(r, str)]


class DistrictAdapter(SourceAdapter):
    source = "district"
    city_scoped = True

    def discover(self, city: str) -> Iterator[RawPayload]:
        city_name = DISTRICT_CITY_NAME.get(city)
        if not city_name:
            print(f"[district] no listing city-name for {city} — skipping")
            return
        ua = self.session.headers["User-Agent"]
        # `scrolls` is now a MAX cap (we early-stop when the feed goes dry), so it
        # can be generous without slowing quiet cities. scroll_patience = how many
        # empty scrolls confirm the end.
        max_scrolls = int(self.config.get("scrolls", 40))
        patience = int(self.config.get("scroll_patience", 3))
        seen: set = set()
        for cat in self.config.get("categories", ["nightlife", "music"]):
            url = LISTING_URL.format(cat=cat, city=city_name)
            try:
                bodies = asyncio.run(_render(url, ua, max_scrolls, patience))
            except Exception as exc:
                print(f"[district/{city}/{cat}] render failed: {exc}")
                continue
            kept = 0
            for ed in (e for body in bodies for e in _events_from_body(body)):
                eid = ed.get("event_id") or ed.get("event_slug")
                if not eid or eid in seen:
                    continue
                ev_slug = normalize_city(ed.get("city")) or city_from_text(ed.get("city"))
                if ev_slug != city:   # drop geo-contaminated first-page rows
                    continue
                seen.add(eid)
                kept += 1
                yield RawPayload(
                    source=self.source, city=city, payload_id=str(eid),
                    data={"category": cat, **ed},
                    url="https://www.district.in/events/" + str(ed.get("event_slug", "")) + "-buy-tickets",
                )
            print(f"[district/{city}/{cat}] {kept} events")

    def parse(self, raw: RawPayload) -> NormalizedEvent | None:
        ev = raw.data
        name = (ev.get("name") or "").strip()
        if not name:
            return None
        start_date = None
        epoch = ev.get("start_time_epoch")
        if epoch:
            try:
                start_date = datetime.fromtimestamp(int(epoch), tz=IST).date()
            except (ValueError, OSError, TypeError):
                start_date = None
        if start_date is not None and start_date < date.today():
            return None
        price = None
        m = re.search(r"[\d,]+", ev.get("price_string") or "")
        if m:
            price = float(m.group().replace(",", ""))
        return NormalizedEvent(
            source=self.source,
            source_event_id=str(ev.get("event_id") or ev.get("event_slug")),
            title=name,
            city=ev.get("city") or raw.city,
            city_slug=raw.city,   # events are already filtered to this city
            venue=(ev.get("venue_name") or "").split("|")[0].strip() or None,
            category=ev.get("category"),
            start_date=start_date,
            price_min=price,
            event_url=raw.url,
            flyer_url=ev.get("image") or ev.get("horizontal_image"),
            raw_hash=raw.content_hash(),
        )


# --- sitemap baseline -------------------------------------------------------

SITEMAP_INDEX = "https://www.district.in/events/search-sitemap/sitemap-events.xml"
# month->int comes from app.dates.MONTHS (shared full+3-letter map) — the slug regex
# only ever yields the 3-letter lowercase form, which MONTHS covers.
# event slugs end in "...-<mon><day>-<year>" e.g. "...-bangalore-aug29-2026"
_SLUG_DATE = re.compile(r"-(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)(\d{1,2})-(20\d\d)$")
_LD_EVENT = re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.S)

# our tracked baseline cities — a District event elsewhere is irrelevant (we scrape
# no competitors there), so we skip it to keep the baseline bounded and clean.
_TRACKED = set(DISTRICT_CITY_NAME)


# The concurrent sitemap crawl can't share the base adapter's throttle (not thread-safe
# under a pool), so it uses a plain thread-local session. But District sits behind Akamai
# and DOES 403 on bursty traffic, so we keep the base circuit-breaker: a 403 surfaces as
# _BLOCKED, and discover() records a persisted cooldown + aborts (never hammer a WAF).
_TL = threading.local()
# sentinels (identity-compared): fetch failed (retry candidate) vs edge-blocked (abort)
_FETCH_FAIL = object()
_BLOCKED = object()
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)


def _http_get(url: str, timeout: int = 30, retries: int = 4) -> str | None:
    """Returns page text, or None only after exhausting retries / a real 404.
    Backs off between attempts so transient drops under the pool don't silently
    thin the baseline (a missed page = a phantom gap, which is the bug we're fixing)."""
    import requests
    sess = getattr(_TL, "sess", None)
    if sess is None:
        sess = _TL.sess = requests.Session()
        # A full browser-like header set: District sits behind Akamai, which scores
        # bot-likeness on headers (not just UA). A bare UA at volume gets 403'd.
        sess.headers.update({
            "User-Agent": _BROWSER_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-IN,en;q=0.9",
            # NO brotli ("br"): requests can't decode it without the brotli package,
            # and a br-encoded 1MB sitemap comes back as garbage -> 0 events parsed.
            "Accept-Encoding": "gzip, deflate",
            "Referer": "https://www.district.in/events",
            "Upgrade-Insecure-Requests": "1",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "same-origin",
            "sec-ch-ua": '"Chromium";v="128", "Not(A:Brand";v="24", "Google Chrome";v="128"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
        })
    for attempt in range(retries + 1):
        try:
            r = sess.get(url, timeout=timeout)
            if r.status_code == 200:
                return r.text
            if r.status_code == 404:
                return None
            # Akamai "Access Denied" — a WAF block, not a transient error. Retrying
            # immediately only digs the hole deeper; bail so discover() can cool down.
            if r.status_code in (401, 403):
                return _BLOCKED
            if r.status_code == 429:
                time.sleep(min(2 * (attempt + 1), 10))
                continue
        except requests.RequestException:
            pass
        time.sleep(0.4 * (attempt + 1))
    return None


def _slug_date(slug: str) -> date | None:
    m = _SLUG_DATE.search(slug)
    if not m:
        return None
    try:
        return date(int(m.group(3)), MONTHS[m.group(1)], int(m.group(2)))
    except ValueError:
        return None


def _ld_to_epoch_date(start: str | None) -> date | None:
    """District JSON-LD startDate is UTC ('...Z'); read it in IST like the epochs."""
    if not start:
        return None
    try:
        s = start.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(IST).date()
    except (ValueError, TypeError):
        return None


class DistrictSitemapAdapter(SourceAdapter):
    """District BASELINE from the public events sitemap — the SOLD-OUT / hidden half.

    The discovery-rail scrape (DistrictAdapter) only sees events District still shows
    in its browsable feed; SOLD-OUT (and otherwise delisted) events silently drop off
    those rails, so a sold-out District gig a competitor still lists would surface as a
    FALSE gap. District's SEO sitemap (event-detail-pages.xml) lists EVERY event page,
    sold-out included, and each page carries clean Event JSON-LD (name / venue / date /
    price / offers.availability). We pull the sitemap (plain HTTP, no browser), keep the
    upcoming dated slugs, fetch their detail pages concurrently, and emit them as normal
    `district` baseline rows. Runs alongside DistrictAdapter; the two UNION into one
    baseline (source="district"), so the matcher then correctly matches sold-out gigs.

    Not city-scoped: one national sitemap pass yields every city; city is read from each
    event's JSON-LD address (falling back to the "... | City" name suffix).
    """
    source = "district"
    city_scoped = False

    def discover(self, city=None) -> Iterator[RawPayload]:
        # Respect the persisted cooldown (shared with the discovery adapter — same origin).
        # If District 403'd us recently, skip entirely rather than re-trip the WAF.
        if self.is_blocked():
            print(f"[district-sitemap] in cooldown until {self.health()['blocked_until']} — skipping")
            return
        idx = _http_get(SITEMAP_INDEX)
        if idx is _BLOCKED:
            self._record_block()
            print("[district-sitemap] 403 on sitemap index — WAF block, backing off (cooldown recorded)")
            return
        if not idx:
            print("[district-sitemap] index fetch failed")
            return
        subs = re.findall(r"<loc>([^<]+)</loc>", idx)
        detail_sm = next((u for u in subs if "detail" in u), None)
        if not detail_sm:
            print("[district-sitemap] no detail sub-sitemap found")
            return
        detail_xml = _http_get(detail_sm, timeout=45)
        if detail_xml is _BLOCKED:
            self._record_block()
            print("[district-sitemap] 403 on detail sitemap — WAF block, backing off (cooldown recorded)")
            return
        if not detail_xml:
            print("[district-sitemap] detail sitemap fetch failed")
            return
        locs = re.findall(r"<loc>([^<]+)</loc>", detail_xml)

        today = date.today()
        # keep only slugs with a parseable, upcoming date (the sold-out gig we care
        # about is dated; undated slugs are permanent attractions — not gap candidates).
        upcoming = []
        for u in locs:
            slug = u.rsplit("/", 1)[-1].replace("-buy-tickets", "")
            d = _slug_date(slug)
            if d is not None and d >= today:
                upcoming.append((u, slug, d))
        print(f"[district-sitemap] {len(locs)} event pages -> {len(upcoming)} upcoming dated")

        conc = int(self.config.get("sitemap_concurrency", 5))
        stats = {"yielded": 0, "untracked": 0, "no_event": 0}
        failed: list[tuple] = []
        state = {"blocked": False}

        def crawl(items, workers):
            with cf.ThreadPoolExecutor(max_workers=workers) as ex:
                futures = {ex.submit(self._fetch_detail, u): (u, slug, d) for u, slug, d in items}
                for fut in cf.as_completed(futures):
                    u, slug, d = futures[fut]
                    if state["blocked"]:
                        continue  # drain remaining futures without processing — WAF hit
                    try:
                        ev = fut.result()
                    except Exception:
                        ev = _FETCH_FAIL
                    if ev is _BLOCKED:
                        state["blocked"] = True  # stop hammering the WAF mid-crawl
                        continue
                    if ev is _FETCH_FAIL:
                        failed.append((u, slug, d))
                        continue
                    if not ev:
                        stats["no_event"] += 1
                        continue
                    city_slug = self._city_of(ev)
                    if city_slug not in _TRACKED:
                        stats["untracked"] += 1
                        continue  # event in a city we don't baseline -> irrelevant
                    stats["yielded"] += 1
                    yield RawPayload(source=self.source, city=city_slug,
                                     payload_id=slug, data=ev, url=ev.get("url"))

        yield from crawl(upcoming, conc)
        if state["blocked"]:
            self._record_block()
            print(f"[district-sitemap] 403 mid-crawl — WAF block after {stats['yielded']} events, "
                  "backing off (cooldown recorded, partial baseline kept)")
            return
        if failed:  # second, gentler pass so transient drops don't thin the baseline
            retry = list(failed)
            failed.clear()
            print(f"[district-sitemap] retrying {len(retry)} pages that failed to fetch")
            yield from crawl(retry, max(2, conc // 3))
            if state["blocked"]:
                self._record_block()
                print("[district-sitemap] 403 during retry pass — backing off (cooldown recorded)")
                return
        if failed:
            print(f"[district-sitemap] WARNING: {len(failed)} pages still unreachable "
                  f"(baseline may be incomplete): {[s for _, s, _ in failed[:5]]}")
        print(f"[district-sitemap] yielded {stats['yielded']} tracked-city events "
              f"(dropped: {stats['untracked']} untracked-city, {stats['no_event']} no-event-json)")

    def _fetch_detail(self, url: str):
        """Fetch one event page -> its Event JSON-LD dict, None (no Event LD on the
        page), _FETCH_FAIL (transient, retry), or _BLOCKED (WAF 403 -> abort)."""
        html = _http_get(url)
        if html is _BLOCKED:
            return _BLOCKED
        if html is None:
            return _FETCH_FAIL
        for block in _LD_EVENT.findall(html):
            try:
                d = json.loads(block)
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(d, dict) and d.get("@type") == "Event":
                return d
        return None

    @staticmethod
    def _city_of(ev: dict) -> str | None:
        loc = ev.get("location") or {}
        addr = loc.get("address") if isinstance(loc, dict) else None
        c = city_from_text(addr or "")
        if c:
            return c
        name = ev.get("name") or ""
        if "|" in name:
            c = normalize_city(name.rsplit("|", 1)[-1].strip())
            if c in _TRACKED:
                return c
        return city_from_text(name)

    def parse(self, raw: RawPayload) -> NormalizedEvent | None:
        ev = raw.data
        name = re.sub(r"\s*\|\s*[^|]+$", "", (ev.get("name") or "").strip()).strip()
        if not name:
            return None
        start_date = _ld_to_epoch_date(ev.get("startDate"))
        if start_date is not None and start_date < date.today():
            return None

        loc = ev.get("location") or {}
        venue = (loc.get("name") if isinstance(loc, dict) else None) or None
        if venue:
            venue = venue.split("|")[0].strip() or None

        offers = ev.get("offers") or {}
        if isinstance(offers, list):
            offers = offers[0] if offers else {}
        price_min = offers.get("lowPrice") if isinstance(offers, dict) else None
        price_max = offers.get("highPrice") if isinstance(offers, dict) else None
        # availability may sit on the aggregate or the individual offers
        avail = offers.get("availability") if isinstance(offers, dict) else None
        sub = offers.get("offers") if isinstance(offers, dict) else None
        if not avail and isinstance(sub, list):
            avails = {o.get("availability") for o in sub if isinstance(o, dict)}
            avail = "SoldOut" if avails == {"http://schema.org/SoldOut"} else next(iter(avails), None)
        sold_out = bool(avail) and "SoldOut" in str(avail)

        performers = ev.get("performer") or []
        if isinstance(performers, dict):
            performers = [performers]
        artists = [p.get("name") for p in performers
                   if isinstance(p, dict) and p.get("name")]

        def _f(x):
            try:
                return float(x)
            except (TypeError, ValueError):
                return None

        return NormalizedEvent(
            source=self.source,
            source_event_id=raw.payload_id,   # the event slug (stable)
            title=name,
            city=raw.city,
            city_slug=raw.city,
            venue=venue,
            category="sitemap",
            start_date=start_date,
            price_min=_f(price_min),
            price_max=_f(price_max),
            event_url=ev.get("url") or raw.url,
            flyer_url=ev.get("image"),
            artists_raw=artists,
            extra={"availability": str(avail) if avail else None, "sold_out": sold_out,
                   "baseline_source": "sitemap"},
            raw_hash=raw.content_hash(),
        )
