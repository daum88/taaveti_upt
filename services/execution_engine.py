"""
Execution Engine (Gatekeeper) — validates and executes trades against
the centralized cash pool with ACID guarantees.

Enforces:
- Sufficient cash for BUY
- Sufficient holdings for SELL
- Configured investment guardrails for constrained accounts
- Automatic stop-loss: SELL if position DOWN >8%
- Automatic take-profit: SELL if position UP >15%
"""

import logging
import re
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from functools import wraps

from adapters.sqlite.connection import transaction
from adapters.sqlite.instrument_catalogue import is_simulation_removed, sectors
from db.money import dec, q
from models.account import Account
from models.holding import Holding
from models.transaction import Transaction
from services.execution_market import ExecutionMarket
from services.strategy_policy import StrategyPolicy
from services.trading_freeze import TradingFrozenError, ensure_trading_open
from settings import Settings, load_settings

logger = logging.getLogger(__name__)

_TICKER_PATTERN = re.compile(r"[A-Z][A-Z0-9.-]{0,9}")


def _validated_ticker(ticker: object) -> str:
    if not isinstance(ticker, str):
        raise ExecutionError("Ticker must be a string")
    normalized = ticker.strip().upper()
    if not _TICKER_PATTERN.fullmatch(normalized):
        raise ExecutionError("Invalid ticker symbol")
    return normalized


def _validated_positive_finite(value: object, name: str) -> Decimal:
    try:
        result = dec(value)
    except (InvalidOperation, TypeError, ValueError):
        raise ExecutionError(f"{name} must be a finite positive number") from None
    if not result.is_finite() or result <= 0:
        raise ExecutionError(f"{name} must be a finite positive number")
    return result


def _validated_allocation(value: object) -> Decimal:
    allocation = _validated_positive_finite(value, "Allocation percentage")
    if allocation > 1:
        raise ExecutionError("Allocation percentage must be between 0 and 1")
    return allocation


def _valid_current_price(current_prices: dict[str, float], ticker: str) -> Decimal | None:
    try:
        price = dec(current_prices[ticker])
    except (InvalidOperation, KeyError, TypeError, ValueError):
        return None
    return price if price.is_finite() and price > 0 else None


def auto_enforce_risk_rules(
    user_id: int,
    current_prices: dict[str, float],
    cycle_id: int | None = None,
    *,
    settings: Settings | None = None,
) -> list[Transaction]:
    """
    Automatically enforce risk rules before agent decisions.
    Checks all holdings and force-sells positions that violate:
    - Stop-loss: DOWN >8% → SELL ALL
    - Take-profit: UP >15% → SELL ALL
    Returns list of forced transactions.
    """
    configuration = settings or load_settings()
    forced = []
    holdings = Holding.all_for_user(user_id)
    account = Account.get_by_user_id(user_id)
    if not account:
        return forced

    priced_holdings = [(holding, _valid_current_price(current_prices, holding.ticker)) for holding in holdings]
    missing_quotes = [holding.ticker for holding, price in priced_holdings if price is None]
    if missing_quotes:
        logger.warning(
            "Skipping risk enforcement for unpriced holdings of user %s: unavailable or invalid quotes for %s",
            user_id,
            ", ".join(sorted(missing_quotes)),
        )

    for h, price in priced_holdings:
        if price is None:
            continue
        position_value = q(h.quantity * price)
        if position_value <= configuration.transaction_fee:
            logger.info("Skipping automatic exit for %s: proceeds do not exceed the transaction fee", h.ticker)
            continue
        pnl_pct = ((price / h.average_cost_per_share) - 1) * 100

        if pnl_pct < configuration.stop_loss_percent:
            # Stop-loss triggered
            try:
                txn = execute_sell(
                    user_id=user_id,
                    ticker=h.ticker,
                    price_per_share=price,
                    allocation_percentage=1.0,
                    current_prices=current_prices,
                    reasoning=f"AUTO STOP-LOSS: Position down {pnl_pct:.1f}% (cost ${h.average_cost_per_share:.2f}, now ${price:.2f}). Forced sell to protect capital.",
                    cycle_id=cycle_id,
                    settings=configuration,
                )
                forced.append(txn)
                logger.info(f"AUTO STOP-LOSS: {h.ticker} sold at {pnl_pct:.1f}% loss for user {user_id}")
            except ExecutionError as e:
                logger.warning(f"Auto stop-loss failed for {h.ticker}: {e}")

        elif pnl_pct > configuration.take_profit_percent:
            gross_profit = q(h.quantity * (price - h.average_cost_per_share))
            if gross_profit <= configuration.transaction_fee:
                logger.info("Skipping automatic take-profit for %s: gain does not cover the selling fee", h.ticker)
                continue
            # Take-profit triggered
            try:
                txn = execute_sell(
                    user_id=user_id,
                    ticker=h.ticker,
                    price_per_share=price,
                    allocation_percentage=1.0,
                    current_prices=current_prices,
                    reasoning=f"AUTO TAKE-PROFIT: Position up {pnl_pct:.1f}% (cost ${h.average_cost_per_share:.2f}, now ${price:.2f}). Forced sell to lock in gains.",
                    cycle_id=cycle_id,
                    automated=True,
                    settings=configuration,
                )
                forced.append(txn)
                logger.info(f"AUTO TAKE-PROFIT: {h.ticker} sold at {pnl_pct:.1f}% gain for user {user_id}")
            except ExecutionError as e:
                logger.warning(f"Auto take-profit failed for {h.ticker}: {e}")

    return forced


