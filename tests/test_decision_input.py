"""Decision-batch market input behaviour."""

from datetime import UTC, datetime

import pytest

from services.decision_input import capture_decision_input


def _funnel_result():
    return {
        "cycle_id": 7,
        "market_open": True,
        "stocks": [
            {
                "ticker": "aapl",
                "company_name": "Apple",
                "price": 200,
                "previous_close": 198,
                "change_percent": 1.01,
                "volume": 10,
                "news_headlines": ["Apple news"],
            }
        ],
    }


def test_capture_decision_input_normalizes_and_hashes_one_shared_snapshot():
    calls = []

    def fetch_quotes(tickers):
        calls.append(tickers)
        return {"SPY": {"price": 600, "previous_close": 598, "change_percent": 0.33, "volume": 20}}

    snapshot = capture_decision_input(
        _funnel_result(), quote_fetcher=fetch_quotes, captured_at=datetime(2026, 7, 31, 12, tzinfo=UTC)
    )

    assert calls == [["SPY"]]
    assert snapshot.funnel_cycle_id == 7
    assert snapshot.captured_at == "2026-07-31T12:00:00+00:00"
    assert snapshot.funnel_stocks[0]["ticker"] == "AAPL"
    assert snapshot.prices == {
        "AAPL": {"price": 200.0, "previous_close": 198, "change_percent": 1.01, "volume": 10},
        "SPY": {"price": 600.0, "previous_close": 598, "change_percent": 0.33, "volume": 20},
    }
    assert snapshot.news == {"AAPL": ("Apple news",)}
    assert snapshot.context() == {
        "captured_at": "2026-07-31T12:00:00+00:00",
        "funnel_cycle_id": 7,
        "funnel_stocks": [
            {
                "ticker": "AAPL",
                "company_name": "Apple",
                "price": 200.0,
                "previous_close": 198,
                "change_percent": 1.01,
                "volume": 10,
                "news_headlines": ["Apple news"],
            }
        ],
        "market_open": False,
        "news": {"AAPL": ["Apple news"]},
        "prices": {
            "AAPL": {"price": 200.0, "previous_close": 198, "change_percent": 1.01, "volume": 10},
            "SPY": {"price": 600.0, "previous_close": 598, "change_percent": 0.33, "volume": 20},
        },
        "spy_quote": {"price": 600.0, "previous_close": 598, "change_percent": 0.33, "volume": 20},
    }
    assert len(snapshot.content_hash) == 64


def test_capture_decision_input_persists_point_in_time_features_when_supplied():
    snapshot = capture_decision_input(
        _funnel_result(),
        quote_fetcher=lambda _: {},
        captured_at=datetime(2026, 7, 31, 12, tzinfo=UTC),
        feature_builder=lambda _, __: {"AAPL": {"return_1m": 0.1}},
    )

    assert snapshot.features == {"AAPL": {"return_1m": 0.1}}
    assert snapshot.context()["features"] == {"AAPL": {"return_1m": 0.1}}


def test_capture_decision_input_rejects_invalid_shared_market_data():
    result = _funnel_result()
    result["stocks"][0]["price"] = 0

    with pytest.raises(ValueError, match="valid price"):
        capture_decision_input(result, quote_fetcher=lambda _: {})


def test_capture_decision_input_keeps_an_unavailable_spy_explicit():
    snapshot = capture_decision_input(_funnel_result(), quote_fetcher=lambda _: {"SPY": {"price": 0}})

    assert snapshot.spy_quote is None
    assert "SPY" not in snapshot.prices


def test_capture_decision_input_rejects_non_finite_quotes_and_duplicate_tickers():
    result = _funnel_result()
    result["stocks"][0]["price"] = float("nan")

    with pytest.raises(ValueError, match="valid price"):
        capture_decision_input(result, quote_fetcher=lambda _: {})

    result = _funnel_result()
    result["stocks"].append({**result["stocks"][0], "ticker": "AAPL"})

    with pytest.raises(ValueError, match="unique funnel tickers"):
        capture_decision_input(result, quote_fetcher=lambda _: {})


def test_decision_input_is_immutable_and_context_isolated():
    snapshot = capture_decision_input(_funnel_result(), quote_fetcher=lambda _: {"SPY": {"price": 600}})

    with pytest.raises(TypeError):
        snapshot.prices["AAPL"]["price"] = 1

    context = snapshot.context()
    context["prices"]["AAPL"]["price"] = 1

    assert snapshot.prices["AAPL"]["price"] == 200.0


def test_capture_decision_input_requires_an_aware_capture_time():
    with pytest.raises(ValueError, match="timezone-aware"):
        capture_decision_input(_funnel_result(), quote_fetcher=lambda _: {}, captured_at=datetime(2026, 7, 31, 12))


@pytest.mark.parametrize(
    ("captured_at", "historical_open", "expected_open"),
    [
        ("2026-11-09T14:29:00+00:00", True, False),
        ("2026-11-09T14:44:00+00:00", False, True),
        ("2026-11-09T21:05:00+00:00", True, False),
        ("2026-11-27T18:05:00+00:00", True, False),
        ("2026-07-03T17:00:00+00:00", True, False),
    ],
)
def test_capture_uses_calendar_at_capture_not_cached_funnel_status(captured_at, historical_open, expected_open):
    result = _funnel_result()
    result["market_open"] = historical_open

    snapshot = capture_decision_input(
        result, quote_fetcher=lambda _: {}, captured_at=datetime.fromisoformat(captured_at)
    )

    assert snapshot.market_open is expected_open
    assert snapshot.context()["market_open"] is expected_open
    assert result["market_open"] is historical_open
    assert snapshot.funnel_cycle_id == result["cycle_id"]
    assert snapshot.prices["AAPL"]["price"] == result["stocks"][0]["price"]


def test_capture_does_not_require_a_historical_funnel_market_status():
    result = _funnel_result()
    del result["market_open"]

    snapshot = capture_decision_input(
        result, quote_fetcher=lambda _: {}, captured_at=datetime(2026, 11, 9, 14, 44, tzinfo=UTC)
    )

    assert snapshot.market_open is True
