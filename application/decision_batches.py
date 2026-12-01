"""Decision execution for one AI account in an immutable decision batch."""

import json
import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from types import MappingProxyType
from typing import Any, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import exchange_calendars as xcals

from adapters.market_data.market_calendar import is_market_open
from adapters.sqlite.decision_audits import (
    DecisionAuditRecorder,
    record_execution_quotes,
    record_forced_sell_audit,
)
from adapters.sqlite.decision_audits import recent_rejections as load_recent_rejections
from adapters.sqlite.decision_batches import BatchRecord, DecisionBatchStore
from application.trading import Trading, TradingError
from db.money import dec
from domain.trading import DecisionOrder, OrderAction
from models.account import Account
from models.holding import Holding
from models.transaction import Transaction
from models.user import User
from services.corporate_actions import scan_all_corporate_actions
from services.decision_input import DecisionInput, capture_decision_input
from services.execution_engine import auto_enforce_risk_rules
from services.execution_market import ExecutionMarket, refresh_execution_market
from services.filing_briefs import briefs as filing_briefs_snapshot
from services.fundamentals import snapshot as fundamental_snapshot
from services.funnel import reuse_recent_cycle, run_or_reuse_cycle
from services.investment_committee import CommitteeDecisionRequest
from services.investment_committee import decide as run_investment_committee
from services.leaderboard import persist_leaderboard_snapshots
from services.llm_agent import run_agent
from services.market_features import capture_market_features, eligible
from services.personas.generic import build_rotation_note
from services.strategy_policy import StrategyPolicy
from services.trading_freeze import ensure_trading_open, is_trading_frozen
from settings import Settings, load_settings

logger = logging.getLogger(__name__)

ROTATION_RETRY_PROVIDER = "auto"
ROTATION_RETRY_MODEL = "rotation retry"


def _agent_runner(settings: Settings) -> Any:
    return lambda **kwargs: run_agent(settings=settings, **kwargs)


def _committee_runner(settings: Settings) -> Any:
    return lambda request, **kwargs: run_investment_committee(request, settings=settings, **kwargs)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _trade_payload(agent_name: str, transaction: Any, reasoning: str = "") -> dict[str, Any]:
    return {
        "trader": agent_name.title(),
        "action": getattr(transaction, "transaction_type", None) or transaction.action,
        "ticker": transaction.ticker,
        "quantity": transaction.quantity,
        "price": getattr(transaction, "price_per_share", None) or transaction.price,
        "total": getattr(transaction, "total_value", None) or transaction.total,
        "reasoning": getattr(transaction, "llm_reasoning", "") or reasoning,
        "status": "EXECUTED",
        "timestamp": _now(),
    }


def _hold_payload(agent_name: str, decision: dict[str, Any]) -> dict[str, Any]:
    return {
        "trader": agent_name.title(),
        "action": decision.get("decision", "HOLD").upper(),
        "ticker": decision.get("ticker", ""),
        "reasoning": decision.get("reasoning", ""),
        "status": "HOLD",
        "timestamp": _now(),
    }


