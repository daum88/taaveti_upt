"""Deterministic contract coverage for the extracted market-data external ports.

Each test drives one adapter through a monkeypatched external call so the
adapter's parsing, cleaning, and degraded-fallback behavior is verified offline
without any network, yfinance, or exchange-calendar access.
"""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pandas as pd
import pytest

from adapters.market_data import (
    market_calendar,
    wikipedia_universe,
    yfinance_company,
    yfinance_corporate_actions,
    yfinance_history,
    yfinance_news,
    yfinance_quotes,
)
from settings import load_settings

# ── wikipedia_universe ────────────────────────────────────


def test_fetch_sp500_normalizes_cleans_and_sorts_scraped_symbols(monkeypatch):
    frame = pd.DataFrame({"Symbol": ["MSFT", "brk.b", " aapl ", "", None]})
    monkeypatch.setattr(wikipedia_universe, "_scrape_wiki_table", lambda *_args, **_kwargs: frame)

    assert wikipedia_universe.fetch_sp500_tickers() == ["AAPL", "BRK-B", "MSFT"]


def test_fetch_sp500_limits_results_to_snapshot_watchlist_size(monkeypatch):
    settings = replace(load_settings(), watchlist_size=10)
    symbols = [f"T{index:03d}" for index in range(settings.watchlist_size + 25)]
    monkeypatch.setattr(wikipedia_universe, "_scrape_wiki_table", lambda *_a, **_k: pd.DataFrame({"Symbol": symbols}))

    assert len(wikipedia_universe.fetch_sp500_tickers(settings=settings)) == 10


def test_fetch_sp500_falls_back_to_nasdaq_when_sp500_scrape_is_empty(monkeypatch):
    nasdaq = pd.DataFrame({"Ticker": ["ADBE", "amzn"]})

    settings = load_settings()

    def fake_scrape(url, table_index=0):
        if url == settings.nasdaq100_wiki_url:
            return nasdaq
        return None

    monkeypatch.setattr(wikipedia_universe, "_scrape_wiki_table", fake_scrape)

    assert wikipedia_universe.fetch_sp500_tickers(settings=settings) == ["ADBE", "AMZN"]


def test_fetch_sp500_uses_hardcoded_fallback_when_all_scrapes_fail(monkeypatch):
    monkeypatch.setattr(wikipedia_universe, "_scrape_wiki_table", lambda *_a, **_k: None)

    tickers = wikipedia_universe.fetch_sp500_tickers()

    assert "AAPL" in tickers
    assert tickers == sorted(tickers)


# ── yfinance_corporate_actions ────────────────────────────


def test_fetch_recent_actions_normalizes_filters_and_keeps_valid_events(monkeypatch):
    class Ticker:
        splits = pd.Series(
            [4.0, 1.0],
            index=pd.to_datetime(["2026-08-04", "2026-08-05"]),
        )
        dividends = pd.Series(
            [0.25, 0.0, -0.1],
            index=pd.to_datetime(["2026-08-04", "2026-08-05", "2026-08-06"]),
        )

    monkeypatch.setattr(yfinance_corporate_actions.yf, "Ticker", lambda _: Ticker())

    actions = yfinance_corporate_actions.fetch_recent_actions(
        "NVDA",
        since=datetime(2026, 8, 4),
    )

    assert actions.splits == (yfinance_corporate_actions.StockSplit("2026-08-04", 4.0),)
    assert actions.dividends == (yfinance_corporate_actions.CashDividend("2026-08-04", 0.25),)


def test_fetch_recent_actions_degrades_to_empty_on_provider_failure(monkeypatch):
    monkeypatch.setattr(yfinance_corporate_actions.yf, "Ticker", lambda _: (_ for _ in ()).throw(RuntimeError("boom")))

    assert yfinance_corporate_actions.fetch_recent_actions("NVDA", since=datetime(2026, 8, 4)) == (
        yfinance_corporate_actions.CorporateActions((), ())
    )


