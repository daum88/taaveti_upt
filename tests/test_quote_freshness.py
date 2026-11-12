"""Provider timestamps, rather than request timestamps, determine quote eligibility."""

from datetime import datetime

import pandas as pd
import pytest

from adapters.market_data import yfinance_quotes as quotes


@pytest.mark.parametrize(
    ("now", "quoted_at", "market_open", "expected"),
    [
        ("2026-10-30T15:00:00+00:00", "2026-10-30T14:55:00+00:00", True, True),
        ("2026-10-30T15:00:00+00:00", "2026-10-30T14:54:59+00:00", True, False),
        ("2026-10-30T15:00:00+00:00", "2026-10-30T15:01:01+00:00", True, False),
        ("2026-10-30T15:00:00+00:00", None, True, False),
        ("2026-10-30T15:00:00+00:00", "2026-10-30T15:00:00", True, False),
        ("2026-11-01T12:00:00+00:00", "2026-10-30T20:00:00+00:00", False, True),
        ("2026-11-02T22:00:00+00:00", "2026-11-02T21:00:00+00:00", False, True),
        ("2026-11-02T22:00:00+00:00", "2026-10-30T20:00:00+00:00", False, False),
        ("2026-11-27T19:00:00+00:00", "2026-11-27T18:00:00+00:00", False, True),
        ("2026-11-27T19:00:00+00:00", "2026-11-27T21:00:00+00:00", False, False),
        ("2026-07-03T17:00:00+00:00", "2026-07-02T20:00:00+00:00", False, True),
    ],
)
def test_quote_eligibility_handles_age_holidays_early_closes_and_dst(now, quoted_at, market_open, expected):
    assert quotes.quote_is_current(quoted_at, market_open=market_open, now=datetime.fromisoformat(now)) is expected


def test_stale_symbol_does_not_block_current_symbol_in_same_batch(monkeypatch):
    now = datetime.fromisoformat("2026-10-30T15:00:00+00:00")
    index = pd.DatetimeIndex(
        [
            "2026-10-16T14:58:00+00:00",
            "2026-10-16T14:59:00+00:00",
            "2026-10-30T14:58:00+00:00",
            "2026-10-30T14:59:00+00:00",
        ]
    )
    closes = pd.DataFrame({"PSKY": [9.775, 9.775, None, None], "AAPL": [None, None, 100, 101]}, index=index)

    class Clock(datetime):
        @classmethod
        def now(cls, _):
            return now

    monkeypatch.setattr(quotes, "datetime", Clock)
    monkeypatch.setattr(quotes, "is_market_open", lambda: True)
    monkeypatch.setattr(quotes.yf, "download", lambda *_args, **_kwargs: pd.concat({"Close": closes}, axis=1))

    result = quotes.fetch_prices_batch(["PSKY", "AAPL"])

    assert set(result) == {"AAPL"}
    assert result["AAPL"]["quoted_at"] == "2026-10-30T14:59:00+00:00"