def _process_agent(
    agent_user: Any,
    decision_input: DecisionInput,
    batch_id: int,
    trading: Trading,
    market_refresher: Any,
    risk_enforcer: Any,
    agent_runner: Any,
    committee_runner: Any,
    fundamentals_fetcher: Any = None,
    filing_briefs_fetcher: Any = None,
) -> list[dict[str, Any]]:
    """Process one account using immutable decision context and fresh execution quotes."""
    stocks = decision_input.context()["funnel_stocks"]
    cycle_id = decision_input.funnel_cycle_id
    market_open = decision_input.market_open
    market_snapshot_at = decision_input.captured_at
    account = Account.get_by_user_id(agent_user.id)
    if account is None:
        logger.warning("Skipping agent %s: account is missing", agent_user.username)
        return []
    strategy_config = getattr(agent_user, "strategy_config", None)
    strategy = json.loads(strategy_config) if strategy_config else {}
    multi_model = getattr(agent_user, "decision_architecture", "single_model") == "multi_model"
    autonomous = multi_model and strategy.get("autonomous") is True
    forced: list[Any] = []
    if not autonomous:
        risk_market = market_refresher(
            decision={}, holdings=Holding.all_for_user(agent_user.id), market_open=is_market_open()
        )
        forced = risk_enforcer(agent_user.id, risk_market.prices, cycle_id) if not risk_market.rejection else []
        if forced:
            for forced_transaction in forced:
                audit_id = record_forced_sell_audit(
                    agent_user.id,
                    ticker=forced_transaction.ticker,
                    reasoning=forced_transaction.llm_reasoning,
                    market_snapshot_at=risk_market.captured_at,
                    batch_id=batch_id,
                    created_at=forced_transaction.executed_at,
                )
                record_execution_quotes(risk_market, audit_id, forced_transaction.id)
        else:
            record_execution_quotes(risk_market, None)
    trades = [_trade_payload(agent_user.username, item) for item in forced]
    account = Account.get_by_user_id(agent_user.id)
    if account is None:
        return trades
    holdings = Holding.all_for_user(agent_user.id)
    holdings_data = [
        {"ticker": h.ticker, "quantity": h.quantity, "average_cost_per_share": h.average_cost_per_share}
        for h in holdings
    ]
    snapshot_prices = {ticker: quote["price"] for ticker, quote in decision_input.prices.items()}
    holdings_value = sum(
        (h.quantity * dec(snapshot_prices.get(h.ticker, h.average_cost_per_share)) for h in holdings), dec(0)
    )
    history = [
        {
            "action": t.transaction_type,
            "ticker": t.ticker,
            "quantity": t.quantity,
            "price": t.price_per_share,
            "total": t.total_value,
            "reasoning": t.llm_reasoning,
            "time": t.executed_at,
        }
        for t in Transaction.recent_for_user(agent_user.id, limit=5)
    ]
    audit = DecisionAuditRecorder(batch_id, agent_user.id, market_snapshot_at, cycle_id)
    decision_recorders: list[DecisionAuditRecorder] = []
    rejections_feed = load_recent_rejections(agent_user.id)

    def record_decision(metadata: dict[str, Any]) -> None:
        recorder = DecisionAuditRecorder(batch_id, agent_user.id, market_snapshot_at, cycle_id)
        recorder.record_decision(metadata)
        decision_recorders.append(recorder)

    policy = None
    if not autonomous:
        policy = StrategyPolicy.from_config(strategy)
        eligible_tickers = frozenset(
            stock["ticker"]
            for stock in decision_input.funnel_stocks
            if not decision_input.features or eligible(decision_input.features.get(stock["ticker"], {}))
        )
        policy = replace(
            policy,
            eligible_instruments=(policy.eligible_instruments & eligible_tickers)
            if policy.eligible_instruments is not None
            else eligible_tickers,
        )

    if multi_model:
        fundamentals = _committee_fundamentals(fundamentals_fetcher, decision_input, holdings_data, agent_user.username)
        filing_briefs = _committee_filing_briefs(
            filing_briefs_fetcher, decision_input, holdings_data, agent_user.username
        )
        decision = committee_runner(
            CommitteeDecisionRequest(
                agent_name=agent_user.username,
                strategy=strategy,
                persona_prompt=getattr(agent_user, "persona_prompt", None) or "",
                holdings=holdings_data,
                cash=float(account.cash_balance),
                portfolio_value=float(account.cash_balance + holdings_value),
                market_open=market_open,
                trade_history=history,
                decision_input=decision_input,
                fundamentals=fundamentals,
                filing_briefs=filing_briefs,
            ),
            step_audit=audit.record_committee_step,
            decision_audit=record_decision,
        )
    else:
        decision = agent_runner(
            agent_name=agent_user.username,
            funnel_stocks=stocks,
            holdings=holdings_data,
            cash=float(account.cash_balance),
            portfolio_value=float(account.cash_balance + holdings_value),
            market_open=market_open,
            trade_history=history,
            decision_audit=record_decision,
            decision_input=decision_input,
            recent_rejections=rejections_feed,
        )
    if not decision:
        if multi_model and decision is None:
            raise RuntimeError("Committee decision unavailable; inspect the model-step audit for the failed review")
        return trades

    def attempt(
        attempted: dict[str, Any],
        recorder: DecisionAuditRecorder,
        current_holdings: list[Any],
    ) -> tuple[Any, dict[str, str] | None]:
        """Execute one parsed decision, complete its audit, and collect its trade payload."""
        rejection: dict[str, str] | None = None
        action = (
            attempted.get("decision", "HOLD").upper() if isinstance(attempted.get("decision", "HOLD"), str) else "HOLD"
        )
        execution_market_open = is_market_open()
        execution_market = (
            market_refresher(decision=attempted, holdings=current_holdings, market_open=execution_market_open)
            if action in {"BUY", "SELL"}
            else ExecutionMarket(MappingProxyType({}))
        )
        item = None
        if action in {"BUY", "SELL"}:
            try:
                result = trading.execute_decision(
                    DecisionOrder(
                        agent_user.id,
                        attempted.get("ticker", ""),
                        cast(OrderAction, action),
                        dec(attempted.get("allocation_percentage", 0)),
                        recorder.order_reference,
                        attempted.get("reasoning") if isinstance(attempted.get("reasoning"), str) else None,
                        cycle_id,
                        not execution_market_open,
                        policy,
                        enforce_investment_guardrails=not autonomous,
                    ),
                    execution_market,
                )
                item = result.order
            except TradingError as error:
                rejection = {"code": error.code, "message": str(error)}
        execution_status = "executed" if item else ("hold" if action == "HOLD" else "rejected")
        recorder.complete(execution_market, item.transaction_id if item else None, execution_status, rejection)
        trades.append(
            _trade_payload(
                agent_user.username,
                item,
                attempted.get("reasoning", "") if isinstance(attempted.get("reasoning"), str) else "",
            )
            if item
            else _hold_payload(agent_user.username, attempted)
        )
        return item, rejection

    def retry_blocked_buy(blocked_decision: dict[str, Any]) -> None:
        """Re-attempt a position-capped BUY once after a slot was freed, under a fresh audit row."""
        retry_recorder = DecisionAuditRecorder(batch_id, agent_user.id, market_snapshot_at, cycle_id)
        retry_recorder.record_decision(
            {
                "provider": ROTATION_RETRY_PROVIDER,
                "model_name": ROTATION_RETRY_MODEL,
                "response_status": "parsed",
                "parsed_decision": blocked_decision,
            }
        )
        attempt(blocked_decision, retry_recorder, Holding.all_for_user(agent_user.id))

    def offer_rotation(blocked_decision: dict[str, Any], message: str) -> None:
        """Give the agent one follow-up call to sell a holding and fund its position-capped BUY."""
        try:
            current_account = Account.get_by_user_id(agent_user.id)
            if current_account is None or policy is None:
                return
            current_holdings = Holding.all_for_user(agent_user.id)
            if len(current_holdings) < policy.max_positions:
                retry_blocked_buy(blocked_decision)
                return
            held_tickers = sorted(holding.ticker for holding in current_holdings)
            recorders_before = len(decision_recorders)
            followup = agent_runner(
                agent_name=agent_user.username,
                funnel_stocks=stocks,
                holdings=[
                    {"ticker": h.ticker, "quantity": h.quantity, "average_cost_per_share": h.average_cost_per_share}
                    for h in current_holdings
                ],
                cash=float(current_account.cash_balance),
                portfolio_value=float(
                    current_account.cash_balance
                    + sum(
                        (
                            h.quantity * dec(snapshot_prices.get(h.ticker, h.average_cost_per_share))
                            for h in current_holdings
                        ),
                        dec(0),
                    )
                ),
                market_open=market_open,
                trade_history=history,
                decision_audit=record_decision,
                decision_input=decision_input,
                recent_rejections=rejections_feed,
                rotation_note=build_rotation_note(blocked_decision, message, held_tickers),
            )
        except Exception:
            logger.exception("Rotation offer failed for %s", agent_user.username)
            return
        if len(decision_recorders) == recorders_before or followup is None:
            return
        followup_recorder = decision_recorders[-1]
        followup_action = followup.get("decision", "HOLD")
        followup_action = followup_action.upper().strip() if isinstance(followup_action, str) else "HOLD"
        followup_ticker = str(followup.get("ticker", "")).upper().strip()
        if followup_action != "SELL" or followup_ticker not in held_tickers:
            logger.info(
                "Agent %s declined rotation offer (%s %s)", agent_user.username, followup_action, followup_ticker
            )
            followup_recorder.complete(ExecutionMarket(MappingProxyType({})), None, "hold", None)
            trades.append(_hold_payload(agent_user.username, followup))
            return
        item, _ = attempt(followup, followup_recorder, current_holdings)
        if item is None:
            return
        if len(Holding.all_for_user(agent_user.id)) < policy.max_positions:
            retry_blocked_buy(blocked_decision)
        else:
            logger.info("Agent %s rotation sell did not free a position slot; BUY not retried", agent_user.username)

    decisions = decision if isinstance(decision, list) else [decision]
    blocked_buy: dict[str, Any] | None = None
    blocked_message = ""
    rotation_sell_failed = False
    for decision, recorder in zip(decisions, decision_recorders, strict=True):
        if multi_model and rotation_sell_failed and decision.get("decision") == "BUY":
            rotation_rejection = {
                "code": "rotation_sell_failed",
                "message": "Rotation BUY skipped because its SELL did not execute",
            }
            recorder.complete(ExecutionMarket(MappingProxyType({})), None, "not_attempted", rotation_rejection)
            trades.append(_hold_payload(agent_user.username, decision))
            continue
        item, rejection = attempt(decision, recorder, Holding.all_for_user(agent_user.id))
        if multi_model and decision.get("decision") == "SELL" and item is None:
            rotation_sell_failed = True
        if blocked_buy is None and rejection and rejection.get("code") == "max_positions_reached":
            blocked_buy = decision
            blocked_message = rejection.get("message", "")
    if blocked_buy is not None and not multi_model and policy is not None:
        offer_rotation(blocked_buy, blocked_message)
    return trades


