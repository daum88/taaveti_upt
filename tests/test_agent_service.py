"""
Tests for services.agent_service — validation and error handling.
Exercises the pure control-flow paths without hitting the LLM.
"""

import asyncio
import sqlite3
import sys
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from services import agent_service  # noqa: E402
from services.agent_service import ServiceError, _require_agent, _strategy_config, chat, deep_analysis  # noqa: E402
from settings import load_settings  # noqa: E402


@pytest.fixture(autouse=True)
def in_memory_db(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.row_factory = sqlite3.Row

    schema_path = Path(__file__).parent.parent / "db" / "schema.sql"
    conn.executescript(schema_path.read_text())
    conn.execute("INSERT INTO users (id, username, user_type) VALUES (1, 'agent_alpha', 'llm_agent')")
    conn.execute("INSERT INTO accounts (id, user_id, cash_balance_e8) VALUES (1, 1, 1000000000000)")
    conn.commit()

    @contextmanager
    def mock_get_db():
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    for mod in (
        "adapters.sqlite.connection",
        "adapters.sqlite.portfolio_state",
        "adapters.sqlite.agent_portfolios",
        "adapters.sqlite.instrument_catalogue",
    ):
        monkeypatch.setattr(f"{mod}.get_db", mock_get_db)


def test_require_agent_rejects_unknown():
    with pytest.raises(ServiceError) as exc:
        _require_agent("bob")
    assert exc.value.status_code == 400


def test_require_agent_returns_known_user():
    user = _require_agent("agent_alpha")
    assert user.username == "agent_alpha"


def test_strategy_config_is_loaded_from_agent_record():
    user = _require_agent("agent_alpha")
    user.set_strategy("Test", "Test strategy", '{"max_positions": 3, "max_allocation": 0.12}')

    strategy = _strategy_config(_require_agent("agent_alpha"))

    assert strategy["max_positions"] == 3
    assert strategy["max_allocation"] == 0.12
    assert strategy["style"] == "balanced"


def test_service_error_payload_includes_extra():
    err = ServiceError("boom", status_code=500, extra={"raw": "xyz"})
    payload = err.to_payload()
    assert payload == {"error": "boom", "raw": "xyz"}


def test_chat_requires_message():
    with pytest.raises(ServiceError) as exc:
        asyncio.run(chat("agent_alpha", "   "))
    assert exc.value.status_code == 400


def test_chat_rejects_unknown_agent():
    with pytest.raises(ServiceError) as exc:
        asyncio.run(chat("bob", "hello"))
    assert exc.value.status_code == 400


def test_deep_analysis_rejects_unknown_agent():
    with pytest.raises(ServiceError) as exc:
        asyncio.run(deep_analysis("bob"))
    assert exc.value.status_code == 400


@pytest.mark.parametrize("operation", ["chat", "deep_analysis", "build_portfolio"])
def test_interactive_agent_prompts_include_the_injected_experiment_end_date(operation, monkeypatch):
    monkeypatch.setattr(agent_service.Account, "get_by_user_id", lambda _: SimpleNamespace(cash_balance=10_000))
    monkeypatch.setattr(agent_service.Holding, "all_for_user", lambda _: [])
    monkeypatch.setattr(agent_service.Transaction, "recent_for_user", lambda *_, **__: [])
    monkeypatch.setattr(agent_service, "compute_portfolio_snapshot", lambda _: {"total_value": 10_000})
    monkeypatch.setattr(agent_service, "_load_watchlist", lambda _: ([], []))
    monkeypatch.setattr(agent_service, "_research_by_ticker", lambda _: {})
    monkeypatch.setattr(agent_service, "fetch_prices_batch", lambda _: {})
    monkeypatch.setattr(agent_service, "is_market_open", lambda: False)
    monkeypatch.setattr(agent_service._agent_portfolios, "record_analysis", lambda *_: None)
    prompts = []

    class Client:
        def is_supported(self, _provider):
            return True

        def default_model(self, _provider):
            return "test-model"

        def complete_chat(self, _provider, _model, system_prompt, user_message, **_kwargs):
            prompts.append(f"{system_prompt}\n{user_message}")
            return None if operation == "build_portfolio" else "The evaluation horizon is short."

    settings = load_settings({"EXPERIMENT_END_DATE": "2026-11-27"})
    if operation == "chat":
        asyncio.run(chat("agent_alpha", "What is your horizon?", settings=settings, client=Client()))
    elif operation == "deep_analysis":
        asyncio.run(deep_analysis("agent_alpha", settings=settings, client=Client()))
    else:
        with pytest.raises(ServiceError, match="LLM call failed"):
            asyncio.run(
                agent_service.build_portfolio(
                    "agent_alpha", portfolio_operation=nullcontext, settings=settings, client=Client()
                )
            )

    assert len(prompts) == 1
    assert "Experiment end date: 2026-11-27 (inclusive, America/New_York)" in prompts[0]
    assert "Remaining horizon:" in prompts[0]
    assert "final mark-to-market portfolio value" in prompts[0]