class ExecutionError(Exception):
    """Raised when a trade cannot be executed due to an enforceable guardrail."""

    def __init__(self, message: str, code: str = "execution_rejected"):
        super().__init__(message)
        self.code = code


def _minimum_automated_trade_value(settings: Settings) -> Decimal:
    """Keep the fee at or below 1% of an ordinary automated trade's notional."""
    transaction_fee: Decimal = settings.transaction_fee
    return max(Decimal(str(settings.min_trade_value)), transaction_fee * 100)


def _validate_automated_trade_value(value: Decimal, settings: Settings) -> None:
    minimum = _minimum_automated_trade_value(settings)
    if value < minimum:
        raise ExecutionError(
            f"Automated trade ${value:.2f} is below the ${minimum:.2f} fee-aware minimum "
            f"(transaction fee ${settings.transaction_fee:.2f}; maximum fee ratio 1%)",
            code="trade_below_fee_minimum",
        )


def atomic_trade(function):
    """Keep every model operation performed by a trade in one transaction."""

    @wraps(function)
    def execute(*args, **kwargs):
        configuration = kwargs.get("settings") or load_settings()
        kwargs["settings"] = configuration
        try:
            with transaction():
                ensure_trading_open(configuration)
                return function(*args, **kwargs)
        except TradingFrozenError as error:
            raise ExecutionError(str(error), error.code) from error

    return execute


def _charge_transaction_fee(
    account: Account,
    user_id: int,
    ticker: str,
    cycle_id: int | None,
    market_closed: bool,
    transaction_fee: Decimal,
) -> Transaction:
    cash_before = account.cash_balance
    if cash_before < transaction_fee or not account.deduct(transaction_fee):
        raise ExecutionError(f"Insufficient cash to pay ${transaction_fee:.2f} transaction fee")
    return Transaction.create(
        user_id=user_id,
        ticker=ticker,
        transaction_type="FEE",
        quantity=Decimal(0),
        price_per_share=Decimal(0),
        total_value=transaction_fee,
        cash_balance_before=cash_before,
        cash_balance_after=account.cash_balance,
        funnel_cycle_id=cycle_id,
        market_closed=int(market_closed),
    )


