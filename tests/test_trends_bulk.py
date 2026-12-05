"""The client, driven through a fake HTTP opener: no network, no Apify account. The rows have the Actor's shape
(its README shows a real one); the numbers here are made up for the tests."""

from __future__ import annotations

import io
import json
import urllib.error

import pandas as pd
import pytest

import trends_bulk
from trends_bulk import Result, Trends, TrendsError


def row(keyword, status="ok", values=(10, 55, 100), related=True, partial_last=True, compared=()):
    dates = ["2026-11-01", "2026-11-08", "2026-11-15"][: len(values)]
    ok = status == "ok"
    points = [{"date": d, "value": v, "isPartial": partial_last and i == len(values) - 1} for i, (d, v) in enumerate(zip(dates, values))]
    return {
        "keyword": keyword, "status": status, "billable": ok, "geo": "GB", "timeRange": "today 12-m",
        "comparedWith": list(compared), "points": points if status in ("ok", "low_volume") else [],
        "pointCount": len(points) if status in ("ok", "low_volume") else 0,
        "relatedQueries": {"top": [{"query": f"best {keyword}", "value": 100, "formattedValue": "100"}],
                           "rising": []} if ok and related else None,
        "error": None if ok else {"code": status.upper(), "message": "why"},
    }


class Response:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeApify:
    """Answers the three calls the client makes; records every request."""

    def __init__(self, datasets, statuses=("RUNNING", "SUCCEEDED"), fail=None):
        self.datasets, self.statuses, self.fail = list(datasets), list(statuses), fail
        self.requests, self.started = [], 0

    def __call__(self, request, timeout=None):
        url, method = request.full_url, request.get_method()
        body = json.loads(request.data) if request.data else None
        self.requests.append({"method": method, "url": url, "body": body, "auth": request.get_header("Authorization")})
        if self.fail:
            raise self.fail
        if method == "POST" and "/runs" in url:
            self.started += 1
            return Response({"data": {"id": f"run{self.started}", "status": self.statuses[0], "defaultDatasetId": f"ds{self.started}"}})
        if "/actor-runs/" in url:
            run_id = url.split("/actor-runs/")[1].split("?")[0]
            return Response({"data": {"id": run_id, "status": self.statuses[-1], "defaultDatasetId": "ds" + run_id[3:]}})
        if "/datasets/" in url:
            number = int(url.split("/datasets/ds")[1].split("/")[0])
            return Response(self.datasets[number - 1])
        raise AssertionError(f"unexpected request {method} {url}")


def client(fake):
    return Trends("TOKEN-123", opener=fake, sleep=lambda s: None)


def test_a_run_is_started_waited_for_and_read_and_the_token_stays_out_of_urls():
    fake = FakeApify([[row("air fryer"), row("kettle")]])
    result = client(fake).fetch(["air fryer", "kettle"], geo="GB")
    start, poll, read = fake.requests
    assert start["method"] == "POST" and "/acts/rudra_digital~google-trends-scraper/runs" in start["url"]
    assert start["body"] == {"keywords": ["air fryer", "kettle"], "compare": False, "geo": "GB", "timeRange": "today 12-m",
                             "category": 0, "property": "", "includeRelatedQueries": True}
    assert "/actor-runs/run1" in poll["url"] and "/datasets/ds1/items" in read["url"]
    assert all(r["auth"] == "Bearer TOKEN-123" for r in fake.requests)
    assert not any("TOKEN-123" in r["url"] for r in fake.requests), "the token must never be in a URL"
    assert [r["keyword"] for r in result.rows] == ["air fryer", "kettle"] and result.runs[0]["status"] == "SUCCEEDED"


def test_interest_over_time_has_pytrends_shape():
    result = Result(rows=[row("air fryer", values=(10, 55, 100)), row("kettle", values=(100, 40, 60))])
    frame = result.interest_over_time()
    assert list(frame.columns) == ["air fryer", "kettle", "isPartial"]
    assert frame.index.name == "date" and isinstance(frame.index, pd.DatetimeIndex)
    assert frame["air fryer"].tolist() == [10, 55, 100] and frame["kettle"].tolist() == [100, 40, 60]
    assert frame["isPartial"].tolist() == [False, False, True]


def intraday(keyword, times, values, with_time=True):
    points = [{"date": t[:10], **({"time": t} if with_time else {}), "value": v, "isPartial": False} for t, v in zip(times, values)]
    return {**row(keyword), "timeRange": "now 1-d", "points": points, "pointCount": len(points)}


TIMES = ["2026-12-04T14:40:00Z", "2026-12-04T14:48:00Z", "2026-12-04T23:56:00Z", "2026-12-05T00:04:00Z"]