# ── yfinance_news ─────────────────────────────────────────


def _ticker_returning(news):
    class Ticker:
        def __init__(self, _ticker):
            self.news = news

    return Ticker


def test_fetch_news_parses_iso_timestamp_and_provider(monkeypatch):
    published = (datetime.now(UTC) - timedelta(hours=1)).replace(microsecond=0)
    news = [
        {
            "content": {
                "title": "Earnings beat",
                "pubDate": published.isoformat().replace("+00:00", "Z"),
                "provider": {"displayName": "Reuters"},
                "canonicalUrl": {"url": "https://example.test/a"},
            }
        }
    ]
    monkeypatch.setattr(yfinance_news.yf, "Ticker", _ticker_returning(news))

    articles = yfinance_news.fetch_news("AAPL", lookback_hours=3)

    assert articles == [
        {
            "title": "Earnings beat",
            "publisher": "Reuters",
            "link": "https://example.test/a",
            "published_at": published.isoformat(),
        }
    ]


def test_fetch_news_skips_untitled_and_undated_articles(monkeypatch):
    news = [
        {"content": {"title": "", "pubDate": datetime.now(UTC).isoformat()}},
        {"content": {"title": "No date", "pubDate": "not-a-date"}},
    ]
    monkeypatch.setattr(yfinance_news.yf, "Ticker", _ticker_returning(news))

    assert yfinance_news.fetch_news("AAPL") == []


def test_fetch_news_filters_articles_outside_lookback_window(monkeypatch):
    old = (datetime.now(UTC) - timedelta(hours=10)).replace(microsecond=0)
    news = [
        {
            "content": {
                "title": "Stale",
                "pubDate": old.isoformat().replace("+00:00", "Z"),
                "provider": {"displayName": "Wire"},
                "canonicalUrl": {"url": "https://example.test/old"},
            }
        }
    ]
    monkeypatch.setattr(yfinance_news.yf, "Ticker", _ticker_returning(news))

    assert yfinance_news.fetch_news("AAPL", lookback_hours=3) == []


def test_fetch_news_degrades_to_empty_on_provider_error(monkeypatch):
    def raising(_ticker):
        raise RuntimeError("boom")

    monkeypatch.setattr(yfinance_news.yf, "Ticker", raising)

    assert yfinance_news.fetch_news("AAPL") == []


# ── yfinance_company ──────────────────────────────────────


def test_fetch_ticker_info_prefers_long_name(monkeypatch):
    class Ticker:
        info = {"longName": "Apple Inc.", "sector": "Technology", "marketCap": 3_000_000}

    monkeypatch.setattr(yfinance_company.yf, "Ticker", lambda _t: Ticker())

    assert yfinance_company.fetch_ticker_info("AAPL") == {
        "company_name": "Apple Inc.",
        "sector": "Technology",
        "market_cap": 3_000_000,
    }


def test_fetch_ticker_info_falls_back_to_short_name_then_symbol(monkeypatch):
    class Ticker:
        info = {"shortName": "Apple"}

    monkeypatch.setattr(yfinance_company.yf, "Ticker", lambda _t: Ticker())

    assert yfinance_company.fetch_ticker_info("AAPL") == {
        "company_name": "Apple",
        "sector": "Unknown",
        "market_cap": None,
    }


def test_fetch_ticker_info_degrades_to_symbol_on_provider_error(monkeypatch):
    def raising(_ticker):
        raise RuntimeError("boom")

    monkeypatch.setattr(yfinance_company.yf, "Ticker", raising)

    assert yfinance_company.fetch_ticker_info("XYZ") == {
        "company_name": "XYZ",
        "sector": "Unknown",
        "market_cap": None,
    }


# ── market_calendar ───────────────────────────────────────