def _validate_buy_policy(
    user_id: int,
    ticker: str,
    existing_holding: Holding | None,
    current_prices: dict[str, float],
    policy: StrategyPolicy,
    proposed_trade_value: Decimal,
) -> None:
    if policy.eligible_instruments is not None and ticker not in policy.eligible_instruments:
        raise ExecutionError(f"Instrument {ticker} is not eligible for this strategy")
    holdings = Holding.all_for_user(user_id)
    if existing_holding is None and len(holdings) >= policy.max_positions:
        raise ExecutionError(f"Maximum open positions ({policy.max_positions}) reached", code="max_positions_reached")
    sectors_by_ticker = sectors([ticker, *(holding.ticker for holding in holdings)])
    sector = sectors_by_ticker.get(ticker)
    if not _is_classified_sector(sector):
        return
    sector_value = Decimal(0)
    for holding in holdings:
        if sectors_by_ticker.get(holding.ticker) == sector:
            price = _valid_current_price(current_prices, holding.ticker)
            if price is None:
                raise ExecutionError(f"Current quote unavailable for sector exposure holding {holding.ticker}")
            sector_value += holding.quantity * price
    total = get_total_portfolio_value(user_id, current_prices)
    if total > 0 and (sector_value + proposed_trade_value) / total > policy.max_sector_allocation:
        raise ExecutionError(f"Sector allocation cap ({policy.max_sector_allocation * 100:.0f}%) exceeded for {sector}")


def _is_classified_sector(sector: str | None) -> bool:
    return bool(sector and sector.strip() and sector.casefold() != "unknown")


def get_total_portfolio_value(user_id: int, current_prices: dict[str, float]) -> Decimal:
    """Calculate total portfolio value (cash + holdings at current market price)."""
    account = Account.get_by_user_id(user_id)
    if not account:
        return Decimal(0)

    holdings_value = Decimal(0)
    holdings = Holding.all_for_user(user_id)
    for h in holdings:
        price = _valid_current_price(current_prices, h.ticker)
        if price is None:
            raise ExecutionError(f"Current quote unavailable for portfolio holding {h.ticker}")
        holdings_value += h.quantity * price

    return q(account.cash_balance + holdings_value)


