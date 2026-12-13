"""Shared master-CSV engine for the daily jobs.

Every platform folder keeps ONE master CSV that only ever grows:
  * each row has `scrape_date` = the (IST) day it was first added;
  * each day the job finds the events that are NOT yet "done" in the master and appends their rows below;
  * an event already "done" in the master is skipped (never re-measured, never duplicated);
  * an event whose only rows are placeholders (sold out, not live, error ...) is retried: its old
    placeholder rows are replaced by the new rows, so such an event is never lost.
"""
import csv
import os
import tempfile
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))


def today():
    return datetime.now(IST).strftime("%Y-%m-%d")


def read(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write(path, cols, rows):
    fd, tmp = tempfile.mkstemp(suffix=".csv", dir=os.path.dirname(os.path.abspath(path)))
    with os.fdopen(fd, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def done_keys(rows, key_col, is_done):
    """Keys that have at least one finished row (finished = is_done(row))."""
    return {r[key_col] for r in rows if r.get(key_col) and is_done(r)}


def is_test(r):
    """Obvious test listing: the page address ends in -test/-testing/-dummy AND the event name ends with the same word
    (e.g. 'The Festival ... test' at .../the-event-of-club-test). Real shows such as 'Test Dose' or 'Sanity Testing - ...' do not match."""
    slug = (r.get("event_url") or "").split("?")[0].rstrip("/").rsplit("/", 1)[-1].lower()
    name = (r.get("event_name") or "").strip().lower()
    for w in ("test", "testing", "dummy"):
        if slug.endswith("-" + w) and name.endswith(w) and not name.startswith(w):
            return True
    return False


def merge(path, cols, new_rows, key_col, is_done, date=None):
    """Append `new_rows` for events not yet done. Returns (appended_rows, new_events, retried_events, skipped_events)."""
    date = date or today()
    new_rows = [r for r in new_rows if not is_test(r)]
    old = read(path)
    done = done_keys(old, key_col, is_done)
    by_key = {}
    for r in new_rows:
        by_key.setdefault(r[key_col], []).append(r)
    old_keys = {r[key_col] for r in old}
    take = {k: v for k, v in by_key.items() if k not in done}
    skipped = len(by_key) - len(take)
    retried = {k for k in take if k in old_keys}
    kept = [r for r in old if r[key_col] not in retried]       # drop the placeholders of events being retried
    add = []
    for k, rows in take.items():
        for r in rows:
            add.append({**r, "scrape_date": date})
    write(path, cols, kept + add)
    return len(add), len(take) - len(retried), len(retried), skipped


def first_url(v):
    """The first http(s) URL inside a value that may be a string, a list or a list of dicts (as some APIs return images)."""
    import re
    m = re.search(r"https?://[^\s'\"\]\[,}{]+", str(v or ""))
    return m.group(0) if m else ""


def backfill_column(path, cols, key_col, col, mapping):
    """Fill the blank `col` of existing rows from {key: value}, and rewrite the file with the current column list (so a newly
    added column appears in old files). Never overwrites a value that is already there. Returns the number of cells filled."""
    rows = read(path)
    if not rows:
        return 0
    n = 0
    for r in rows:
        v = mapping.get(r.get(key_col))
        if v and not r.get(col):
            r[col] = v
            n += 1
    write(path, cols, rows)
    return n


def parallel(items, fn, workers, deadline, chunk=None):
    """Run fn(item) on a few threads at once (each call keeps its own pacing, so the request rate is `workers` times one
    connection's - keep it small). Yields (position, item, result) in order. Stops taking new work after `deadline`
    (checked every `chunk` items); an exception raised by fn is re-raised here. Used so a daily run ends in minutes."""
    import time
    from concurrent.futures import ThreadPoolExecutor
    chunk = chunk or max(workers * 4, 8)
    with ThreadPoolExecutor(workers) as ex:
        for s in range(0, len(items), chunk):
            if time.time() > deadline:
                return
            part = items[s:s + chunk]
            for k, res in enumerate(ex.map(fn, part)):
                yield s + k + 1, part[k], res


def flag_zero_fee(path, cols, fee_col, price_col):
    """Measured rows whose fee is 0 although the ticket is paid get fee_flag = 'zero fee' (so a reader does not mistake them for a miss)."""
    rows = read(path)
    n = 0
    for r in rows:
        try:
            z = r.get("fee_status") == "measured" and float(r.get(price_col) or 0) > 0 and not float(r.get(fee_col) or 0)
        except ValueError:
            z = False
        r["fee_flag"] = "zero fee (site charged no fee on this ticket)" if z else ""
        n += z
    write(path, cols, rows)
    return n


def og_image(html):
    """The page's own share image (og:image), or ''."""
    import re
    m = re.search(r'og:image"[^>]*content="([^"]+)"', html) or re.search(r'content="([^"]+)"[^>]*og:image', html)
    return m.group(1) if m else ""


def backfill_by_fetch(path, cols, key_col, url_col, col, fetch, budget_s, workers=2, label=""):
    """Rows whose `col` is still blank: call fetch(url) -> image URL ('' if none) for each such event (one call per event),
    within `budget_s` seconds, and fill the column. This is the fallback for events the platform's list gives no image for."""
    import time
    rows = read(path)
    todo = {}
    for r in rows:
        if r.get(key_col) and r.get(url_col) and not r.get(col):
            todo.setdefault(r[key_col], r[url_col])
    got, tried = {}, 0
    for _, (k, url), img in parallel(list(todo.items()), lambda t: fetch(t[1]), workers, time.time() + budget_s):
        tried += 1
        if img:
            got[k] = img
    n = backfill_column(path, cols, key_col, col, got) if got else 0
    print(f"{label} image fallback (event page): {len(todo)} events lacked one, tried {tried}, found {len(got)}, filled {n} rows", flush=True)
    return n
