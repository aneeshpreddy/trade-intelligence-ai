"""HTTP API consumed by the desktop app. Everything is local (127.0.0.1) and unauthenticated by design."""

from __future__ import annotations

import html
import threading
import webbrowser
from datetime import date, datetime
from typing import Any

import pandas as pd
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from tia import market_calendar as cal
from tia.analytics.analyze import analyze_frame
from tia.analytics.patterns import confirmation
from tia.api.schemas import (
    BacktestRequest,
    DataSyncRequest,
    ResearchRequest,
    SignalAction,
    StrategyUpdate,
    WatchlistUpdate,
    ZerodhaCredentials,
    ZerodhaLogin,
)
from tia.catalog import spec_for
from tia.config import Settings, load_settings, save_settings
from tia.db import get_db, session_scope
from tia.enums import REAL_FEEDS, DataSource, SignalStatus, TradeStatus
from tia.execution import market_exit
from tia.models import (
    Alert,
    CandlestickPattern,
    IngestionRun,
    Instrument,
    MarketPrice,
    MarketState,
    PaperTrade,
    ResearchRun,
    Signal,
    StrategyPerformance,
    TechnicalIndicator,
    TradeEvent,
)
from tia.models import Strategy as StrategyRow
from tia.providers.kite import KiteError
from tia.research import study
from tia.services import broker, ingestion, market_data, paper, pipeline
from tia.services.backtest import run_backtest
from tia.services.common import load_bars
from tia.services.options_service import latest_chain
from tia.services.signals import htf_trend, set_signal_status
from tia.strategies.base import ExitPolicy
from tia.strategies.registry import STRATEGIES
from tia.types import utcnow

router = APIRouter(prefix="/api")

TIMEFRAMES = ("5m", "15m", "1h", "1d")


def _feed(request: Request) -> Any:
    return request.app.state.feed


def _sec(dt: datetime | pd.Timestamp) -> int:
    return int(pd.Timestamp(dt).timestamp())


def _num(v: Any) -> float | None:
    return None if v is None else float(v)


def _inst_dict(i: Instrument) -> dict[str, Any]:
    return {
        "id": i.id, "key": i.key, "symbol": i.symbol, "name": i.name, "exchange": i.exchange, "market": i.market,
        "type": i.instrument_type, "currency": i.currency, "timezone": i.timezone, "lot_size": i.lot_size,
        "data_feed": i.data_feed, "is_active": i.is_active, "has_derivatives": i.has_derivatives,
        "has_intraday_volume": i.has_intraday_volume,
    }


def _get_inst(db: Session, inst_id: int) -> Instrument:
    inst = db.get(Instrument, inst_id)
    if inst is None:
        raise HTTPException(404, "instrument not found")
    return inst


# -- system ------------------------------------------------------------------------------------------
@router.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, "app": "Trade Intelligence AI", "version": "1.0.0", "real_orders": False}