def test_points_within_one_day_keep_their_time_of_day():
    result = Result(rows=[intraday("coffee", TIMES, (37, 40, 12, 100)), intraday("tea", TIMES, (5, 6, 7, 8))])
    frame = result.interest_over_time()
    assert len(frame) == 4 and frame["coffee"].tolist() == [37, 40, 12, 100] and frame["tea"].tolist() == [5, 6, 7, 8]
    assert isinstance(frame.index, pd.DatetimeIndex) and frame.index.tz is None and frame.index.name == "date"
    assert [str(stamp) for stamp in frame.index] == ["2026-12-04 14:40:00", "2026-12-04 14:48:00", "2026-12-04 23:56:00", "2026-12-05 00:04:00"]


def test_a_daily_series_with_times_has_the_same_index_as_one_without():
    rows = row("air fryer", values=(10, 55, 100))
    timed = {**rows, "points": [{**p, "time": p["date"] + "T00:00:00Z"} for p in rows["points"]]}
    plain, with_time = Result(rows=[rows]).interest_over_time(), Result(rows=[timed]).interest_over_time()
    assert plain.equals(with_time) and [str(stamp.date()) for stamp in plain.index] == ["2026-11-01", "2026-11-08", "2026-11-15"]
    assert plain.index.tz is None and all(stamp.hour == 0 for stamp in plain.index)


def test_points_an_older_build_gave_only_a_date_are_refused_not_silently_dropped():
    # Before build 0.1.14 a `now 1-d` row held 181 points on two dates; keyed by date, 179 of them would vanish.
    result = Result(rows=[intraday("coffee", TIMES, (37, 40, 12, 100), with_time=False)])
    with pytest.raises(TrendsError, match="'coffee': 4 points share 2 dates.*older than 0.1.14"):
        result.interest_over_time()
    assert result.status()["status"].tolist() == ["ok"], "the rest of the result is still readable"


def test_keywords_without_data_are_left_out_of_the_frame_and_listed_in_status():
    result = Result(rows=[row("air fryer"), row("zqxjv", status="no_data"), row("rare term", status="low_volume", values=(0, 0, 100))])
    assert list(result.interest_over_time().columns) == ["air fryer", "isPartial"]
    status = result.status()
    assert status["status"].tolist() == ["ok", "no_data", "low_volume"]
    assert status["billable"].tolist() == [True, False, False] and result.billable_keywords == 1
    assert status["error"].tolist() == ["", "NO_DATA", "LOW_VOLUME"]


def test_nothing_delivered_is_an_empty_frame_not_an_error():
    fake = FakeApify([[row("zqxjv", status="no_data")]], statuses=("RUNNING", "FAILED"))
    result = client(fake).fetch(["zqxjv"])
    assert result.interest_over_time().empty and result.related_queries() == {}
    assert result.runs[0]["status"] == "FAILED" and result.billable_keywords == 0


def test_related_queries_have_pytrends_shape():
    related = Result(rows=[row("air fryer"), row("kettle", related=False), row("zqxjv", status="no_data")]).related_queries()
    assert list(related) == ["air fryer"]
    assert list(related["air fryer"]["top"].columns) == ["query", "value"]
    assert related["air fryer"]["top"].iloc[0].tolist() == ["best air fryer", 100]
    assert related["air fryer"]["rising"] is None, "an empty list is None, as in pytrends"


def test_more_than_100_keywords_become_runs_of_100_in_order():
    words = [f"kw{i}" for i in range(230)]
    fake = FakeApify([[row(w) for w in words[:100]], [row(w) for w in words[100:200]], [row(w) for w in words[200:]]], statuses=("SUCCEEDED",))
    result = client(fake).fetch(words, max_cost_usd=0.4)
    starts = [r for r in fake.requests if r["method"] == "POST"]
    assert [len(s["body"]["keywords"]) for s in starts] == [100, 100, 30]
    assert all("maxTotalChargeUsd=0.4" in s["url"] and "0.4000" not in s["url"] for s in starts), "the cap applies to each run"
    assert [r["keyword"] for r in result.rows] == words and len(result.runs) == 3


def test_duplicates_and_blanks_are_removed_before_anything_is_sent():
    fake = FakeApify([[row("Air Fryer")]], statuses=("SUCCEEDED",))
    client(fake).fetch(["Air Fryer", " air fryer ", "", "AIR FRYER"])
    assert fake.requests[0]["body"]["keywords"] == ["Air Fryer"]


@pytest.mark.parametrize("kwargs, message", [
    ({"kw_list": []}, "no keyword"),
    ({"kw_list": ["a"], "timeframe": "2026-01-01 2026-02-01"}, "custom date ranges"),
    ({"kw_list": ["a"], "gprop": "maps"}, "gprop"),
    ({"kw_list": ["a"], "compare": True}, "2-5"),
    ({"kw_list": list("abcdef"), "compare": True}, "2-5"),
])
def test_bad_arguments_are_refused_before_any_request(kwargs, message):
    fake = FakeApify([])
    with pytest.raises(ValueError, match=message):
        client(fake).fetch(**kwargs)
    assert fake.requests == []


