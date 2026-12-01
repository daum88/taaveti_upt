"""Compute portfolio values, P&L, and leaderboard rankings."""

import logging
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from adapters.market_data.display_quotes import fetch_display_prices_batch
from adapters.market_data.yfinance_quotes import fetch_prices_batch
from adapters.sqlite.leaderboard import LeaderboardSnapshot, LeaderboardStore
from db.money import dec, from_e8, q
from services.investment_committee import COMMITTEE_ACCOUNT_LABEL
from services.trading_freeze import freeze_boundary, is_trading_frozen
from settings import Settings, load_settings

logger = logging.getLogger(__name__)

_store = LeaderboardStore()


def _is_valid_price(value: object) -> bool:
    if isinstance(value, bool):
        return False
    try:
        price = dec(value)
    except (InvalidOperation, TypeError, ValueError):
        return False
    return price.is_finite() and price > 0


def _current_prices_for_held_tickers(
    current_prices: dict[str, float] | None,
    *,
    quote_fetcher=None,
) -> dict[str, float]:
    tickers = _store.held_tickers()
    if current_prices is None:
        fetched = (quote_fetcher or fetch_prices_batch)(tickers) if tickers else {}
        current_prices = {ticker: data.get("price") for ticker, data in fetched.items()}

    return current_prices


def compute_portfolio_snapshot(
    user_id: int,
    current_prices: dict[str, float] | None = None,
    *,
    settings: Settings | None = None,
) -> dict:
    """Calculate the current portfolio state for one user, including realized P&L."""
    configuration = settings or load_settings()
    portfolio = _store.portfolio(user_id)
    if portfolio is None:
        return {}

    cash = (
        from_e8(portfolio.cash_balance_e8)
        if portfolio.cash_balance_e8 is not None
        else dec(configuration.starting_balance)
    )
    frozen = is_trading_frozen(configuration)
    if current_prices is None and portfolio.holdings and not frozen:
        fetched = fetch_display_prices_batch([holding.ticker for holding in portfolio.holdings])
        current_prices = {ticker: data["price"] for ticker, data in fetched.items()}
    elif current_prices is None:
        current_prices = {}

    valuation_warnings = list(portfolio.valuation_warnings)
    holdings_detail = []
    holdings_value = Decimal()
    fallback_tickers = [
        holding.ticker for holding in portfolio.holdings if not _is_valid_price(current_prices.get(holding.ticker))
    ]
    fallback_prices = (
        _store.latest_prices(fallback_tickers, before=freeze_boundary(configuration).isoformat())
        if frozen
        else _store.latest_prices(fallback_tickers)
    )
    for holding in portfolio.holdings:
        quantity = from_e8(holding.quantity_e8)
        average_cost = from_e8(holding.average_cost_per_share_e8)
        supplied_price = current_prices.get(holding.ticker)
        if _is_valid_price(supplied_price):
            current_price = dec(supplied_price)
        else:
            current_price = fallback_prices.get(holding.ticker, average_cost)
            if frozen and holding.ticker in fallback_prices:
                valuation_warnings.append(f"{holding.ticker}: displayed value uses the last archived quote.")
            else:
                valuation_warnings.append(
                    f"{holding.ticker}: current quote unavailable; displayed value uses an unverified fallback."
                )
        position_value = quantity * current_price
        cost_basis = quantity * average_cost
        pnl = position_value - cost_basis
        pnl_pct = pnl / cost_basis * 100 if cost_basis > 0 else Decimal()
        holdings_value += position_value
        holdings_detail.append(
            {
                "ticker": holding.ticker,
                "opened_at": holding.opened_at,
                "quantity": q(quantity),
                "average_cost": q(average_cost),
                "current_price": q(current_price),
                "market_value": q(position_value),
                "pnl": q(pnl),
                "pnl_percent": round(float(pnl_pct), 2),
            }
        )

    total_value = cash + holdings_value
    pnl_total = total_value - dec(configuration.starting_balance)
    pnl_percent = (
        float(pnl_total / dec(configuration.starting_balance) * 100) if configuration.starting_balance > 0 else 0.0
    )
    return {
        "user_id": portfolio.user_id,
        "username": portfolio.username,
        "display_name": COMMITTEE_ACCOUNT_LABEL
        if portfolio.decision_architecture == "multi_model"
        else portfolio.username,
        "user_type": portfolio.user_type,
        "decision_architecture": portfolio.decision_architecture,
        "cash_balance": q(cash),
        "holdings_value": q(holdings_value),
        "total_value": q(total_value),
        "pnl_total": q(pnl_total),
        "pnl_percent": round(pnl_percent, 2),
        "realized_pnl": q(portfolio.realized_pnl),
        "holdings": holdings_detail,
        "holdings_count": len(holdings_detail),
        "valuation_warnings": valuation_warnings,
    }