@router.get("/status")
def status(request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    feed = _feed(request)
    mode = load_settings().data_mode
    src = _sources("real" if mode == "LIVE" else "simulated") or []  # counts for the current mode's data
    counts = {
        "active_signals": db.scalar(select(func.count()).select_from(Signal).where(
            Signal.status == SignalStatus.ACTIVE, Signal.source.in_(src))),
        "open_trades": db.scalar(select(func.count()).select_from(PaperTrade).where(
            PaperTrade.status == TradeStatus.OPEN, PaperTrade.source.in_(src))),
        "bars": db.scalar(select(func.count()).select_from(MarketPrice)),
    }
    return {"feed": feed.status_dict(), "counts": counts, "data_mode": mode, "real_orders": False}


@router.post("/feed/{action}")
def feed_action(action: str, request: Request) -> dict[str, Any]:
    feed = _feed(request)
    if action == "pause":
        feed.set_paused(True)
    elif action == "resume":
        feed.set_paused(False)
    elif action == "step":
        feed.tick(force=True)
    else:
        raise HTTPException(400, "action must be pause, resume or step")
    return feed.status_dict()


@router.get("/alerts")
def alerts(after_id: int = 0, limit: int = 50, db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    q = select(Alert).where(Alert.id > after_id).order_by(desc(Alert.id)).limit(min(limit, 200))
    return [
        {"id": a.id, "level": a.level, "title": a.title, "body": a.body, "ref_type": a.ref_type, "ref_id": a.ref_id,
         "notify": a.notify, "created_at": a.created_at}
        for a in db.scalars(q)
    ]


# -- settings & watchlist ----------------------------------------------------------------------------
@router.get("/settings")
def get_settings() -> Settings:
    return load_settings()


@router.put("/settings")
def put_settings(body: Settings, request: Request) -> Settings:
    old = load_settings()
    saved = save_settings(body)
    if set(old.watchlist) != set(saved.watchlist):
        _apply_watchlist(request)
    return saved


def _apply_watchlist(request: Request) -> None:
    settings = load_settings()
    with session_scope(write=True) as s:
        ingestion.ensure_instruments(s, settings)
    feed = _feed(request)
    if settings.data_mode == "LIVE":
        feed.request_setup()  # the next poll activates the new LIVE instruments and fetches their history
        return
    with session_scope() as s:
        clock = feed.clock(s)
    if clock is not None:
        threading.Thread(target=feed.seed_missing, args=(clock,), daemon=True).start()


@router.get("/catalog")
def catalog(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    wl = set(load_settings().watchlist)
    rows = db.scalars(select(Instrument).where(Instrument.data_feed == DataSource.SIMULATED).order_by(Instrument.market, Instrument.symbol))
    return [{**_inst_dict(i), "on_watchlist": i.key in wl} for i in rows]


@router.put("/watchlist")
def put_watchlist(body: WatchlistUpdate, request: Request) -> dict[str, Any]:
    unknown = [k for k in body.symbols if spec_for(k) is None]
    if unknown:
        raise HTTPException(400, f"unknown instruments: {unknown}")
    s = load_settings()
    s.watchlist = list(dict.fromkeys(body.symbols))
    save_settings(s)
    _apply_watchlist(request)
    return {"watchlist": s.watchlist}


@router.get("/watchlist")
def watchlist(request: Request, db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    feed = _feed(request)
    clock = feed.now(db)
    settings = load_settings()
    order = {k: n for n, k in enumerate(settings.watchlist)}
    mode_feed = DataSource.LIVE if settings.data_mode == "LIVE" else DataSource.SIMULATED
    insts = [i for i in db.scalars(select(Instrument).where(Instrument.is_active.is_(True), Instrument.data_feed == mode_feed))
             if i.key in order]
    insts.sort(key=lambda i: order.get(i.key, 999))
    out = []
    for i in insts:
        last = ingestion.last_bar(db, i.id)
        daily = load_bars(db, i.id, "1d", limit=2)
        prev_close = None
        if last is not None and len(daily):
            sess = cal.session_for(i.market, cal.local_date(i.market, last.ts))
            last_daily_is_today = sess is not None and _sec(daily["ts"].iloc[-1]) == _sec(sess.open_utc)
            if last_daily_is_today and len(daily) > 1:
                prev_close = float(daily["close"].iloc[-2])
            elif not last_daily_is_today:
                prev_close = float(daily["close"].iloc[-1])
        st = db.scalars(select(MarketState).where(MarketState.instrument_id == i.id, MarketState.timeframe == "5m")
                        .order_by(desc(MarketState.ts)).limit(1)).first()
        ind = db.scalars(select(TechnicalIndicator).where(TechnicalIndicator.instrument_id == i.id, TechnicalIndicator.timeframe == "5m")
                         .order_by(desc(TechnicalIndicator.ts)).limit(1)).first()
        active = db.scalar(select(func.count()).select_from(Signal).where(Signal.instrument_id == i.id, Signal.status == SignalStatus.ACTIVE))
        open_t = db.scalar(select(func.count()).select_from(PaperTrade).where(PaperTrade.instrument_id == i.id, PaperTrade.status == TradeStatus.OPEN))
        price = last.close if last else None
        out.append({
            **_inst_dict(i), "price": price, "last_bar_ts": last.ts if last else None, "prev_close": prev_close,
            "change": (price - prev_close) if price is not None and prev_close else None,
            "change_pct": ((price / prev_close - 1) * 100) if price is not None and prev_close else None,
            "trend_state": st.trend_state if st else None, "trend_score": st.trend_score if st else None,
            "momentum": st.momentum if st else None, "volatility": st.volatility if st else None,
            "rsi": ind.rsi14 if ind else None, "active_signals": active, "open_trades": open_t,
            "market_open": bool(clock and cal.session_containing(i.market, clock - pd.Timedelta(minutes=5))),
            "seeding": last is None,
        })
    return out


# -- instruments, charts, analysis ---------------------------------------------------------------------
@router.get("/instruments")
def instruments(feed: str | None = None, db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    q = select(Instrument).order_by(Instrument.data_feed, Instrument.market, Instrument.symbol)
    if feed:
        q = q.where(Instrument.data_feed == feed)
    out = []
    for i in db.scalars(q):
        n = db.scalar(select(func.count()).select_from(MarketPrice).where(MarketPrice.instrument_id == i.id))
        out.append({**_inst_dict(i), "bars": n})
    return out


@router.get("/instruments/{inst_id}/chart")
def chart(inst_id: int, timeframe: str = "5m", limit: int = 600, db: Session = Depends(get_db)) -> dict[str, Any]:
    if timeframe not in TIMEFRAMES:
        raise HTTPException(400, f"timeframe must be one of {TIMEFRAMES}")
    inst = _get_inst(db, inst_id)
    limit = max(50, min(limit, 5000))
    warm = 300
    bars = load_bars(db, inst.id, timeframe, limit=limit + warm)
    if bars.empty:
        return {"instrument": _inst_dict(inst), "timeframe": timeframe, "bars": [], "overlays": {}, "patterns": [], "markers": []}
    frame, pats = analyze_frame(bars, inst.market, timeframe)
    start = max(0, len(frame) - limit)
    view = frame.iloc[start:]
    times = [_sec(t) for t in view["ts"]]

    def series(col: str) -> list[dict[str, Any]]:
        return [{"time": t, "value": round(float(v), 4)} for t, v in zip(times, view[col], strict=True) if pd.notna(v)]

    overlays = {k: series(k) for k in ("ema20", "ema50", "ema200", "bb_upper", "bb_lower")}
    if timeframe != "1d":
        overlays["vwap"] = series("vwap")
    sub = {k: series(k) for k in ("rsi14", "macd", "macd_signal", "macd_hist")}
    hi, lo_, cl = (frame[k].to_numpy(float) for k in ("high", "low", "close"))
    patterns = [
        {"time": _sec(frame["ts"].iat[int(p.pos)]), "name": p.pattern_name, "direction": p.direction,
         "strength": p.strength_score,
         "confirmed": confirmation(str(p.direction), hi[int(p.pos)], lo_[int(p.pos)], cl[int(p.pos) + 1])
         if int(p.pos) + 1 < len(frame) else None}
        for p in pats.itertuples() if int(p.pos) >= start
    ]
    first_ts = view["ts"].iat[0].to_pydatetime()
    sigs = db.scalars(select(Signal).where(Signal.instrument_id == inst.id, Signal.timeframe == timeframe, Signal.ts >= first_ts)
                      .order_by(Signal.ts)).all()
    trades = db.scalars(select(PaperTrade).where(PaperTrade.instrument_id == inst.id, PaperTrade.entry_time >= first_ts)).all()
    return {
        "instrument": _inst_dict(inst), "timeframe": timeframe,
        "bars": [
            {"time": t, "open": r.open, "high": r.high, "low": r.low, "close": r.close, "volume": r.volume}
            for t, r in zip(times, view.itertuples(), strict=True)
        ],
        "overlays": overlays, "oscillators": sub, "patterns": patterns,
        "signals": [{"id": s.id, "time": _sec(s.ts), "direction": s.direction, "status": s.status,
                     "entry": float(s.entry_price), "stop": float(s.stop_loss), "target": _num(s.target_price)} for s in sigs],
        "trades": [{"id": t.id, "direction": t.direction, "status": t.status, "entry_time": _sec(t.entry_time),
                    "entry": float(t.entry_price), "exit_time": _sec(t.exit_time) if t.exit_time else None,
                    "exit": _num(t.exit_price), "stop": float(t.stop_loss), "target": _num(t.target)} for t in trades],
    }


@router.get("/instruments/{inst_id}/analysis")
def analysis(inst_id: int, timeframe: str = "5m", db: Session = Depends(get_db)) -> dict[str, Any]:
    inst = _get_inst(db, inst_id)
    ind = db.scalars(select(TechnicalIndicator).where(TechnicalIndicator.instrument_id == inst.id, TechnicalIndicator.timeframe == timeframe)
                     .order_by(desc(TechnicalIndicator.ts)).limit(1)).first()
    st = db.scalars(select(MarketState).where(MarketState.instrument_id == inst.id, MarketState.timeframe == timeframe)
                    .order_by(desc(MarketState.ts)).limit(1)).first()
    pats = db.scalars(select(CandlestickPattern).where(CandlestickPattern.instrument_id == inst.id, CandlestickPattern.timeframe == timeframe)
                      .order_by(desc(CandlestickPattern.ts)).limit(12)).all()
    htf = htf_trend(db, inst.id, inst.market, st.ts) if st else (None, None)
    ind_d = None
    if ind:
        ind_d = {c.name: getattr(ind, c.name) for c in TechnicalIndicator.__table__.columns if c.name not in ("id", "instrument_id")}
    return {
        "instrument": _inst_dict(inst), "timeframe": timeframe, "indicators": ind_d,
        "state": None if st is None else {
            "ts": st.ts, "trend_state": st.trend_state, "trend_score": st.trend_score, "momentum": st.momentum,
            "momentum_score": st.momentum_score, "volatility": st.volatility, "volatility_pct": st.volatility_pct,
        },
        "daily_trend": {"state": htf[0], "score": htf[1]},
        "patterns": [{"ts": p.ts, "name": p.pattern_name, "direction": p.direction, "strength": p.strength_score,
                      "confirmed": p.confirmed} for p in pats],
    }


@router.get("/instruments/{inst_id}/options")
def options_chain(inst_id: int, expiry: date | None = None, db: Session = Depends(get_db)) -> dict[str, Any]:
    inst = _get_inst(db, inst_id)
    chain = latest_chain(db, inst.id, expiry)
    if chain is None:
        raise HTTPException(404, "no option chain yet for this instrument")
    return {"instrument": _inst_dict(inst), **chain}


# -- signals -----------------------------------------------------------------------------------------
def _signal_dict(s: Signal) -> dict[str, Any]:
    return {
        "id": s.id, "instrument_id": s.instrument_id, "symbol": s.instrument.symbol, "key": s.instrument.key,
        "market": s.instrument.market, "currency": s.instrument.currency, "strategy_id": s.strategy_id,
        "strategy_version": s.strategy_version, "timeframe": s.timeframe, "ts": s.ts, "direction": s.direction,
        "entry_price": float(s.entry_price), "stop_loss": float(s.stop_loss), "target_price": _num(s.target_price),
        "suggested_qty": s.suggested_qty, "risk_amount": float(s.risk_amount), "score": s.score,
        "score_breakdown": s.score_breakdown, "explanation": s.explanation, "options_idea": s.options_idea,
        "status": s.status, "status_reason": s.status_reason, "valid_until": s.valid_until, "source": s.source,
        "acknowledged": s.acknowledged, "updated_at": s.updated_at, "proven": s.proven,
        "exit_rules": ExitPolicy.from_dict(s.exit_policy).describe(), "vehicle": s.vehicle, "vehicles": s.vehicles,
    }


def _sources(data: str | None) -> list[str] | None:
    """`data`: "simulated" or "real" (fetched or imported); None for both."""
    if data is None:
        return None
    if data not in ("simulated", "real"):
        raise HTTPException(400, "data must be simulated or real")
    return sorted(REAL_FEEDS) if data == "real" else [DataSource.SIMULATED]


@router.get("/signals")
def list_signals(status: str | None = None, instrument_id: int | None = None, limit: int = 100, data: str | None = None,
                 db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    q = select(Signal).order_by(desc(Signal.ts), desc(Signal.id)).limit(min(limit, 500))
    if (src := _sources(data)) is not None:
        q = q.where(Signal.source.in_(src))
    if status:
        q = q.where(Signal.status.in_(status.split(",")))
    if instrument_id:
        q = q.where(Signal.instrument_id == instrument_id)
    return [_signal_dict(s) for s in db.scalars(q)]


@router.get("/signals/{sig_id}")
def get_signal(sig_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    s = db.get(Signal, sig_id)
    if s is None:
        raise HTTPException(404, "signal not found")
    events = db.scalars(select(TradeEvent).where(TradeEvent.signal_id == sig_id).order_by(TradeEvent.id)).all()
    return {**_signal_dict(s), "events": [{"ts": e.ts, "type": e.event_type, "message": e.message} for e in events]}


@router.post("/signals/{sig_id}/paper-trade")
def paper_trade_signal(sig_id: int) -> dict[str, Any]:
    with session_scope(write=True) as db:
        s = db.get(Signal, sig_id)
        if s is None:
            raise HTTPException(404, "signal not found")
        try:
            order = paper.place_order_from_signal(db, s, load_settings(), note="user")
        except paper.PaperError as e:
            raise HTTPException(409, str(e)) from e
        s.acknowledged = True
        return {"order_id": order.id, "status": order.status, "quantity": order.quantity,
                "note": "Paper order fills at the next bar's open. No real order is ever sent."}


@router.post("/signals/{sig_id}/cancel")
def cancel_signal(sig_id: int, body: SignalAction | None = None) -> dict[str, Any]:
    with session_scope(write=True) as db:
        s = db.get(Signal, sig_id)
        if s is None:
            raise HTTPException(404, "signal not found")
        if s.status != SignalStatus.ACTIVE:
            raise HTTPException(409, f"signal is {s.status}")
        set_signal_status(db, s, SignalStatus.CANCELED, (body.reason if body and body.reason else "canceled by user"), s.updated_at)
        return _signal_dict(s)


@router.post("/signals/{sig_id}/acknowledge")
def ack_signal(sig_id: int) -> dict[str, Any]:
    with session_scope(write=True) as db:
        s = db.get(Signal, sig_id)
        if s is None:
            raise HTTPException(404, "signal not found")
        s.acknowledged = True
        return _signal_dict(s)


# -- paper trades ------------------------------------------------------------------------------------
def _trade_dict(t: PaperTrade, last_price: float | None = None) -> dict[str, Any]:
    d = {
        "id": t.id, "signal_id": t.signal_id, "instrument_id": t.instrument_id, "symbol": t.instrument.symbol,
        "market": t.instrument.market, "strategy_id": t.strategy_id, "direction": t.direction, "status": t.status,
        "entry_time": t.entry_time, "exit_time": t.exit_time, "entry_price": float(t.entry_price),
        "exit_price": _num(t.exit_price), "quantity": t.quantity, "stop_loss": float(t.stop_loss),
        "target": _num(t.target), "initial_stop": _num(t.initial_stop), "timeframe": t.timeframe,
        "exit_rules": ExitPolicy.from_dict(t.exit_policy).describe(), "bars_held": t.bars_held,
        "pending_exit": t.pending_exit, "gross_pnl": _num(t.gross_pnl), "fees": float(t.fees), "net_pnl": _num(t.net_pnl),
        "exit_reason": t.exit_reason, "currency": t.currency, "source": t.source, "vehicle": t.vehicle,
    }
    if t.status == TradeStatus.OPEN and last_price is not None:
        sign = 1 if t.direction == "LONG" else -1
        d["last_price"] = last_price
        d["unrealized_pnl"] = round(sign * (last_price - float(t.entry_price)) * t.quantity, 2)
    return d


@router.get("/trades")
def list_trades(status: str | None = None, limit: int = 200, data: str | None = None,
                db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    q = select(PaperTrade).order_by(desc(PaperTrade.entry_time), desc(PaperTrade.id)).limit(min(limit, 1000))
    if (src := _sources(data)) is not None:
        q = q.where(PaperTrade.source.in_(src))
    if status:
        q = q.where(PaperTrade.status == status)
    out = []
    for t in db.scalars(q):
        last = ingestion.last_bar(db, t.instrument_id) if t.status == TradeStatus.OPEN else None
        out.append(_trade_dict(t, last.close if last else None))
    return out


@router.get("/trades/{trade_id}/events")
def trade_events(trade_id: int, db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    t = db.get(PaperTrade, trade_id)
    if t is None:
        raise HTTPException(404, "trade not found")
    q = select(TradeEvent).where((TradeEvent.trade_id == trade_id) | ((TradeEvent.signal_id == t.signal_id) & (TradeEvent.signal_id.is_not(None))))
    return [{"ts": e.ts, "type": e.event_type, "message": e.message} for e in db.scalars(q.order_by(TradeEvent.id))]


@router.post("/trades/{trade_id}/close")
def close_trade(trade_id: int) -> dict[str, Any]:
    settings = load_settings()
    with session_scope(write=True) as db:
        t = db.get(PaperTrade, trade_id)
        if t is None:
            raise HTTPException(404, "trade not found")
        if t.status != TradeStatus.OPEN:
            raise HTTPException(409, "trade already closed")
        last = ingestion.last_bar(db, t.instrument_id)
        if last is None:
            raise HTTPException(409, "no price available")
        inst = db.get(Instrument, t.instrument_id)
        assert inst is not None
        price = market_exit(t.direction, last.close, settings.fees.slippage_bps)
        paper.close_trade(db, inst, t, price, "MANUAL", last.ts, settings)
        return _trade_dict(t)


# -- strategies --------------------------------------------------------------------------------------
@router.get("/strategies")
def strategies(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    out = []
    for r in db.scalars(select(StrategyRow).order_by(StrategyRow.id)):
        code = STRATEGIES.get(r.id)
        counts = dict(db.execute(select(Signal.status, func.count()).where(Signal.strategy_id == r.id).group_by(Signal.status)).all())
        latest = db.scalars(select(ResearchRun).where(ResearchRun.strategy_id == r.id)
                            .order_by(desc(ResearchRun.created_at), desc(ResearchRun.id)).limit(1)).first()
        out.append({
            "id": r.id, "name": r.name, "description": r.description, "parameters": r.parameters_json,
            "defaults": code.default_params if code else {}, "version": r.version, "enabled": r.enabled,
            "style": code.style if code else None, "updated_at": r.updated_at, "signal_counts": counts,
            "timeframes": list(code.timeframes) if code else [], "paper_ready": code.paper_ready if code else False,
            "research_timeframes": list(code.research_timeframes) if code else [],
            "research": _research_brief(latest) if latest else None,
        })
    return out


@router.patch("/strategies/{strategy_id}")
def update_strategy(strategy_id: str, body: StrategyUpdate) -> dict[str, Any]:
    code = STRATEGIES.get(strategy_id)
    if code is None:
        raise HTTPException(404, "strategy not found")
    with session_scope(write=True) as db:
        r = db.get(StrategyRow, strategy_id)
        assert r is not None
        if body.enabled and not code.paper_ready:
            raise HTTPException(400, f"{code.name} is research-only until paper trading supports its exit rules")
        if body.enabled is not None:
            r.enabled = body.enabled
        if body.parameters is not None:
            unknown = set(body.parameters) - set(code.default_params)
            if unknown:
                raise HTTPException(400, f"unknown parameters: {sorted(unknown)}")
            merged = {**r.parameters_json}
            for k, v in body.parameters.items():
                default = code.default_params[k]
                try:
                    merged[k] = type(default)(v) if not isinstance(default, bool) else bool(v)
                except (TypeError, ValueError) as e:
                    raise HTTPException(400, f"bad value for {k}") from e
            if merged != r.parameters_json:
                r.parameters_json = merged
                r.version += 1
        r.updated_at = utcnow()
        return {"id": r.id, "enabled": r.enabled, "version": r.version, "parameters": r.parameters_json}


# -- performance & backtests --------------------------------------------------------------------------
def _perf_dict(p: StrategyPerformance, with_details: bool = False) -> dict[str, Any]:
    d = {
        "id": p.id, "strategy_id": p.strategy_id, "strategy_version": p.strategy_version, "run_type": p.run_type,
        "instrument_id": p.instrument_id, "timeframe": p.timeframe, "currency": p.currency,
        "period_start": p.period_start, "period_end": p.period_end, "total_trades": p.total_trades, "wins": p.wins,
        "losses": p.losses, "win_rate": p.win_rate, "net_pnl": float(p.net_pnl), "profit_factor": p.profit_factor,
        "max_drawdown": float(p.max_drawdown), "max_drawdown_pct": p.max_drawdown_pct, "avg_r": p.avg_r,
        "data_source": p.data_source, "is_tentative": p.is_tentative, "params": p.params, "created_at": p.created_at,
    }
    if with_details:
        d["details"] = p.details
    return d


@router.get("/performance")
def performance(db: Session = Depends(get_db)) -> dict[str, Any]:
    rows = db.scalars(select(StrategyPerformance).order_by(desc(StrategyPerformance.created_at)).limit(100)).all()
    keys = {i.id: i.key for i in db.scalars(select(Instrument))}
    summary = []
    settings = load_settings()
    kinds = [False] + ([True] if settings.data_mode == "LIVE" or db.scalar(
        select(func.count()).select_from(PaperTrade).where(PaperTrade.source.in_(sorted(REAL_FEEDS)))) else [])
    for real in kinds:
        for ccy, equity in (("INR", settings.risk.equity_inr), ("USD", settings.risk.equity_usd)):
            closed = db.scalars(select(PaperTrade).where(
                PaperTrade.currency == ccy, PaperTrade.status == TradeStatus.CLOSED,
                PaperTrade.source.in_(sorted(REAL_FEEDS) if real else [DataSource.SIMULATED]),
            ).order_by(PaperTrade.exit_time)).all()
            eq, curve, wins = equity, [], 0
            for t in closed:
                eq += float(t.net_pnl or 0)
                wins += 1 if (t.net_pnl or 0) > 0 else 0
                assert t.exit_time is not None
                curve.append({"time": _sec(t.exit_time), "value": round(eq, 2)})
            summary.append({
                "currency": ccy, "data": "REAL" if real else "SIMULATED", "starting_equity": equity,
                "equity": round(eq, 2), "closed_trades": len(closed),
                "win_rate": round(wins / len(closed) * 100, 1) if closed else None, "net_pnl": round(eq - equity, 2),
                "equity_curve": curve,
            })
    return {
        "paper": summary,
        "runs": [{**_perf_dict(p), "instrument": keys.get(p.instrument_id) if p.instrument_id else None} for p in rows],
    }


@router.get("/performance/{perf_id}")
def performance_detail(perf_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    p = db.get(StrategyPerformance, perf_id)
    if p is None:
        raise HTTPException(404, "not found")
    return _perf_dict(p, with_details=True)


# -- research ----------------------------------------------------------------------------------------
def _research_brief(r: ResearchRun) -> dict[str, Any]:
    oos = r.summary.get("oos", {})
    return {"id": r.id, "strategy_id": r.strategy_id, "strategy_version": r.strategy_version, "timeframe": r.timeframe,
            "verdict": r.verdict, "params": r.params, "created_at": r.created_at,
            "gates_passed": sum(1 for g in r.summary.get("gates", []) if g.get("passed")),
            "gates_total": len(r.summary.get("gates", [])),
            "oos_trades": oos.get("trades"), "oos_avg_r": oos.get("avg_r"), "oos_profit_factor": oos.get("profit_factor"),
            "oos_sharpe": oos.get("sharpe"), "instruments": r.summary.get("instruments")}


@router.post("/research")
def research_start(body: ResearchRequest) -> dict[str, Any]:
    """Run a strategy study on all real data in the background (minutes for hourly data)."""
    try:
        started = study.RESEARCH.start(body.strategy_id, body.timeframe)
    except KeyError as e:
        raise HTTPException(404, "strategy not found") from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if not started:
        raise HTTPException(409, "a study is already running")
    return study.RESEARCH.status_dict()


@router.get("/research/status")
def research_status() -> dict[str, Any]:
    return study.RESEARCH.status_dict()


@router.get("/research/runs")
def research_runs(strategy_id: str | None = None, limit: int = 50, db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    q = select(ResearchRun).order_by(desc(ResearchRun.created_at), desc(ResearchRun.id)).limit(min(limit, 200))
    if strategy_id:
        q = q.where(ResearchRun.strategy_id == strategy_id)
    return [_research_brief(r) for r in db.scalars(q)]


@router.get("/research/runs/{run_id}")
def research_run(run_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    r = db.get(ResearchRun, run_id)
    if r is None:
        raise HTTPException(404, "research run not found")
    return {**_research_brief(r), "report": r.report}


@router.post("/backtests")
def backtest(body: BacktestRequest) -> dict[str, Any]:
    if body.timeframe not in TIMEFRAMES:
        raise HTTPException(400, f"timeframe must be one of {TIMEFRAMES}")
    with session_scope(write=True) as db:
        try:
            return run_backtest(db, body.strategy_id, body.instrument_id, body.timeframe, load_settings(), body.params)
        except (KeyError, ValueError) as e:
            raise HTTPException(400, str(e)) from e


# -- historical imports ------------------------------------------------------------------------------
def _analyze_imported(db: Session, inst: Instrument) -> None:
    for tf in ("5m", "1d"):
        if db.scalar(select(func.count()).select_from(MarketPrice).where(MarketPrice.instrument_id == inst.id, MarketPrice.timeframe == tf)):
            pipeline.analyze_and_store(db, inst, tf, full=True)


@router.post("/import/csv")
async def import_csv(
    file: UploadFile = File(...), symbol: str = Form(...), exchange: str = Form("NSE"), timeframe: str = Form("1d"),
) -> dict[str, Any]:
    if timeframe not in ("5m", "1d"):
        raise HTTPException(400, "timeframe must be 5m or 1d")
    content = await file.read()
    market = "IN" if exchange.upper() in ("NSE", "BSE") else "US"
    try:
        frame = ingestion.parse_ohlcv_csv(content, str(cal.SESSIONS[market][0]))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    with session_scope(write=True) as db:
        inst = ingestion.historical_instrument(db, symbol.upper(), exchange.upper())
        run = ingestion.import_frame(db, inst, frame, timeframe, "csv", "CSV")
        _analyze_imported(db, inst)
        return {"instrument": _inst_dict(inst), "rows_received": run.rows_received, "rows_inserted": run.rows_inserted}


# -- real market data (Yahoo) ------------------------------------------------------------------------
@router.post("/data/sync")
def data_sync(body: DataSyncRequest) -> dict[str, Any]:
    """Fetch or update real history for the watchlist (or the given instruments) in the background."""
    bad = [tf for tf in body.timeframes if tf not in market_data.SYNC_TIMEFRAMES]
    if bad or not body.timeframes:
        raise HTTPException(400, f"timeframes must be among {market_data.SYNC_TIMEFRAMES}")
    unknown = [k for k in body.keys or [] if spec_for(k) is None]
    if unknown:
        raise HTTPException(400, f"unknown instruments: {unknown}")
    if not market_data.SYNC.start(body.keys, body.timeframes, body.full):
        raise HTTPException(409, "a sync is already running")
    return market_data.SYNC.status_dict()


@router.get("/data/sync")
def data_sync_status() -> dict[str, Any]:
    return market_data.SYNC.status_dict()


@router.get("/data/quality")
def data_quality(feed: str = DataSource.LIVE, db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    """Coverage and integrity per instrument and timeframe (bars, range, gaps, staleness, volume)."""
    return market_data.quality_overview(db, feed)


@router.get("/ingestion-runs")
def ingestion_runs(limit: int = 50, db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    q = select(IngestionRun).order_by(desc(IngestionRun.id)).limit(min(limit, 500))
    return [
        {"id": r.id, "provider": r.provider, "source": r.source, "kind": r.kind, "instrument_id": r.instrument_id,
         "timeframe": r.timeframe, "started_at": r.started_at, "finished_at": r.finished_at, "status": r.status,
         "rows_received": r.rows_received, "rows_inserted": r.rows_inserted, "error": r.error}
        for r in db.scalars(q)
    ]



# -- broker data (Zerodha Kite Connect, read-only) -----------------------------------------------------
# Credentials go to the macOS Keychain and are never returned by any endpoint.
@router.get("/broker/zerodha")
def zerodha_status() -> dict[str, Any]:
    return broker.status()


@router.put("/broker/zerodha/credentials")
def zerodha_credentials(body: ZerodhaCredentials) -> dict[str, Any]:
    try:
        broker.set_credentials(body.api_key.strip(), body.api_secret.strip())
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return broker.status()


@router.delete("/broker/zerodha")
def zerodha_remove() -> dict[str, Any]:
    broker.clear()
    return broker.status()


@router.post("/broker/zerodha/login")
def zerodha_login(body: ZerodhaLogin) -> dict[str, Any]:
    try:
        url = broker.start_login()
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if body.open_browser:
        webbrowser.open(url)  # Zerodha's own login page, in the user's browser
    return {"login_url": url}


def _page(title: str, text: str, ok: bool) -> HTMLResponse:
    color = "#22b59a" if ok else "#ef5b5b"
    return HTMLResponse(
        f"<!doctype html><meta charset=utf-8><title>{html.escape(title)}</title>"
        "<body style='font:15px -apple-system,sans-serif;background:#0a0d12;color:#dfe6ee;padding:48px'>"
        f"<h2 style='color:{color}'>{html.escape(title)}</h2><p>{html.escape(text)}</p>"
        "<p style='color:#8592a3'>You can close this tab and return to Trade Intelligence AI.</p></body>",
        status_code=200 if ok else 400,
    )


@router.get("/broker/zerodha/callback", response_class=HTMLResponse)
def zerodha_callback(request_token: str = "", status: str = "", state: str | None = None) -> HTMLResponse:
    """Kite redirects here after the user logs in on Zerodha's site."""
    if status != "success" or not request_token:
        return _page("Zerodha login not completed", "Zerodha did not confirm the login. Try again from Settings.", False)
    try:
        user = broker.complete_login(request_token, state)
    except (ValueError, KiteError) as e:
        return _page("Zerodha login failed", str(e), False)
    return _page("Logged in to Zerodha", f"Account {user}: NSE data will come from Zerodha until 6 AM IST tomorrow.", True)


@router.post("/broker/zerodha/test")
def zerodha_test() -> dict[str, Any]:
    return broker.test_connection()