def test_is_market_open_rejects_naive_time():
    with pytest.raises(ValueError):
        market_calendar.is_market_open(datetime(2026, 8, 4, 14, 0, 0))


def test_is_market_open_delegates_to_exchange_calendar(monkeypatch):
    captured = {}

    def fake_is_open(minute, ignore_breaks):
        captured["minute"] = minute
        captured["ignore_breaks"] = ignore_breaks
        return True

    monkeypatch.setattr(market_calendar.NYSE_CALENDAR, "is_open_on_minute", fake_is_open)

    assert market_calendar.is_market_open(datetime(2026, 8, 4, 14, 0, tzinfo=UTC)) is True
    assert captured["ignore_breaks"] is True


def test_is_market_open_fallback_uses_new_york_weekday_hours(monkeypatch):
    def raising(*_args, **_kwargs):
        raise RuntimeError("calendar unavailable")

    monkeypatch.setattr(market_calendar.NYSE_CALENDAR, "is_open_on_minute", raising)

    # 2026-08-04 is a Tuesday; 14:00 UTC is 10:00 New York (regular session).
    open_time = datetime(2026, 8, 4, 14, 0, tzinfo=UTC)
    # 2026-08-08 is a Saturday.
    weekend_time = datetime(2026, 8, 8, 14, 0, tzinfo=UTC)

    assert market_calendar.is_market_open(open_time) is True
    assert market_calendar.is_market_open(weekend_time) is False


def test_latest_completed_session_rejects_naive_time():
    with pytest.raises(ValueError):
        market_calendar.latest_completed_session(datetime(2026, 8, 4, 14, 0, 0))


def test_latest_completed_session_returns_last_session_whose_close_passed():
    # 2026-08-19 06:13 UTC is 02:13 New York; the Aug 19 session has not
    # started, so the latest completed session is Tuesday 2026-08-18.
    assert market_calendar.latest_completed_session(datetime(2026, 8, 19, 6, 13, tzinfo=UTC)) == date(2026, 8, 18)
    # After the close (20:00 UTC) the same-day session counts as completed.
    assert market_calendar.latest_completed_session(datetime(2026, 8, 19, 21, 0, tzinfo=UTC)) == date(2026, 8, 19)
    # On a Sunday the latest completed session is Friday 2026-08-14.
    assert market_calendar.latest_completed_session(datetime(2026, 8, 16, 12, 0, tzinfo=UTC)) == date(2026, 8, 14)


def test_latest_completed_session_fallback_uses_new_york_weekday_hours(monkeypatch):
    def raising(*_args, **_kwargs):
        raise RuntimeError("calendar unavailable")

    monkeypatch.setattr(market_calendar.NYSE_CALENDAR, "sessions_in_range", raising)

    # 2026-08-19 06:13 UTC is 02:13 New York -> previous weekday, Aug 18.
    assert market_calendar.latest_completed_session(datetime(2026, 8, 19, 6, 13, tzinfo=UTC)) == date(2026, 8, 18)
    # 2026-08-19 21:00 UTC is 17:00 New York -> the same-day session completed.
    assert market_calendar.latest_completed_session(datetime(2026, 8, 19, 21, 0, tzinfo=UTC)) == date(2026, 8, 19)
    # Sunday 2026-08-16 -> Friday 2026-08-14.
    assert market_calendar.latest_completed_session(datetime(2026, 8, 16, 12, 0, tzinfo=UTC)) == date(2026, 8, 14)


def test_closed_intervals_between_merges_holiday_with_weekend():
    # Labor Day 2026-09-07 (Monday) merges with the preceding weekend into one
    # interval: Saturday 2026-09-05 00:00 New York (04:00 UTC, EDT) through
    # Tuesday 2026-09-08 00:00 New York.
    intervals = market_calendar.closed_intervals_between(date(2026, 9, 4), date(2026, 9, 8))

    assert intervals == [(datetime(2026, 9, 5, 4, 0, tzinfo=UTC), datetime(2026, 9, 8, 4, 0, tzinfo=UTC))]


