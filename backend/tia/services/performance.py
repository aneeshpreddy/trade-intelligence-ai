"""Performance metrics shared by backtests and paper trading."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from tia.config import Settings
from tia.enums import REAL_FEEDS, DataSource, RunType, TradeStatus
from tia.models import PaperTrade, StrategyPerformance
from tia.models import Strategy as StrategyRow
from tia.scoring import score_bucket


@dataclass
class TradeResult:
    exit_time: datetime
    net_pnl: float
    r_multiple: float | None = None
    score: float | None = None


def compute_metrics(trades: list[TradeResult], starting_equity: float) -> dict[str, Any]:
    trades = sorted(trades, key=lambda t: t.exit_time)
    wins = [t for t in trades if t.net_pnl > 0]
    losses = [t for t in trades if t.net_pnl <= 0]
    gross_win = sum(t.net_pnl for t in wins)
    gross_loss = -sum(t.net_pnl for t in losses)
    equity, peak, max_dd, max_dd_pct = starting_equity, starting_equity, 0.0, 0.0
    curve = []
    for t in trades:
        equity += t.net_pnl
        peak = max(peak, equity)
        dd = peak - equity
        if dd > max_dd:
            max_dd, max_dd_pct = dd, dd / peak * 100 if peak else 0.0
        curve.append({"time": int(t.exit_time.timestamp()), "equity": round(equity, 2)})
    rs = [t.r_multiple for t in trades if t.r_multiple is not None]
    buckets: dict[str, dict[str, float]] = {}
    for t in trades:
        if t.score is None:
            continue
        b = buckets.setdefault(score_bucket(t.score), {"trades": 0, "wins": 0})
        b["trades"] += 1
        b["wins"] += 1 if t.net_pnl > 0 else 0
    for b in buckets.values():
        b["win_rate"] = round(b["wins"] / b["trades"] * 100, 1)
    n = len(trades)
    return {
        "total_trades": n,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / n * 100, 2) if n else 0.0,
        "net_pnl": round(sum(t.net_pnl for t in trades), 2),
        "profit_factor": round(gross_win / gross_loss, 3) if gross_loss > 0 else None,
        "max_drawdown": round(max_dd, 2),
        "max_drawdown_pct": round(max_dd_pct, 3),
        "avg_r": round(sum(rs) / len(rs), 3) if rs else None,
        "equity_curve": curve,
        "score_buckets": dict(sorted(buckets.items())),
    }


def refresh_paper_performance(
    session: Session, strategy_id: str, currency: str, settings: Settings, real: bool = False,
) -> None:
    """Recompute the PAPER row for one strategy, currency and kind of data (simulated or real) from its closed
    paper trades. Simulated and real-data results are never mixed."""
    sources = sorted(REAL_FEEDS) if real else [DataSource.SIMULATED]
    trades = session.scalars(
        select(PaperTrade).where(
            PaperTrade.strategy_id == strategy_id, PaperTrade.currency == currency, PaperTrade.status == TradeStatus.CLOSED,
            PaperTrade.source.in_(sources),
        )
    ).all()
    if not trades:
        return
    results = []
    for t in trades:
        planned = t.initial_stop if t.initial_stop is not None else t.stop_loss  # a trailing stop moves stop_loss
        risk = abs(float(t.entry_price) - float(planned)) * t.quantity
        assert t.exit_time is not None and t.net_pnl is not None
        results.append(TradeResult(t.exit_time, float(t.net_pnl), float(t.net_pnl) / risk if risk else None))
    equity = settings.risk.equity_inr if currency == "INR" else settings.risk.equity_usd
    m = compute_metrics(results, equity)
    strat = session.get(StrategyRow, strategy_id)
    session.execute(delete(StrategyPerformance).where(
        StrategyPerformance.strategy_id == strategy_id, StrategyPerformance.run_type == RunType.PAPER,
        StrategyPerformance.currency == currency, StrategyPerformance.is_tentative.is_(not real),
    ))
    seen = {t.source for t in trades}
    session.add(StrategyPerformance(
        strategy_id=strategy_id, strategy_version=strat.version if strat else 1, run_type=RunType.PAPER,
        currency=currency, period_start=min(t.entry_time for t in trades), period_end=max(r.exit_time for r in results),
        total_trades=m["total_trades"], wins=m["wins"], losses=m["losses"], win_rate=m["win_rate"],
        net_pnl=m["net_pnl"], profit_factor=m["profit_factor"], max_drawdown=m["max_drawdown"],
        max_drawdown_pct=m["max_drawdown_pct"], avg_r=m["avg_r"],
        data_source=seen.pop() if len(seen) == 1 else "MIXED", is_tentative=not real,
        params=strat.parameters_json if strat else {}, details={"equity_curve": m["equity_curve"]},
    ))
