# pytrends alternative: Google Trends for a keyword list, as pandas DataFrames

**Read this first.** This is a small, free helper (MIT) for a **paid** service. It was written by Rudra Digital, who also
build and sell the service it calls: the [Google Trends Scraper](https://apify.com/rudra_digital/google-trends-scraper)
Actor on Apify. The helper costs nothing; the data costs **$0.004 per keyword that returns data** (price on
2026-12-05; the Actor's page is the authority). If a free option below does the job for you, use it.

## The options, free ones first

[pytrends](https://github.com/GeneralMills/pytrends) was the usual way to get Google Trends data from Python. Its
repository was archived in April 2025, and it is no longer maintained. If you need interest over time for a list of
keywords today:

1. **Google's own Trends API.** Announced in July 2025 as an alpha you apply for:
   [announcement](https://developers.google.com/search/blog/2025/07/trends-api),
   [sign-up](https://developers.google.com/search/apis/trends). If you are accepted, use it.
2. **Download CSVs from [trends.google.com](https://trends.google.com/trends/) by hand.** Fine for five keywords.
3. **A hosted scraper.** Several exist on the Apify Store, at different prices and with different outputs. Ours is one
   of them. This repository is a thin client for it.

## What this gives you

The same two things most pytrends scripts used, in the same shapes:

```python
from trends_bulk import Trends

result = Trends().fetch(["air fryer", "slow cooker", "zqxjv kwplm 3847"], geo="GB", timeframe="today 12-m")

result.interest_over_time().tail(3)
#             air fryer  slow cooker  isPartial
# date
# 2026-11-15         69           59      False
# 2026-11-22         76           58      False
# 2026-11-29         66           50       True

result.related_queries()["air fryer"]["top"].head(3)
#                   query  value
# 0       air fryer ninja    100
# 1                 ninja     95
# 2  chicken in air fryer     60

result.status()
#             keyword   status  billable  points    error
# 0         air fryer       ok      True      53
# 1       slow cooker       ok      True      53
# 2  zqxjv kwplm 3847  no_data     False       0  NO_DATA

result.billable_keywords   # 2: the keyword without data was not charged
```

That output is from a real call on 2026-12-05 (United Kingdom, past 12 months; 72 seconds).

- **Any number of keywords.** They are sent 100 per run, one run after another.
- **No charge for keywords without data.** A keyword Google has no data for, one with too little search volume for a
  reliable series, or one that fails is listed in `status()` and is not charged.
- **`max_cost_usd`** caps what one run may charge. The Actor stops cleanly at the cap and lists the keywords it did not
  reach as `not_processed`.
- **Nothing is lost silently.** If a run dies before writing a keyword (timed out, aborted, crashed), `status()` lists
  that keyword as `not_returned` with the run's final status; it was not charged.

## Install

```bash
pip install "git+https://github.com/PLP-N8n/pytrends-alternative"
```

Or copy [`trends_bulk.py`](trends_bulk.py) into your project: it is one file and needs only `pandas`.

You need an Apify account and an API token (Apify Console → Settings → API & Integrations). Put the token in the
`APIFY_TOKEN` environment variable, or pass `Trends(token="…")`. Apify's free plan includes $5 of prepaid usage every
month and needs no card.

## Coming from pytrends

| pytrends | here |
|---|---|
| `TrendReq(hl=…, tz=…)` | `Trends()` (token from `APIFY_TOKEN`) |
| `build_payload(kw_list, cat, timeframe, geo, gprop)` | `fetch(kw_list, cat=…, timeframe=…, geo=…, gprop=…)`: the same names and the same values |
| at most 5 keywords in a payload, all on one 0–100 scale | `compare=True` for 2–5 keywords on one shared scale. Without it, **each keyword is scaled on its own**, as if you had built one payload per keyword, and the list can be any length |
| `interest_over_time()` | `result.interest_over_time()`: a `date` index (UTC; with the time of day for `now 1-H` to `now 7-d`), one column per keyword, `isPartial` |
| `related_queries()` | `result.related_queries()`: `{keyword: {"top": DataFrame, "rising": DataFrame}}`; an empty list is `None` |
| HTTP 429, retries, proxies | not your problem: the Actor paces its requests and backs off |
| a keyword with no data: an empty frame | left out of the frame and listed in `result.status()` |

**Not supported:** interest by region, trending searches, related topics, suggestions, and custom date ranges
(`"2026-01-01 2026-03-31"`). `timeframe` is one of `now 1-H`, `now 4-H`, `now 1-d`, `now 7-d`, `today 1-m`,
`today 3-m`, `today 12-m`, `today 5-y`, `all`. If you need interest by region, other Actors on the Apify Store sell it.

## What to expect

- **Speed.** About 11–17 seconds per keyword with related queries on (measured on Apify in October 2026), plus a few
  seconds to start. The three-keyword call above took 72 seconds. A full run of 100 keywords takes 20–30 minutes;
  `fetch` waits for it. `related=False` saves one request per keyword.
- **Cost.** $0.004 per keyword with data: $0.40 for 100 keywords, $4 for 1,000. There is no start fee.
- **A run that delivers nothing ends as FAILED on Apify.** That is deliberate (it is never a "successful" run with no
  data). `fetch` does not raise for it: `result.status()` says why each keyword has no data.
- **Short timeframes have many points a day.** `now 1-d` returns a point about every 8 minutes and `now 7-d` one an
  hour (measured in December 2026), each with its own time in the index. This needs the Actor's build 0.1.14 or
  later, which is the default; on a run pinned to an older build `interest_over_time()` raises instead of dropping
  points.
- **The numbers are Google's.** Values are Google Trends' 0–100 index, not search volumes. The last point of a series
  is often partial (`isPartial`). Google asks for attribution: Google Trends (https://www.google.com/trends).

## Example: a keyword file to CSV

```bash
APIFY_TOKEN=… python examples/keywords_to_csv.py keywords.txt trends.csv --geo GB
```

[`examples/keywords_to_csv.py`](examples/keywords_to_csv.py) reads one keyword per line and writes the
interest-over-time table, and prints what was and was not charged.

## Development

```bash
pip install pandas pytest
pytest          # no network and no Apify account needed
```

Issues and pull requests are welcome. For a problem with the data itself, use the
[Actor's issue page](https://apify.com/rudra_digital/google-trends-scraper/issues).

## Licence

MIT. Not affiliated with Google, with Apify or with the pytrends project.