def test_closed_intervals_between_skips_open_weekdays():
    assert market_calendar.closed_intervals_between(date(2026, 9, 2), date(2026, 9, 4)) == []
    assert market_calendar.closed_intervals_between(date(2026, 9, 8), date(2026, 9, 4)) == []


def test_closed_intervals_between_fallback_marks_only_weekends(monkeypatch):
    def raising(*_args, **_kwargs):
        raise RuntimeError("calendar unavailable")

    monkeypatch.setattr(market_calendar.NYSE_CALENDAR, "sessions_in_range", raising)

    # Friday 2026-09-04 through Monday 2026-09-07: the fallback cannot identify
    # the Labor Day holiday, so only the weekend closes.
    intervals = market_calendar.closed_intervals_between(date(2026, 9, 4), date(2026, 9, 7))

    assert intervals == [(datetime(2026, 9, 5, 4, 0, tzinfo=UTC), datetime(2026, 9, 7, 4, 0, tzinfo=UTC))]


# ── yfinance_history ──────────────────────────────────────


def _ohlcv_frame(dates, rows):
    return pd.DataFrame(rows, index=pd.DatetimeIndex(dates), columns=["Open", "High", "Low", "Close", "Volume"])


def _history_ticker(frame):
    class Ticker:
        def __init__(self, _ticker):
            self._frame = frame

        def history(self, **_kwargs):
            return self._frame

    return Ticker


def test_fetch_ohlcv_rounds_prices_and_drops_incomplete_rows(monkeypatch):
    frame = _ohlcv_frame(
        ["2026-08-03", "2026-08-04"],
        [
            [10.123456, 11.5, 9.98765, 10.4, 1000],
            [float("nan"), 12.0, 11.0, 11.5, 2000],
        ],
    )
    monkeypatch.setattr(yfinance_history.yf, "Ticker", _history_ticker(frame))

    assert yfinance_history.fetch_ohlcv("AAPL") == [
        {"date": "2026-08-03", "open": 10.1235, "high": 11.5, "low": 9.9876, "close": 10.4, "volume": 1000}
    ]


def test_fetch_ohlcv_uses_intraday_timestamp_key_for_interval(monkeypatch):
    frame = _ohlcv_frame(["2026-08-04 14:30:00"], [[10.0, 10.5, 9.9, 10.2, 500]])
    monkeypatch.setattr(yfinance_history.yf, "Ticker", _history_ticker(frame))

    records = yfinance_history.fetch_ohlcv("AAPL", interval="1m")

    assert records[0]["date"] == "2026-08-04T14:30"


def test_fetch_ohlcv_degrades_to_empty_on_provider_error(monkeypatch):
    def raising(_ticker):
        raise RuntimeError("boom")

    monkeypatch.setattr(yfinance_history.yf, "Ticker", raising)

    assert yfinance_history.fetch_ohlcv("AAPL") == []


def test_fetch_ohlcv_batch_returns_records_for_single_ticker(monkeypatch):
    frame = _ohlcv_frame(["2026-08-03"], [[10.0, 10.5, 9.9, 10.2, 500]])
    monkeypatch.setattr(yfinance_history.yf, "download", lambda *_a, **_k: frame)

    assert yfinance_history.fetch_ohlcv_batch(["AAPL"]) == {
        "AAPL": [{"date": "2026-08-03", "open": 10.0, "high": 10.5, "low": 9.9, "close": 10.2, "volume": 500}]
    }