@atomic_trade
def execute_buy(
    user_id: int,
    ticker: str,
    price_per_share: float,
    allocation_percentage: float,
    current_prices: dict[str, float],
    reasoning: str | None = None,
    cycle_id: int | None = None,
    market_closed: bool = False,
    policy: StrategyPolicy | None = None,
    *,
    enforce_investment_guardrails: bool = True,
    automated: bool = False,
    settings: Settings | None = None,
) -> Transaction:
    """
    Execute a BUY order for a user.

    Args:
        user_id: The user placing the order
        ticker: Stock ticker symbol
        price_per_share: Current market price per share
        allocation_percentage: Fraction of total portfolio to allocate (0.0 - 1.0)
        current_prices: Dict of all current prices for portfolio valuation
        reasoning: LLM reasoning string (for audit)
        cycle_id: Funnel cycle ID
        market_closed: Whether market is closed (uses last_done_price)

    Returns:
        The recorded Transaction

    Raises:
        ExecutionError: If any guardrail is violated
    """
    configuration = settings or load_settings()
    ticker = _validated_ticker(ticker)
    price_per_share = _validated_positive_finite(price_per_share, "Price per share")
    allocation_percentage = _validated_allocation(allocation_percentage)
    account = Account.get_by_user_id(user_id)
    if not account:
        raise ExecutionError(f"No account found for user_id={user_id}")

    if is_simulation_removed(ticker):
        raise ExecutionError(f"{ticker} was removed from the simulation and cannot be purchased")

    # ── Guardrail: strategy-specific single-position cap ──
    total_portfolio = get_total_portfolio_value(user_id, current_prices)
    existing_holding = Holding.get_by_user_and_ticker(user_id, ticker)
    if enforce_investment_guardrails and policy is not None:
        _validate_buy_policy(
            user_id,
            ticker,
            existing_holding,
            current_prices,
            policy,
            total_portfolio * allocation_percentage,
        )
    existing_value = Decimal(0)
    if existing_holding:
        existing_value = existing_holding.quantity * price_per_share

    # Calculate the trade amount
    trade_amount = total_portfolio * allocation_percentage

    if enforce_investment_guardrails:
        position_cap = policy.max_allocation if policy is not None else dec(configuration.max_position_ratio)
        post_trade_value = existing_value + trade_amount
        post_trade_ratio = post_trade_value / total_portfolio if total_portfolio > 0 else Decimal(0)
        if post_trade_ratio > position_cap:
            max_allowed_value = (position_cap * total_portfolio) - existing_value
            if max_allowed_value <= 0:
                raise ExecutionError(
                    f"Position cap: {ticker} already at {existing_value / total_portfolio * 100:.1f}% (max {position_cap * 100:.0f}%). Cannot buy more."
                )
            trade_amount = max_allowed_value
            logger.info(f"Position cap applied: {ticker} trade adjusted to ${trade_amount:.2f}")

    # ── Guardrail: sufficient cash and policy reserve ──
    transaction_fee = configuration.transaction_fee
    available_for_trade = account.cash_balance - transaction_fee
    if enforce_investment_guardrails and policy is not None:
        available_for_trade = min(
            available_for_trade, account.cash_balance - (total_portfolio * policy.cash_reserve) - transaction_fee
        )
    if trade_amount > available_for_trade:
        if available_for_trade <= 0:
            raise ExecutionError(
                f"Insufficient cash: need funds plus ${transaction_fee:.2f} transaction fee, have ${account.cash_balance:.2f}"
            )
        trade_amount = available_for_trade
        logger.info(f"Cash constraint: {ticker} trade downsized to ${trade_amount:.2f} after reserving transaction fee")

    if trade_amount <= 0:
        raise ExecutionError(f"Trade amount too small: ${trade_amount:.4f}")
    if automated:
        _validate_automated_trade_value(trade_amount, configuration)

    # ── Execute ──
    shares = trade_amount / price_per_share
    cash_before = account.cash_balance

    account.deduct(trade_amount)
    Holding.add_shares(user_id, ticker, shares, price_per_share)

    txn = Transaction.create(
        user_id=user_id,
        ticker=ticker,
        transaction_type="BUY",
        quantity=q(shares),
        price_per_share=price_per_share,
        total_value=trade_amount,
        cash_balance_before=cash_before,
        cash_balance_after=account.cash_balance,
        llm_reasoning=reasoning,
        funnel_cycle_id=cycle_id,
        market_closed=int(market_closed),
    )
    _charge_transaction_fee(account, user_id, ticker, cycle_id, market_closed, transaction_fee)

    logger.info(
        f"BUY executed: user={user_id} ticker={ticker} shares={shares:.6f} @ ${price_per_share:.2f} = ${trade_amount:.2f}, fee=${transaction_fee:.2f}"
    )
    return txn


