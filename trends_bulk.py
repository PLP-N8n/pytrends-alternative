"""Google Trends for a list of keywords, in pytrends-shaped pandas DataFrames.

The data comes from the Google Trends Scraper Actor on Apify (https://apify.com/rudra_digital/google-trends-scraper),
a PAID service run by Rudra Digital, who also wrote this file: you need an Apify account and API token, and each
keyword that returns data costs what the Actor's page says (keywords with no data, too little volume or a failure are
listed and not charged). This module only starts a run, waits for it and reshapes the rows. It has no other network
calls and no dependency beyond pandas.

    from trends_bulk import Trends
    result = Trends().fetch(["air fryer", "slow cooker", "rice cooker"], geo="GB")
    result.interest_over_time()   # DataFrame: date index, one column per keyword, isPartial
    result.related_queries()      # {keyword: {"top": DataFrame, "rising": DataFrame}}
    result.status()               # DataFrame: what happened to every keyword, and whether it was charged
"""

from __future__ import annotations

import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable, Iterable

import pandas as pd

__version__ = "0.1.1"

ACTOR = "rudra_digital~google-trends-scraper"
API = "https://api.apify.com/v2"
MAX_KEYWORDS_PER_RUN = 100
def _when(point: dict[str, Any]) -> pd.Timestamp:
    """The start of the point's period: UTC, no time zone attached. `time` when the Actor gave one, else the date."""
    stamp = pd.Timestamp(point.get("time") or point["date"])
    return stamp.tz_convert(None) if stamp.tzinfo is not None else stamp


TIMEFRAMES = ("now 1-H", "now 4-H", "now 1-d", "now 7-d", "today 1-m", "today 3-m", "today 12-m", "today 5-y", "all")
GPROPS = ("", "images", "news", "froogle", "youtube")
FINISHED = ("SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT")


class TrendsError(RuntimeError):
    """The Apify API refused a request, or a run could not be started or read."""


@dataclass
class Result:
    """What one or more runs returned: the Actor's rows as written, one per keyword, and the run records."""

    rows: list[dict[str, Any]]
    runs: list[dict[str, Any]] = field(default_factory=list)

    def status(self) -> pd.DataFrame:
        """One line per keyword: its status, whether it was billable, and the error code if it has one."""
        return pd.DataFrame(
            [
                {
                    "keyword": r.get("keyword"),
                    "status": r.get("status"),
                    "billable": bool(r.get("billable")),
                    "points": r.get("pointCount", 0),
                    "error": (r.get("error") or {}).get("code") or "",
                }
                for r in self.rows
            ],
            columns=["keyword", "status", "billable", "points", "error"],
        )

    def interest_over_time(self) -> pd.DataFrame:
        """pytrends' shape: a `date` index, one integer column per keyword that returned data, then `isPartial`.

        The index is the start of each period in UTC, without a time zone attached. For the timeframes up to 7 days
        Google returns many points a day (about every 8 minutes for `now 1-d`, hourly for `now 7-d`); the index then
        carries the time of day. That needs the Actor's build 0.1.14 or later (5 December 2026), which is what a
        run uses unless you pinned an older build: older builds gave each point only its date, so the points of one
        day could not be told apart, and this raises rather than hand back a frame with most of them missing.

        Without `compare`, every keyword is on its OWN 0-100 scale (as if you had built one pytrends payload per
        keyword). With `compare=True`, the 2-5 keywords share one scale, as in a single pytrends payload.
        Keywords with no data are left out, as pytrends leaves them out; `status()` lists them.
        """
        columns: dict[str, pd.Series] = {}
        partial: dict[str, bool] = {}
        for row in self.rows:
            if row.get("status") != "ok":
                continue
            points = row.get("points") or []
            series = {_when(p): p["value"] for p in points}
            if len(series) != len(points):
                raise TrendsError(
                    f"{row['keyword']!r}: {len(points)} points share {len(series)} dates, so they cannot be told apart. "
                    "The run used a build of the Actor older than 0.1.14, which gave a point no time of day: "
                    "run it again on the current build (the default).")
            columns[row["keyword"]] = pd.Series(series, dtype="Int64")
            for p in points:
                partial[_when(p)] = partial.get(_when(p), False) or bool(p.get("isPartial"))
        if not columns:
            return pd.DataFrame()
        frame = pd.DataFrame(columns)
        frame["isPartial"] = pd.Series(partial)
        frame.index = pd.DatetimeIndex(frame.index)
        frame.index.name = "date"
        return frame.sort_index()

    def related_queries(self) -> dict[str, dict[str, pd.DataFrame | None]]:
        """pytrends' shape: {keyword: {"top": DataFrame(query, value) or None, "rising": the same}}."""
        out: dict[str, dict[str, pd.DataFrame | None]] = {}
        for row in self.rows:
            related = row.get("relatedQueries")
            if row.get("status") != "ok" or not isinstance(related, dict):
                continue
            out[row["keyword"]] = {
                kind: (pd.DataFrame(related[kind])[["query", "value"]] if related.get(kind) else None)
                for kind in ("top", "rising")
            }
        return out

    @property
    def billable_keywords(self) -> int:
        """How many keywords the Actor marked billable (status `ok`). Each is charged once, at the Actor's price."""
        return sum(1 for r in self.rows if r.get("billable"))


def _not_returned(keyword: str, run_status: str) -> dict[str, Any]:
    return {
        "keyword": keyword, "status": "not_returned", "billable": False, "points": [], "pointCount": 0,
        "relatedQueries": None,
        "error": {"code": f"RUN_{run_status}", "message": f"the run ended {run_status} without writing a row for this keyword"},
    }