def test_fetch_ohlcv_batch_handles_single_ticker_multiindex_and_excludes_unfinished_session(monkeypatch):
    frame = pd.DataFrame(
        {"Open": [100, 101], "High": [102, 103], "Low": [99, 100], "Close": [101, 102], "Volume": [1000, 500]},
        index=pd.to_datetime(["2026-09-21", "2026-09-22"]),
    )
    grouped = pd.concat({"AAPL": frame}, axis=1)
    monkeypatch.setattr(yfinance_history.yf, "download", lambda *_a, **_k: grouped)
    monkeypatch.setattr(yfinance_history, "latest_completed_session", lambda: date(2026, 9, 21))

    result = yfinance_history.fetch_ohlcv_batch(["AAPL"])

    assert result == {
        "AAPL": [{"date": "2026-09-21", "open": 100, "high": 102, "low": 99, "close": 101, "volume": 1000}]
    }


def test_fetch_ohlcv_batch_splits_grouped_frame_per_ticker(monkeypatch):
    index = pd.DatetimeIndex(["2026-08-03"])
    columns = pd.MultiIndex.from_product([["AAPL", "MSFT"], ["Open", "High", "Low", "Close", "Volume"]])
    frame = pd.DataFrame([[1.0, 2.0, 0.5, 1.5, 100, 3.0, 4.0, 2.5, 3.5, 200]], index=index, columns=columns)
    monkeypatch.setattr(yfinance_history.yf, "download", lambda *_a, **_k: frame)

    result = yfinance_history.fetch_ohlcv_batch(["AAPL", "MSFT"])

    assert result["AAPL"][0]["close"] == 1.5
    assert result["MSFT"][0]["close"] == 3.5


def test_fetch_ohlcv_batch_returns_empty_without_tickers():
    assert yfinance_history.fetch_ohlcv_batch([]) == {}