@atomic_trade
def execute_sell(
    user_id: int,
    ticker: str,
    price_per_share: float,
    allocation_percentage: float,
    current_prices: dict[str, float],
    reasoning: str | None = None,
    cycle_id: int | None = None,
    market_closed: bool = False,
    *,
    automated: bool = False,
    settings: Settings | None = None,
) -> Transaction:
    """
    Execute a SELL order for a user.
    allocation_percentage is fraction of total portfolio to sell; 1.0 exits
    the entire position without requiring prices for unrelated holdings.
    Partial sells allowed — if holdings insufficient, sell all available.
    Ordinary automated trades enforce the fee minimum and complete near-full
    exits with uneconomic remainders; manual requests keep their requested size.
    """
    configuration = settings or load_settings()
    ticker = _validated_ticker(ticker)
    price_per_share = _validated_positive_finite(price_per_share, "Price per share")
    allocation_percentage = _validated_allocation(allocation_percentage)
    account = Account.get_by_user_id(user_id)
    if not account:
        raise ExecutionError(f"No account found for user_id={user_id}")

    holding = Holding.get_by_user_and_ticker(user_id, ticker)
    if not holding or holding.quantity <= 0:
        raise ExecutionError(f"No holdings of {ticker} to sell")

    if allocation_percentage == 1:
        target_shares = holding.quantity
    else:
        total_portfolio = get_total_portfolio_value(user_id, current_prices)
        target_sell_value = total_portfolio * allocation_percentage
        target_shares = target_sell_value / price_per_share

    # ── Cap to available shares ──
    actual_shares = min(q(target_shares), holding.quantity)
    if automated:
        remaining_shares = holding.quantity - actual_shares
        if remaining_shares <= holding.quantity * Decimal("0.01") and q(
            remaining_shares * price_per_share
        ) < _minimum_automated_trade_value(configuration):
            actual_shares = holding.quantity

    if actual_shares <= 0:
        raise ExecutionError(f"Sell amount too small: {target_shares:.8f} shares")

    # ── Execute ──
    actual_value = q(actual_shares * price_per_share)
    if automated:
        _validate_automated_trade_value(actual_value, configuration)
    cash_before = account.cash_balance

    # Calculate realized P&L: (sell_price - avg_cost) × quantity
    realized_pnl_on_sell = actual_shares * (price_per_share - holding.average_cost_per_share)

    account.credit(actual_value)
    Holding.remove_shares(user_id, ticker, actual_shares)

    txn = Transaction.create(
        user_id=user_id,
        ticker=ticker,
        transaction_type="SELL",
        quantity=q(actual_shares),
        price_per_share=price_per_share,
        total_value=actual_value,
        cash_balance_before=cash_before,
        cash_balance_after=account.cash_balance,
        llm_reasoning=reasoning,
        funnel_cycle_id=cycle_id,
        market_closed=int(market_closed),
        realized_pnl=realized_pnl_on_sell,
    )
    _charge_transaction_fee(account, user_id, ticker, cycle_id, market_closed, configuration.transaction_fee)

    logger.info(
        f"SELL executed: user={user_id} ticker={ticker} shares={actual_shares:.6f} @ ${price_per_share:.2f} = ${actual_value:.2f}, fee=${configuration.transaction_fee:.2f}"
    )
    return txn


def process_agent_decision(
    user_id: int,
    decision: dict,
    execution_market: ExecutionMarket,
    cycle_id: int | None = None,
    market_closed: bool = False,
    policy: StrategyPolicy | None = None,
    on_rejected: Callable[[dict[str, str]], None] | None = None,
    *,
    settings: Settings | None = None,
) -> Transaction | None:
    """
    Process a single agent decision dict (from LLM JSON output).

    decision format:
    {
        "ticker": "AAPL",
        "decision": "BUY" | "SELL" | "HOLD",
        "allocation_percentage": 0.0 - 1.0,
        "reasoning": "..."
    }
    """
    configuration = settings or load_settings()
    if not isinstance(decision, dict):
        logger.warning("Malformed agent decision — treating as HOLD")
        return None

    action = decision.get("decision", "HOLD")
    if not isinstance(action, str):
        logger.warning("Malformed agent decision action — treating as HOLD")
        return None
    action = action.upper().strip()
    if action == "HOLD":
        return None
    if action not in {"BUY", "SELL"}:
        logger.warning("Unknown agent decision: %s", action)
        return None

    try:
        ticker = _validated_ticker(decision.get("ticker", ""))
        allocation = _validated_allocation(decision.get("allocation_percentage", 0))
        price = execution_market.prices.get(ticker) if isinstance(execution_market, ExecutionMarket) else None
        price = _validated_positive_finite(price, "Fresh execution market price")
    except ExecutionError as error:
        logger.info("Agent trade rejected: %s", error)
        return None

    reasoning = decision.get("reasoning", "")
    try:
        arguments = {
            "user_id": user_id,
            "ticker": ticker,
            "price_per_share": price,
            "allocation_percentage": allocation,
            "current_prices": execution_market.prices,
            "reasoning": reasoning if isinstance(reasoning, str) else None,
            "cycle_id": cycle_id,
            "market_closed": market_closed,
            "automated": True,
        }
        if action == "BUY":
            return execute_buy(**arguments, policy=policy, settings=configuration)
        return execute_sell(**arguments, settings=configuration)
    except ExecutionError as error:
        logger.info("Agent trade rejected: %s", error)
        if on_rejected:
            on_rejected({"code": error.code, "message": str(error)})
        return None
