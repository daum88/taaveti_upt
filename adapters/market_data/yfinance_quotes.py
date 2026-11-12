"""Timestamp-validated market quotes for display, research, and execution."""

import logging
import time
from datetime import UTC, datetime, timedelta
from math import isfinite

import pandas as pd
import yfinance as yf

from adapters.market_data.market_calendar import NEW_YORK, NYSE_CALENDAR, is_market_open, latest_completed_session
from settings import Settings, load_settings

logger = logging.getLogger(__name__)

_MAX_INTRADAY_AGE = timedelta(minutes=5)
_MAX_CLOCK_SKEW = timedelta(minutes=1)


def quote_is_current(quoted_at: object, *, market_open: bool, now: datetime | None = None) -> bool:
    """Validate the provider's price time, never the time a request was made."""
    if not isinstance(quoted_at, str):
        return False
    try:
        timestamp = datetime.fromisoformat(quoted_at)
    except ValueError:
        return False
    if timestamp.tzinfo is None:
        return False
    current = now or datetime.now(UTC)
    timestamp = timestamp.astimezone(UTC)
    if timestamp > current + _MAX_CLOCK_SKEW:
        return False
    if market_open:
        return (
            timestamp.astimezone(NEW_YORK).date() == current.astimezone(NEW_YORK).date()
            and current - timestamp <= _MAX_INTRADAY_AGE
        )
    session = latest_completed_session(current)
    if session is None:
        return False
    try:
        return timestamp == NYSE_CALENDAR.session_close(session.isoformat()).to_pydatetime()
    except Exception:
        return False


def _download_args(market_open: bool) -> dict:
    return {"period": "2d", "interval": "1m"} if market_open else {"period": "5d", "interval": "1d"}


def _quote(closes: pd.Series, volumes: pd.Series | None, *, market_open: bool, now: datetime) -> dict | None:
    closes = closes.dropna()
    if len(closes) < 2:
        return None
    last = closes.index[-1]
    if market_open:
        if last.tzinfo is None:
            return None
        quoted_at = last.tz_convert(UTC).to_pydatetime().isoformat()
        session_dates = closes.index.tz_convert(NEW_YORK).date
        previous = closes[session_dates < session_dates[-1]]
    else:
        session = latest_completed_session(now)
        if session is None or last.date() != session:
            return None
        quoted_at = NYSE_CALENDAR.session_close(session.isoformat()).to_pydatetime().isoformat()
        previous = closes.iloc[:-1]
    if not quote_is_current(quoted_at, market_open=market_open, now=now):
        return None
    price = float(closes.iloc[-1])
    prev = float(previous.iloc[-1]) if not previous.empty else price
    if not isfinite(price) or price <= 0 or not isfinite(prev) or prev <= 0:
        return None
    volume = volumes.get(last) if volumes is not None else None
    return {
        "price": round(price, 4),
        "previous_close": round(prev, 4),
        "change_percent": round((price - prev) / prev * 100, 4),
        "volume": int(volume) if volume is not None and pd.notna(volume) and isfinite(volume) else None,
        "quoted_at": quoted_at,
    }


# ── Price Fetching ───────────────────────────────────────


def fetch_prices_batch(tickers: list[str]) -> dict[str, dict]:
    """Fetch current timestamped bars in one request; omit stale or invalid symbols."""
    tickers = list(dict.fromkeys(ticker.strip().upper() for ticker in tickers if ticker.strip()))
    if not tickers:
        return {}
    results = {}
    try:
        now = datetime.now(UTC)
        market_open = is_market_open()
        frame = yf.download(" ".join(tickers), progress=False, auto_adjust=True, **_download_args(market_open))
        if frame is None or frame.empty:
            return {}
        closes = frame.get("Close", frame)
        volumes = frame.get("Volume")
        for ticker in tickers:
            if isinstance(closes, pd.DataFrame):
                if ticker not in closes.columns:
                    continue
                prices = closes[ticker]
                volume = volumes[ticker] if isinstance(volumes, pd.DataFrame) and ticker in volumes.columns else None
            elif len(tickers) == 1:
                prices = closes
                volume = volumes
            else:
                continue
            quote = _quote(prices, volume, market_open=market_open, now=now)
            if quote is not None:
                results[ticker] = quote
            else:
                logger.info("Skipping %s: no current timestamp-verified quote", ticker)
    except Exception:
        logger.warning("Batch price fetch failed", exc_info=True)
    logger.info("Batch-fetched prices for %s/%s tickers in one call", len(results), len(tickers))
    return results


def fetch_current_prices(tickers: list[str], *, settings: Settings | None = None) -> dict[str, dict]:
    """Fetch individual timestamped bars; never substitute undated fast_info fields."""
    configuration = settings or load_settings()
    results = {}
    for ticker in dict.fromkeys(ticker.strip().upper() for ticker in tickers if ticker.strip()):
        for attempt in range(configuration.yfinance_retry_count):
            try:
                now = datetime.now(UTC)
                market_open = is_market_open()
                frame = yf.Ticker(ticker).history(auto_adjust=True, **_download_args(market_open))
                if frame is not None and not frame.empty and "Close" in frame:
                    quote = _quote(frame["Close"], frame.get("Volume"), market_open=market_open, now=now)
                    if quote is not None:
                        results[ticker] = quote
                break
            except Exception:
                if attempt < configuration.yfinance_retry_count - 1:
                    time.sleep(configuration.yfinance_rate_limit_delay * (2**attempt))
                else:
                    logger.warning("Individual price fetch failed for %s", ticker, exc_info=True)
        time.sleep(configuration.yfinance_rate_limit_delay)
    return results
