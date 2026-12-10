"""Progress + ETA of the theatre/comedy scrape:  .venv/bin/python bms/progress.py"""
import json, os, re, time, collections
HERE = os.path.dirname(os.path.abspath(__file__))
s = json.load(open(os.path.join(HERE, "processed_theatre.json")))
c = collections.Counter(e.get("status") for e in s.values())
final = ("done", "skipped_free", "skipped_queue", "skipped_wrong_city", "skipped_registration", "skipped_consent")
settled = sum(n for k, n in c.items() if k in final)
open_ = [e for e in s.values() if e.get("status") not in final and e.get("attempts", 0) < 3]
print(f"{time.strftime('%a %H:%M')}  events {len(s)}  | measured (done) {c['done']}  | settled with a reason {settled - c['done']}  | still open {len(open_)}")
print("   ", dict(c.most_common()))
log = open(os.path.join(HERE, "theatre_run.log"), encoding="utf-8").read()
run = log[log.rfind("To process:"):]
fin = re.findall(r"^\s+(done|partial|rate_limited|skipped_\w+) in (\d+)s", run, re.M)
age = time.time() - os.stat(os.path.join(HERE, "theatre_run.log")).st_mtime
started = re.search(r"To process: (\d+)", run)
print(f"    this run: {len(fin)} events finished | log last written {age/60:.0f} min ago | rate-limit hits: {len(re.findall('RATE-LIMITED', run))}")
import datetime as dt
now = dt.datetime.now()
recent = [x for x in (e.get("capturedAt") for e in s.values()) if x and (now - dt.datetime.strptime(x, "%Y-%m-%dT%H:%M:%S")).total_seconds() < 3600]
if len(recent) >= 8:
    print(f"    last hour: {len(recent)} events measured  ->  ~{len(open_) / len(recent):.1f} h for the {len(open_)} still open at this pace")
else:
    print(f"    last hour: only {len(recent)} measured so far - not enough data for an estimate yet")
