"""All strategies the engine knows about. Add new ones here."""

from __future__ import annotations

from sqlalchemy.orm import Session

from tia.models import Strategy as StrategyRow
from tia.strategies.base import Strategy
from tia.strategies.index_trend import IndexTrend
from tia.strategies.pattern_reversal import PatternReversal
from tia.strategies.pullback_uptrend import PullbackUptrend
from tia.strategies.trend_breakout import TrendBreakout
from tia.strategies.trend_following import TrendFollowing
from tia.types import utcnow

STRATEGIES: dict[str, Strategy] = {
    s.id: s for s in (TrendBreakout(), PatternReversal(), TrendFollowing(), PullbackUptrend(), IndexTrend())
}


def get_strategy(strategy_id: str) -> Strategy:
    try:
        return STRATEGIES[strategy_id]
    except KeyError as e:
        raise KeyError(f"unknown strategy {strategy_id!r}") from e


def sync_strategies(session: Session) -> None:
    """Insert missing strategy rows. Existing rows keep the user's parameters and enabled flag; a newer
    code version merges in any new default parameters and bumps the stored version."""
    for s in STRATEGIES.values():
        row = session.get(StrategyRow, s.id)
        if row is None:
            session.add(StrategyRow(
                id=s.id, name=s.name, description=s.description, parameters_json=dict(s.default_params),
                version=s.version, enabled=s.enabled_by_default,
            ))
        else:
            if not s.paper_ready and row.enabled:
                row.enabled = False  # research-only strategies never send live signals
            merged = {**s.default_params, **{k: v for k, v in row.parameters_json.items() if k in s.default_params}}
            if merged != row.parameters_json or row.name != s.name or row.description != s.description:
                row.parameters_json, row.name, row.description = merged, s.name, s.description
                row.version += 1
                row.updated_at = utcnow()