def get_leaderboard(
    current_prices: dict[str, float] | None = None,
    *,
    settings: Settings | None = None,
) -> list[dict]:
    """Compute and rank all users without persisting history."""
    configuration = settings or load_settings()
    if current_prices is None and is_trading_frozen(configuration):
        current_prices = {}
    else:
        current_prices = _current_prices_for_held_tickers(
            current_prices,
            quote_fetcher=fetch_display_prices_batch,
        )
    rankings = [
        snapshot
        for user_id in _store.user_ids()
        if (snapshot := compute_portfolio_snapshot(user_id, current_prices, settings=configuration))
    ]
    rankings.sort(key=lambda ranking: ranking["total_value"], reverse=True)
    for rank, ranking in enumerate(rankings, start=1):
        ranking["rank"] = rank
    return rankings


def _snapshot_writes(rankings: list[dict]) -> list[LeaderboardSnapshot]:
    return [
        LeaderboardSnapshot(
            user_id=ranking["user_id"],
            total_value=ranking["total_value"],
            cash_balance=ranking["cash_balance"],
            holdings_value=ranking["holdings_value"],
            pnl_total=ranking["pnl_total"],
            pnl_percent=ranking["pnl_percent"],
        )
        for ranking in rankings
    ]


def _complete_rankings(rankings: list[dict], current_prices: dict[str, float]) -> list[dict]:
    complete = []
    for ranking in rankings:
        missing = {
            holding["ticker"]
            for holding in ranking["holdings"]
            if not _is_valid_price(current_prices.get(holding["ticker"]))
        }
        if missing:
            logger.warning(
                "Skipped leaderboard snapshot for %s because quotes are unavailable or invalid for: %s",
                ranking["username"],
                ", ".join(sorted(missing)),
            )
        else:
            complete.append(ranking)
    return complete


def persist_leaderboard_snapshots(
    current_prices: dict[str, float] | None = None,
    *,
    settings: Settings | None = None,
) -> list[dict]:
    """Retain each completely quoted portfolio without blocking other users."""
    configuration = settings or load_settings()
    if is_trading_frozen(configuration):
        return get_leaderboard(current_prices, settings=configuration)
    current_prices = _current_prices_for_held_tickers(current_prices)
    rankings = get_leaderboard(current_prices, settings=configuration)
    snapshot_at = datetime.now(UTC)
    if not is_trading_frozen(configuration, snapshot_at):
        _store.retain(
            _snapshot_writes(_complete_rankings(rankings, current_prices)),
            snapshot_at,
            configuration.leaderboard_snapshot_retention_per_user,
        )
    return rankings


def persist_daily_leaderboard_snapshot(
    now: datetime | None = None,
    *,
    settings: Settings | None = None,
) -> bool:
    """Persist each user's first complete valuation per UTC day; retry only missing users."""
    configuration = settings or load_settings()
    snapshot_at = (now or datetime.now(UTC)).astimezone(UTC)
    if is_trading_frozen(configuration, snapshot_at):
        return False
    saved_users = _store.snapshot_user_ids_on(snapshot_at.date().isoformat())
    if set(_store.user_ids()).issubset(saved_users):
        return False

    current_prices = _current_prices_for_held_tickers(None)
    rankings = [
        ranking
        for ranking in get_leaderboard(current_prices, settings=configuration)
        if ranking["user_id"] not in saved_users
    ]
    inserted = _store.retain(
        _snapshot_writes(_complete_rankings(rankings, current_prices)),
        snapshot_at,
        configuration.leaderboard_snapshot_retention_per_user,
        once_per_day=True,
    )
    return inserted > 0


def get_leaderboard_snapshot_history(user_id: int | None = None, limit: int = 50) -> list[dict]:
    """Get historical leaderboard snapshots for charting."""
    return [
        {
            "user_id": snapshot.user_id,
            "total_portfolio_value": snapshot.total_value,
            "cash_balance": snapshot.cash_balance,
            "holdings_value": snapshot.holdings_value,
            "pnl_total": snapshot.pnl_total,
            "pnl_percent": snapshot.pnl_percent,
            "snapshot_at": snapshot.snapshot_at,
        }
        for snapshot in _store.history(user_id, limit)
    ]