def _committee_fundamentals(
    fetcher: Any, decision_input: DecisionInput, holdings: list[dict[str, Any]], agent_name: str
) -> Mapping[str, Any]:
    """Read committee-only fundamentals evidence from the warm store; failures never block a decision."""
    if fetcher is None:
        return {}
    tickers = {stock["ticker"] for stock in decision_input.funnel_stocks} | {holding["ticker"] for holding in holdings}
    try:
        snapshot: Mapping[str, Any] = fetcher(
            sorted(tickers), as_of=datetime.fromisoformat(decision_input.captured_at), prices=decision_input.prices
        )
        return snapshot
    except Exception:
        logger.exception("Fundamentals snapshot failed for %s; deciding without it", agent_name)
        return {}


def _committee_filing_briefs(
    fetcher: Any, decision_input: DecisionInput, holdings: list[dict[str, Any]], agent_name: str
) -> Mapping[str, Any]:
    """Fetch committee-only filed-report briefs; failures never block a decision."""
    if fetcher is None:
        return {}
    tickers = {stock["ticker"] for stock in decision_input.funnel_stocks} | {holding["ticker"] for holding in holdings}
    try:
        briefs: Mapping[str, Any] = fetcher(sorted(tickers), as_of=datetime.fromisoformat(decision_input.captured_at))
        return briefs
    except Exception:
        logger.exception("Filing briefs fetch failed for %s; deciding without them", agent_name)
        return {}