def test_fetch_ohlcv_batch_degrades_to_empty_on_provider_error(monkeypatch):
    def raising(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(yfinance_history.yf, "download", raising)

    assert yfinance_history.fetch_ohlcv_batch(["AAPL"]) == {}


# ── yfinance_quotes ───────────────────────────────────────


@pytest.fixture(autouse=True)
def quote_clock(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, _):
            return datetime(2026, 8, 4, 20, 30, tzinfo=UTC)

    monkeypatch.setattr(yfinance_quotes, "datetime", Clock)


def test_fetch_prices_batch_computes_change_from_prior_session(monkeypatch):
    index = pd.DatetimeIndex(["2026-08-03", "2026-08-04"])
    closes = pd.DataFrame({"AAPL": [100.0, 110.0]}, index=index)
    volumes = pd.DataFrame({"AAPL": [1000, 2000]}, index=index)
    frame = pd.concat({"Close": closes, "Volume": volumes}, axis=1)
    monkeypatch.setattr(yfinance_quotes, "is_market_open", lambda: False)
    monkeypatch.setattr(yfinance_quotes.yf, "download", lambda *_a, **_k: frame)

    assert yfinance_quotes.fetch_prices_batch(["AAPL"]) == {
        "AAPL": {
            "price": 110.0,
            "previous_close": 100.0,
            "change_percent": 10.0,
            "volume": 2000,
            "quoted_at": "2026-08-04T20:00:00+00:00",
        }
    }


def test_fetch_prices_batch_rejects_quote_older_than_latest_completed_session(monkeypatch):
    index = pd.DatetimeIndex(["2026-08-01", "2026-08-03"])
    closes = pd.DataFrame({"AAPL": [100.0, 110.0]}, index=index)
    frame = pd.concat({"Close": closes}, axis=1)
    monkeypatch.setattr(yfinance_quotes, "is_market_open", lambda: False)
    monkeypatch.setattr(yfinance_quotes.yf, "download", lambda *_a, **_k: frame)

    assert yfinance_quotes.fetch_prices_batch(["AAPL"]) == {}


def test_fetch_prices_batch_rejects_forming_next_session_bar(monkeypatch):
    index = pd.DatetimeIndex(["2026-08-04", "2026-08-05"])
    closes = pd.DataFrame({"AAPL": [100.0, 110.0]}, index=index)
    frame = pd.concat({"Close": closes}, axis=1)
    monkeypatch.setattr(yfinance_quotes, "is_market_open", lambda: False)
    monkeypatch.setattr(yfinance_quotes.yf, "download", lambda *_a, **_k: frame)

    assert yfinance_quotes.fetch_prices_batch(["AAPL"]) == {}


@pytest.mark.parametrize(
    "timestamps",
    [
        ["2026-08-03 14:30+00:00", "2026-08-03 14:31+00:00"],
        ["2026-08-04 19:30+00:00", "2026-08-04 19:31+00:00"],
        ["2026-08-04 20:30", "2026-08-04 20:31"],
        ["2026-08-04 20:32+00:00", "2026-08-04 20:33+00:00"],
    ],
)
def test_fetch_prices_batch_rejects_stale_undated_and_future_intraday_bars(monkeypatch, timestamps):
    closes = pd.DataFrame({"AAPL": [100.0, 110.0]}, index=pd.DatetimeIndex(timestamps))
    frame = pd.concat({"Close": closes}, axis=1)
    monkeypatch.setattr(yfinance_quotes, "is_market_open", lambda: True)
    monkeypatch.setattr(yfinance_quotes.yf, "download", lambda *_a, **_k: frame)

    assert yfinance_quotes.fetch_prices_batch(["AAPL"]) == {}


def test_fetch_prices_batch_returns_empty_without_tickers():
    assert yfinance_quotes.fetch_prices_batch([]) == {}


def test_fetch_prices_batch_degrades_to_empty_on_provider_error(monkeypatch):
    def raising(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(yfinance_quotes, "is_market_open", lambda: False)
    monkeypatch.setattr(yfinance_quotes.yf, "download", raising)

    assert yfinance_quotes.fetch_prices_batch(["AAPL"]) == {}


def test_fetch_current_prices_reads_verified_bars_and_uppercases_ticker(monkeypatch):
    requested = []

    class Ticker:
        def __init__(self, ticker):
            requested.append(ticker)

        def history(self, **kwargs):
            assert kwargs == {"period": "5d", "interval": "1d", "auto_adjust": True}
            return pd.DataFrame(
                {"Close": [120.0, 123.4567], "Volume": [4000, 5000]},
                index=pd.DatetimeIndex(["2026-08-03", "2026-08-04"]),
            )

    monkeypatch.setattr(yfinance_quotes, "is_market_open", lambda: False)
    monkeypatch.setattr(yfinance_quotes.yf, "Ticker", Ticker)
    monkeypatch.setattr(yfinance_quotes.time, "sleep", lambda *_a, **_k: None)

    assert yfinance_quotes.fetch_current_prices(["aapl"]) == {
        "AAPL": {
            "price": 123.4567,
            "previous_close": 120.0,
            "change_percent": 2.8806,
            "volume": 5000,
            "quoted_at": "2026-08-04T20:00:00+00:00",
        }
    }
    assert requested == ["AAPL"]


@pytest.mark.parametrize("stale", [False, True])
def test_fetch_current_prices_never_uses_undated_fast_info_fallback(monkeypatch, stale):
    class Ticker:
        def __init__(self, _ticker):
            self.fast_info = {"last_price": 9.775, "regular_market_previous_close": 9.775}
            self.info = {"regularMarketPrice": 9.775}

        def history(self, **_kwargs):
            return (
                pd.DataFrame({"Close": [9.16, 9.27]}, index=pd.DatetimeIndex(["2026-08-03", "2026-08-04"]))
                if stale
                else pd.DataFrame()
            )

    monkeypatch.setattr(yfinance_quotes, "is_market_open", lambda: True)
    monkeypatch.setattr(yfinance_quotes.yf, "Ticker", Ticker)
    monkeypatch.setattr(yfinance_quotes.time, "sleep", lambda *_a, **_k: None)

    assert yfinance_quotes.fetch_current_prices(["PSKY"]) == {}
