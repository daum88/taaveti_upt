"""Simulation trading freeze at the end of the configured experiment period."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from settings import Settings

NEW_YORK = ZoneInfo("America/New_York")
TRADING_FROZEN_CODE = "trading_frozen"


class TradingFrozenError(Exception):
    """Trading is closed because the experiment period has ended."""

    code = TRADING_FROZEN_CODE

    def __init__(self, end_date_iso: str) -> None:
        super().__init__(f"Trading is frozen: the experiment period ended on {end_date_iso}")


def freeze_boundary(settings: Settings) -> datetime:
    """Return the instant the experiment period closes (end of the final day, New York time)."""
    return datetime.combine(settings.experiment_end_date + timedelta(days=1), time.min, tzinfo=NEW_YORK)


def is_trading_frozen(settings: Settings, now: datetime | None = None) -> bool:
    current = (now or datetime.now(UTC)).astimezone(NEW_YORK)
    return current >= freeze_boundary(settings)


def ensure_trading_open(settings: Settings, now: datetime | None = None) -> None:
    if is_trading_frozen(settings, now):
        raise TradingFrozenError(settings.experiment_end_date.isoformat())