class Trends:
    """Starts runs of the Actor and reads their results. `token` defaults to the APIFY_TOKEN environment variable."""

    def __init__(
        self,
        token: str | None = None,
        *,
        actor: str = ACTOR,
        opener: Callable[..., Any] = urllib.request.urlopen,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._token = token or os.environ.get("APIFY_TOKEN") or ""
        if not self._token:
            raise TrendsError("no Apify API token: pass token=... or set APIFY_TOKEN (Apify Console > Settings > API & Integrations)")
        self._actor, self._open, self._sleep = actor.replace("/", "~"), opener, sleep

    # The token travels in the Authorization header only, never in a URL (URLs end up in logs).
    def _call(self, method: str, path: str, body: Any = None) -> Any:
        request = urllib.request.Request(
            f"{API}{path}",
            method=method,
            data=None if body is None else json.dumps(body).encode("utf-8"),
            headers={"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"},
        )
        try:
            with self._open(request, timeout=120) as response:
                return json.loads(response.read() or b"null")
        except urllib.error.HTTPError as exc:
            try:
                detail = (json.loads(exc.read() or b"{}").get("error") or {}).get("message", "")
            except (ValueError, AttributeError):
                detail = ""
            raise TrendsError(f"Apify answered HTTP {exc.code} to {method} {path.split('?')[0]}: {detail}".rstrip(": ")) from None
        except (urllib.error.URLError, OSError) as exc:
            raise TrendsError(f"could not reach the Apify API: {type(exc).__name__}") from None

    def _run(self, run_input: dict[str, Any], max_cost_usd: float | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        query = {"waitForFinish": "60"}
        if max_cost_usd is not None:
            # Exactly the number given, in plain digits: formatting to a fixed number of places could round a cap UP.
            query["maxTotalChargeUsd"] = format(Decimal(repr(max_cost_usd)), "f")
        run = self._call("POST", f"/acts/{self._actor}/runs?{urllib.parse.urlencode(query)}", run_input)["data"]
        while run["status"] not in FINISHED:
            self._sleep(2)
            run = self._call("GET", f"/actor-runs/{run['id']}?waitForFinish=60")["data"]
        rows = self._call("GET", f"/datasets/{run['defaultDatasetId']}/items?clean=true&format=json")
        return run, rows if isinstance(rows, list) else []

    def fetch(
        self,
        kw_list: Iterable[str],
        *,
        cat: int = 0,
        timeframe: str = "today 12-m",
        geo: str = "",
        gprop: str = "",
        compare: bool = False,
        related: bool = True,
        max_cost_usd: float | None = None,
    ) -> Result:
        """Fetch a keyword list. The argument names follow pytrends' `build_payload` where the two agree.

        - `kw_list`: any number of keywords; they are sent 100 per run, one run after another.
        - `compare=True`: 2-5 keywords on one shared 0-100 scale (one pytrends payload). Otherwise each keyword is
          scaled on its own.
        - `timeframe`: one of TIMEFRAMES (the same strings pytrends uses). Custom date ranges are not supported.
        - `max_cost_usd`: the most ONE run may charge, sent exactly as given; the Actor stops cleanly at it and lists
          the keywords it did not reach as `not_processed`. With more than 100 keywords it applies to each run of 100.
        A run that delivers nothing ends FAILED on Apify by design; its rows still say why, so no error is raised here.
        A keyword the run never wrote a row for (the run timed out, was aborted or crashed) is listed with the status
        `not_returned` and the run's final status as its error; it was not charged.
        """
        keywords, seen = [], set()
        for word in (str(k).strip() for k in kw_list):
            if word and word.casefold() not in seen:
                seen.add(word.casefold())
                keywords.append(word)
        if not keywords:
            raise ValueError("kw_list holds no keyword")
        if timeframe not in TIMEFRAMES:
            raise ValueError(f"timeframe must be one of {', '.join(TIMEFRAMES)}; custom date ranges are not supported")
        if gprop not in GPROPS:
            raise ValueError("gprop must be '' (web search), 'images', 'news', 'froogle' or 'youtube'")
        if compare and not 2 <= len(keywords) <= 5:
            raise ValueError("compare puts 2-5 keywords on one scale; Google allows no more")
        if "isPartial" in keywords:
            raise ValueError("the keyword 'isPartial' would overwrite the isPartial column of interest_over_time(); fetch it on its own with another client")
        if max_cost_usd is not None and (
            isinstance(max_cost_usd, bool) or not isinstance(max_cost_usd, (int, float))
            or not math.isfinite(max_cost_usd) or max_cost_usd <= 0
        ):
            raise ValueError("max_cost_usd must be a positive number (US dollars one run may charge)")
        result = Result(rows=[])
        for start in range(0, len(keywords), MAX_KEYWORDS_PER_RUN):
            run_input = {
                "keywords": keywords[start:start + MAX_KEYWORDS_PER_RUN],
                "compare": compare,
                "geo": geo,
                "timeRange": timeframe,
                "category": cat,
                "property": gprop,
                "includeRelatedQueries": related,
            }
            run, rows = self._run(run_input, max_cost_usd)
            result.runs.append(run)
            result.rows.extend(rows)
            # The Actor writes a row for every keyword, even when it stops early. A run that dies (timed out, aborted,
            # crashed) can leave keywords with no row at all: list them, so a lost keyword never looks like "no data".
            returned = {str(r.get("keyword", "")).casefold() for r in rows}
            result.rows.extend(_not_returned(word, run["status"]) for word in run_input["keywords"] if word.casefold() not in returned)
        return result