class AgentDecisionProcessor:
    """Execute one agent's immutable decision against fresh quotes and the shared trading module."""

    def __init__(
        self,
        trading: Trading | None = None,
        *,
        market_refresher: Any = None,
        risk_enforcer: Any = None,
        agent_runner: Any = None,
        committee_runner: Any = None,
        fundamentals_fetcher: Any = None,
        filing_briefs_fetcher: Any = None,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or load_settings()
        self._trading = trading or Trading(settings=self._settings)
        self._market_refresher = market_refresher or refresh_execution_market
        self._risk_enforcer = risk_enforcer or auto_enforce_risk_rules
        self._agent_runner = agent_runner or _agent_runner(self._settings)
        self._committee_runner = committee_runner or _committee_runner(self._settings)
        if fundamentals_fetcher is not None:
            self._fundamentals_fetcher = fundamentals_fetcher
        elif self._settings.fundamentals_enabled:
            self._fundamentals_fetcher = lambda tickers, *, as_of, prices: fundamental_snapshot(
                tickers, as_of=as_of, prices=prices, settings=self._settings
            )
        else:
            self._fundamentals_fetcher = None
        if filing_briefs_fetcher is not None:
            self._filing_briefs_fetcher = filing_briefs_fetcher
        elif self._settings.filing_briefs_enabled:
            self._filing_briefs_fetcher = lambda tickers, *, as_of: filing_briefs_snapshot(
                tickers, as_of=as_of, settings=self._settings
            )
        else:
            self._filing_briefs_fetcher = None

    def process(self, agent_user: Any, decision_input: DecisionInput, batch_id: int) -> list[dict[str, Any]]:
        return _process_agent(
            agent_user,
            decision_input,
            batch_id,
            self._trading,
            self._market_refresher,
            self._risk_enforcer,
            self._agent_runner,
            self._committee_runner,
            self._fundamentals_fetcher,
            self._filing_briefs_fetcher,
        )


TradePublisher = Callable[[dict[str, Any]], None]
StatusPublisher = Callable[[], None]
AgentProcessor = Callable[[Any, DecisionInput, int], list[dict[str, Any]]]
BatchStarter = Callable[[int], None]


class DecisionBatchRunner:
    """Run a durable decision batch without holding a portfolio lock across external work."""

    def __init__(
        self,
        processor: AgentProcessor | None = None,
        *,
        funnel_runner: Callable[[], dict[str, Any] | None] | None = None,
        recent_cycle_loader: Callable[[], dict[str, Any] | None] | None = None,
        agent_loader: Callable[[], list[Any]] | None = None,
        decision_input_capturer: Callable[..., DecisionInput] | None = None,
        feature_builder: Callable[..., dict[str, Any]] | None = None,
        corporate_action_scanner: Callable[[], Any] | None = None,
        leaderboard_persister: Callable[[dict[str, Any]], Any] | None = None,
        trade_publisher: TradePublisher | None = None,
        status_publisher: StatusPublisher | None = None,
        batch_starter: BatchStarter | None = None,
        store: DecisionBatchStore | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or load_settings()
        self._processor = processor or AgentDecisionProcessor(settings=self._settings).process
        self._funnel_runner = funnel_runner or partial(run_or_reuse_cycle, settings=self._settings)
        self._recent_cycle_loader = recent_cycle_loader or partial(reuse_recent_cycle, settings=self._settings)
        self._agent_loader = agent_loader or User.llm_agents
        self._decision_input_capturer = decision_input_capturer or capture_decision_input
        self._feature_builder = feature_builder or capture_market_features
        self._corporate_action_scanner = corporate_action_scanner or partial(
            scan_all_corporate_actions, settings=self._settings
        )
        self._leaderboard_persister = leaderboard_persister or partial(
            persist_leaderboard_snapshots, settings=self._settings
        )
        self._trade_publisher = trade_publisher or (lambda _: None)
        self._status_publisher = status_publisher or (lambda: None)
        self._batch_starter = batch_starter or self._start_worker
        self._store = store or DecisionBatchStore()

    def start(self, now: datetime) -> dict[str, Any]:
        """Create one durable batch and dispatch its worker unless execution is blocked."""
        if is_trading_frozen(self._settings, now):
            return {"error": "Trading is frozen: the experiment period has ended.", "reason": "trading_frozen"}
        created = self._begin(now)
        if isinstance(created, dict):
            return created
        self._batch_starter(created)
        status = self.status()
        self._publish_status()
        return status

    def _begin(self, now: datetime) -> int | dict[str, Any]:
        """Create one durable batch unless another batch or its cooldown blocks it."""
        started = self._store.start(
            now,
            timedelta(seconds=self._settings.decision_batch_cooldown_seconds),
            (agent.id for agent in self._agent_loader()),
        )
        if started.batch_id is not None:
            return cast(int, started.batch_id)
        if started.blocked_reason == "active":
            return {"error": "A decision batch is already in progress.", "reason": "active"}
        return {
            "error": "Manual decision batch cooldown is active.",
            "reason": "cooldown",
            "next_eligible_at": started.next_eligible_at,
        }

    def _start_worker(self, batch_id: int) -> None:
        threading.Thread(
            target=self.run,
            args=(batch_id,),
            daemon=True,
            name=f"decision-batch-{batch_id}",
        ).start()

    def _publish_trade(self, trade: dict[str, Any]) -> None:
        try:
            self._trade_publisher(trade)
        except (RuntimeError, TypeError, ValueError):
            logger.exception("Trade publisher rejected update")

    def _publish_status(self) -> None:
        try:
            self._status_publisher()
        except (RuntimeError, TypeError, ValueError):
            logger.exception("Decision batch publisher rejected update")

    def recover_interrupted(self) -> None:
        self._store.recover_interrupted(_now())

    def status(self) -> dict[str, Any]:
        batch = self._store.latest()
        if batch is None:
            return {
                "batch_id": None,
                "status": "idle",
                "last_triggered_at": None,
                "last_completed_at": None,
                "next_eligible_at": None,
                "counts": {"total": 0, "completed": 0, "failed": 0},
                "agents": {},
            }
        return self._load_status(batch)

    def week_status(
        self,
        week_start: date | str | None = None,
        timezone: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Return the complete manual-decision reminder state for one local Monday–Sunday week."""
        timezone = timezone or self._settings.decision_reminder_timezone
        try:
            zone = ZoneInfo(timezone)
        except ZoneInfoNotFoundError as error:
            raise ValueError("Unknown timezone") from error
        current = (now or datetime.now(UTC)).astimezone(zone)
        if isinstance(week_start, str):
            try:
                week_start = date.fromisoformat(week_start)
            except ValueError as error:
                raise ValueError("week_start must be an ISO date") from error
        if week_start is not None and week_start.weekday() != 0:
            raise ValueError("week_start must be a Monday")
        start = week_start or current.date() - timedelta(days=current.date().weekday())
        schedule = self._reminder_schedule(zone)
        end = start + timedelta(days=7)
        lower = datetime.combine(start, time.min, zone).astimezone(UTC).isoformat()
        upper = datetime.combine(end, time.min, zone).astimezone(UTC).isoformat()
        batches = self._store.during(lower, upper)
        ai_account_count = self._store.agent_count()
        summaries = [self._load_status(batch) for batch in batches]
        by_day: dict[date, list[dict[str, Any]]] = {}
        for summary in summaries:
            local_day = datetime.fromisoformat(summary["last_triggered_at"]).astimezone(zone).date()
            if start <= local_day < end:
                by_day.setdefault(local_day, []).append(summary)
        scheduled: dict[date, datetime] = {}
        for offset in range(7):
            nominal = start + timedelta(days=offset)
            if nominal.weekday() in schedule["weekdays"]:
                due_day = self._next_open_day(nominal)
                reminder_at = datetime.combine(due_day, schedule["time"], zone)
                if start <= due_day < end and not is_trading_frozen(self._settings, reminder_at):
                    scheduled[due_day] = reminder_at
        days = []
        for offset in range(7):
            day = start + timedelta(days=offset)
            history = by_day.get(day, [])
            latest = history[0] if history else None
            due_at = scheduled.get(day)
            state = latest["status"] if latest else "not_due"
            if latest is None and due_at and current >= due_at:
                state = "due"
            days.append(
                {
                    "date": day.isoformat(),
                    "weekday": day.strftime("%A"),
                    "is_today": day == current.date(),
                    "state": state,
                    "due_at": due_at.isoformat() if due_at else None,
                    "batch": latest,
                    "run_count": len(history),
                }
            )
        current_batch = next((summary for summary in summaries if summary["status"] == "running"), None)
        latest = summaries[0] if summaries else None
        next_due = next((due for due in sorted(scheduled.values()) if due > current), None)
        return {
            "week_start": start.isoformat(),
            "timezone": timezone,
            "schedule": {
                "kind": "reminder",
                "weekdays": list(schedule["weekdays"]),
                "time": self._settings.decision_reminder_time,
            },
            "days": days,
            "current_batch": current_batch,
            "latest_batch": latest,
            "next_reminder_at": next_due.isoformat() if next_due else None,
            "ai_account_count": ai_account_count,
        }

    def run(self, batch_id: int) -> None:
        try:
            ensure_trading_open(self._settings)
            result = self._recent_cycle_result()
            agents = self._agent_loader()
            ensure_trading_open(self._settings)
            try:
                self._corporate_action_scanner()
            except (ConnectionError, OSError, ValueError):
                logger.exception("Corporate-actions scan failed")
            decision_input = self._decision_input_capturer(
                result or {},
                additional_tickers=self._held_tickers(agents),
                feature_builder=lambda prices, captured_at: self._feature_builder(prices, as_of=captured_at),
            )
            if not decision_input.funnel_stocks:
                raise RuntimeError("No market data available for this decision batch")
            prices = {ticker: quote["price"] for ticker, quote in decision_input.prices.items()}
            self._store.record_input(batch_id, decision_input)
            for agent in agents:
                ensure_trading_open(self._settings)
                self._mark_agent_running(batch_id, agent.id)
                self._publish_status()
                try:
                    trades = self._processor(agent, decision_input, batch_id)
                    for trade in trades:
                        self._publish_trade(trade)
                    self._mark_agent_completed(batch_id, agent.id, trades)
                except Exception as error:
                    logger.exception("Agent %s failed", agent.username)
                    self._mark_agent_failed(batch_id, agent.id, error)
                self._publish_status()
            self._leaderboard_persister(prices)
            self._mark_batch_completed(batch_id)
        except Exception as error:
            logger.exception("Decision batch %s failed", batch_id)
            self._store.fail(batch_id, _now(), str(error))
        finally:
            self._publish_status()

    def _recent_cycle_result(self) -> dict[str, Any] | None:
        """Reuse a fresh completed funnel cycle, falling back to capturing a new one."""
        try:
            result = self._recent_cycle_loader()
        except (ConnectionError, OSError, RuntimeError, ValueError, KeyError):
            logger.exception("Recent funnel cycle reuse failed; capturing a fresh cycle")
            result = None
        return result if result is not None else self._funnel_runner()

    def _reminder_schedule(self, timezone: ZoneInfo) -> dict[str, Any]:
        try:
            hour, minute = (int(part) for part in self._settings.decision_reminder_time.split(":", maxsplit=1))
            reminder_time = time(hour, minute)
        except ValueError as error:
            raise ValueError("DECISION_REMINDER_TIME must be HH:MM") from error
        weekdays = self._settings.decision_reminder_weekdays
        if any(day not in range(7) for day in weekdays):
            raise ValueError("DECISION_REMINDER_WEEKDAYS must contain ISO weekdays from 0 through 6")
        return {"timezone": timezone, "weekdays": weekdays, "time": reminder_time}

    @staticmethod
    def _next_open_day(day: date) -> date:
        calendar = xcals.get_calendar("XNYS")
        session = calendar.date_to_session(day, direction="next")
        return cast(date, session.date())

    def _load_status(self, batch: BatchRecord) -> dict[str, Any]:
        agents = self._store.agent_statuses(batch.id)
        triggered = datetime.fromisoformat(batch.triggered_at)
        return {
            "batch_id": batch.id,
            "status": batch.status,
            "last_triggered_at": batch.triggered_at,
            "last_completed_at": batch.completed_at,
            "next_eligible_at": (
                triggered + timedelta(seconds=self._settings.decision_batch_cooldown_seconds)
            ).isoformat(),
            "counts": {
                "total": len(agents),
                "completed": sum(agent.status == "completed" for agent in agents),
                "failed": sum(agent.status == "failed" for agent in agents),
            },
            "error": batch.error,
            "agents": {
                agent.username: {
                    "status": agent.status,
                    "completed_at": agent.completed_at,
                    "error": agent.error,
                    "trade_count": agent.trade_count,
                }
                for agent in agents
            },
        }

    @staticmethod
    def _held_tickers(agents: list[Any]) -> set[str]:
        return {holding.ticker for agent in agents for holding in Holding.all_for_user(agent.id)}

    def _mark_agent_running(self, batch_id: int, user_id: int) -> None:
        self._store.mark_agent_running(batch_id, user_id, _now())

    def _mark_agent_completed(self, batch_id: int, user_id: int, trades: list[dict[str, Any]]) -> None:
        self._store.mark_agent_completed(
            batch_id,
            user_id,
            _now(),
            sum(trade.get("status") == "EXECUTED" for trade in trades),
        )

    def _mark_agent_failed(self, batch_id: int, user_id: int, error: Exception) -> None:
        self._store.mark_agent_failed(batch_id, user_id, _now(), str(error))

    def _mark_batch_completed(self, batch_id: int) -> None:
        self._store.complete(batch_id, _now())
