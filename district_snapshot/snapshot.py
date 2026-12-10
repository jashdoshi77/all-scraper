"""Snapshot District's public events sitemap into district/district_master.csv.

Runs OUTSIDE the Blinkit cluster (GitHub Action or a laptop) because District's WAF 403s the
cluster. SupplyGap ingests the CSV like every other master file. Exits non-zero (and writes
nothing) if blocked or the result is implausibly small, so a bad run never wipes a good CSV.
"""
import csv, json, os, sys, tempfile
from pathlib import Path

from app.adapters.district import DistrictSitemapAdapter

OUT = Path(os.environ.get("OUT", "district/district_master.csv"))
LIMIT = int(os.environ.get("SNAPSHOT_LIMIT", "0"))      # test only
MIN_EVENTS = int(os.environ.get("MIN_EVENTS", "500"))
COLS = ["source_event_id", "title", "city", "city_slug", "venue", "category", "start_date",
        "price_min", "price_max", "event_url", "flyer_url", "artists_raw", "extra"]


def main() -> int:
    conf = {"rate_limit": 0.3, "jitter": 0.2, "sitemap_concurrency": 5}
    ad = DistrictSitemapAdapter(conf, Path(tempfile.mkdtemp()))
    rows, bad = [], 0
    for raw in ad.discover(None):
        try:
            ev = ad.parse(raw)
        except Exception as e:  # one bad page must not kill the run
            bad += 1
            continue
        if ev is None:
            continue
        rows.append([ev.source_event_id, ev.title, ev.city, ev.city_slug or "", ev.venue or "",
                     ev.category or "", ev.start_date.isoformat() if ev.start_date else "",
                     ev.price_min if ev.price_min is not None else "",
                     ev.price_max if ev.price_max is not None else "",
                     ev.event_url or "", ev.flyer_url or "",
                     json.dumps(ev.artists_raw), json.dumps(ev.extra, default=str)])
        if LIMIT and len(rows) >= LIMIT:
            break
    print(f"parsed {len(rows)} events ({bad} parse errors)")
    if not LIMIT and len(rows) < MIN_EVENTS:
        print(f"only {len(rows)} < {MIN_EVENTS}: looks blocked/partial — NOT writing", file=sys.stderr)
        return 2
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f); w.writerow(COLS); w.writerows(rows)
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