def test_compare_sends_one_comparison():
    fake = FakeApify([[row("a", compared=("b",)), row("b", compared=("a",))]], statuses=("SUCCEEDED",))
    client(fake).fetch(["a", "b"], compare=True, timeframe="today 5-y", gprop="youtube", cat=71, related=False)
    assert fake.requests[0]["body"] == {"keywords": ["a", "b"], "compare": True, "geo": "", "timeRange": "today 5-y",
                                        "category": 71, "property": "youtube", "includeRelatedQueries": False}


def test_an_api_refusal_is_one_clear_error_without_the_token():
    error = urllib.error.HTTPError("https://api.apify.com/v2/acts/x/runs", 401, "Unauthorized", {}, io.BytesIO(b'{"error":{"message":"User was not found or authentication token is not valid"}}'))
    with pytest.raises(TrendsError) as caught:
        client(FakeApify([], fail=error)).fetch(["a"])
    assert "HTTP 401" in str(caught.value) and "token is not valid" in str(caught.value) and "TOKEN-123" not in str(caught.value)


def test_a_network_failure_is_a_clear_error():
    with pytest.raises(TrendsError, match="could not reach the Apify API"):
        client(FakeApify([], fail=urllib.error.URLError("no route"))).fetch(["a"])


def test_no_token_is_refused_at_once(monkeypatch):
    monkeypatch.delenv("APIFY_TOKEN", raising=False)
    with pytest.raises(TrendsError, match="no Apify API token"):
        Trends()
    monkeypatch.setenv("APIFY_TOKEN", "FROM-ENV")
    assert Trends(opener=FakeApify([]))._token == "FROM-ENV"


# Review findings (Codex, 2026-12-05) -----------------------------------------------------------------------------

@pytest.mark.parametrize("cap, sent", [(0.00399, "0.00399"), (0.4, "0.4"), (1, "1"), (0.1 + 0.2, "0.30000000000000004")])
def test_the_cost_cap_is_sent_as_given_and_never_rounded_up(cap, sent):
    fake = FakeApify([[row("a")]], statuses=("SUCCEEDED",))
    client(fake).fetch(["a"], max_cost_usd=cap)
    assert f"maxTotalChargeUsd={sent}" in fake.requests[0]["url"]


@pytest.mark.parametrize("cap", [0, -1, float("nan"), float("inf"), "0.5", True])
def test_a_cost_cap_that_is_not_a_positive_number_is_refused_before_any_request(cap):
    fake = FakeApify([])
    with pytest.raises(ValueError, match="max_cost_usd"):
        client(fake).fetch(["a"], max_cost_usd=cap)
    assert fake.requests == []


def test_keywords_a_dead_run_never_wrote_are_listed_not_lost():
    fake = FakeApify([[row("air fryer")]], statuses=("RUNNING", "TIMED-OUT"))
    result = client(fake).fetch(["air fryer", "Kettle", "toaster"])
    status = result.status()
    assert status["keyword"].tolist() == ["air fryer", "Kettle", "toaster"]
    assert status["status"].tolist() == ["ok", "not_returned", "not_returned"]
    assert status["error"].tolist() == ["", "RUN_TIMED-OUT", "RUN_TIMED-OUT"]
    assert status["billable"].tolist() == [True, False, False] and result.billable_keywords == 1
    assert list(result.interest_over_time().columns) == ["air fryer", "isPartial"]


def test_a_dead_run_with_no_rows_lists_every_keyword():
    fake = FakeApify([[]], statuses=("ABORTED",))
    result = client(fake).fetch(["a", "b"])
    assert result.status()["status"].tolist() == ["not_returned", "not_returned"] and result.interest_over_time().empty


def test_rows_are_matched_to_the_request_without_regard_to_case():
    fake = FakeApify([[row("AIR FRYER")]], statuses=("SUCCEEDED",))
    assert client(fake).fetch(["air fryer"]).status()["status"].tolist() == ["ok"]


def test_a_keyword_that_would_overwrite_the_ispartial_column_is_refused_before_any_request():
    fake = FakeApify([])
    with pytest.raises(ValueError, match="isPartial"):
        client(fake).fetch(["air fryer", "isPartial"])
    assert fake.requests == []


def test_the_module_names_the_actor_it_calls():
    assert trends_bulk.ACTOR == "rudra_digital~google-trends-scraper" and trends_bulk.MAX_KEYWORDS_PER_RUN == 100
