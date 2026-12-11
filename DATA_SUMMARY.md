# Daily scrape - data summary (11 Dec 2026)

**Table 1 - what our daily master holds (as of 11 Dec 2026)**

| Platform | Events in master | Upcoming (11 Dec+) | Fee captured | Free (no fee) | Other (sold out / not live / retried) | With flyer image |
|---|---|---|---|---|---|---|
| thumpN | 822 | 810 | 795 | 17 | 10 | 797 |
| Offlyn | 391 | 383 | 345 | 46 | 0 | 378 |
| SortMyScene | 1502 | 1497 | 1080 | 278 | 144 | 1418 |
| Skillbox | 459 | 453 | 364 | 59 | 36 | 448 |
| Swiggy Scenes | 2610 | 2553 | 2196 | 302 | 112 | 1989 |

**Table 2 - rows and fee levels**

| Platform | Rows (1 per event x ticket tier) | Median fee % of ticket | Fee % range |
|---|---|---|---|
| thumpN | 1483 | 8.3% | 2.4% - 15.3% |
| Offlyn | 599 | 5.9% | 5.9% - 5.9% |
| SortMyScene | 2319 | 3.5% | 3.0% - 10.6% |
| Skillbox | 674 | 9.4% | 1.9% - 13.9% |
| Swiggy Scenes | 3686 | 10.0% | 5.6% - 14.0% |

Each master is one CSV per platform that only grows: one row per event x ticket tier (cheapest and priciest paid tier), with scrape_date, fee, image_url and fee_flag columns. Master files: thumpn/thumpn_master.csv, offlyn/offlyn_master.csv, sortmyscene/sortmyscene_master.csv, skillbox/skillbox_master.csv, swiggy/swiggy_master.csv.
