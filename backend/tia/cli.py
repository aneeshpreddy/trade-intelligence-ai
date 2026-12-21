"""`tia` command: run the server, migrate, or run a quick backtest from the terminal."""

from __future__ import annotations

import argparse
import json
import logging


def main() -> None:
    ap = argparse.ArgumentParser(prog="tia", description="Trade Intelligence AI backend")
    sub = ap.add_subparsers(dest="cmd", required=True)
    srv = sub.add_parser("serve", help="run the API (127.0.0.1 only)")
    srv.add_argument("--port", type=int, default=8000)
    srv.add_argument("--reload", action="store_true")
    sub.add_parser("migrate", help="apply database migrations")
    bt = sub.add_parser("backtest", help="run a backtest and print the summary")
    bt.add_argument("strategy")
    bt.add_argument("instrument", help="instrument key, e.g. NSE:NIFTY")
    bt.add_argument("--timeframe", default="5m")
    bt.add_argument("--feed", default="SIMULATED", help="SIMULATED, LIVE (real data fetched by `tia sync`) or HISTORICAL")
    sy = sub.add_parser("sync", help="fetch or update real market data from Yahoo")
    sy.add_argument("keys", nargs="*", help="instrument keys (default: the watchlist)")
    sy.add_argument("--timeframes", default="1d,1h,5m")
    sy.add_argument("--full", action="store_true", help="re-fetch whole windows to repair gaps")
    rs = sub.add_parser("research", help="test a strategy on all real data (in-sample / out-of-sample, gates)")
    rs.add_argument("strategy")
    rs.add_argument("--timeframe", default="1d")
    rs.add_argument("--no-save", action="store_true", help="print the report without storing it")
    rs.add_argument("--json", action="store_true", help="print the full report as JSON")
    pt = sub.add_parser("portfolio-test", help="pre-registered test: Trend Following mixed 50/50 with buy & hold")
    pt.add_argument("--out", default=None, help="where to write the JSON report (default: docs/results/ in the repo)")
    qa = sub.add_parser("quality", help="report coverage and gaps of the real market data")
    qa.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if args.cmd == "serve":
        import uvicorn

        uvicorn.run("tia.main:app", host="127.0.0.1", port=args.port, reload=args.reload)
    elif args.cmd == "migrate":
        from tia.migrate import upgrade_head

        upgrade_head()
        print("database is at the latest migration")
    elif args.cmd == "sync":
        from tia.migrate import upgrade_head
        from tia.services.market_data import SYNC

        logging.basicConfig(level=logging.INFO, format="%(message)s")
        upgrade_head()
        st = SYNC.run(args.keys or None, args.timeframes.split(","), full=args.full)
        for r in st.results:
            parts = [f"{tf} +{v.get('new', 0)}" for tf, v in r["timeframes"].items()]
            print(f"{r['instrument']:18} {'  '.join(parts)}")
        print(st.message)
        for e in st.errors:
            print("  problem:", e)
        if st.state != "DONE":
            raise SystemExit(1)
    elif args.cmd == "research":
        from tia.migrate import upgrade_head
        from tia.research.study import run_study, save

        upgrade_head()
        rep = run_study(args.strategy, args.timeframe, progress=lambda m: print("  " + m, flush=True))
        if not args.no_save:
            rep["id"] = save(rep)
        if args.json:
            print(json.dumps(rep, indent=2, default=str))
            return
        print_research(rep)
    elif args.cmd == "portfolio-test":
        from pathlib import Path

        from tia.migrate import upgrade_head
        from tia.research import portfolio

        upgrade_head()
        rep = portfolio.run(progress=lambda m: print("  " + m, flush=True))
        out = Path(args.out) if args.out else Path(__file__).resolve().parents[2] / "docs" / "results" / "trend_companion.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(rep, indent=2, default=str) + "\n")
        print_portfolio(rep)
        print(f"Report written to {out}")
    elif args.cmd == "quality":
        from tia.db import session_scope
        from tia.migrate import upgrade_head
        from tia.services.market_data import quality_overview

        upgrade_head()
        with session_scope() as s:
            rows = quality_overview(s)
        if args.json:
            print(json.dumps(rows, indent=2, default=str))
            return
        if not rows:
            print("No real data yet: run `tia sync`.")
        for r in rows:
            print(f"{r['key']}{'' if r['has_intraday_volume'] else '  (no intraday volume)'}")
            for q in r["timeframes"]:
                rng = f"{q.get('first', '')[:10]} → {q.get('last', '')[:16]}" if q["bars"] else ""
                print(f"  {q['timeframe']:3} {q['bars']:6} bars  {rng}  {q['status']}")
                for issue in q["issues"]:
                    print(f"      {'!' if issue['level'] == 'warn' else '·'} {issue['text']}")
    elif args.cmd == "backtest":
        from sqlalchemy import select

        from tia.config import load_settings
        from tia.db import session_scope
        from tia.migrate import upgrade_head
        from tia.models import Instrument
        from tia.services.backtest import run_backtest

        upgrade_head()
        exch, sym = args.instrument.split(":")
        with session_scope(write=True) as s:
            inst = s.scalars(select(Instrument).where(Instrument.symbol == sym, Instrument.exchange == exch,
                                                      Instrument.data_feed == args.feed)).first()
            if inst is None:
                raise SystemExit(f"no {args.feed} instrument {args.instrument}")
            r = run_backtest(s, args.strategy, inst.id, args.timeframe, load_settings())
            r.pop("trades")
            r.pop("equity_curve")
            print(json.dumps(r, indent=2, default=str))


def print_portfolio(rep: dict) -> None:
    print(f"\n{rep['verdict']}: Trend Following {rep['params']} mixed with buy & hold, {rep['period']['from']} → "
          f"{rep['period']['to']} (out of sample from {rep['split_date']})")
    for g in rep["gates"]:
        print(f"  [{'pass' if g['passed'] else 'FAIL'}] {g['label']}: {g['value']}")
    for mix in [rep["main"], *rep["other_mixes"]]:
        w = mix["hold_weight"]
        for period in ("is", "oos"):
            row = mix[period]
            print(f"  hold {w:.0%} / strategy {1 - w:.0%}, {period:3}: " + "  ".join(
                f"{name} Sharpe {row[name]['sharpe']} maxDD {row[name]['max_drawdown']} total {row[name]['total_return']}"
                for name in ("blend", "buy_hold", "strategy")))
    for market, mix in rep["by_market"].items():
        row = mix["oos"]
        print(f"  {market} only, oos: blend Sharpe {row['blend']['sharpe']} maxDD {row['blend']['max_drawdown']}  "
              f"buy & hold Sharpe {row['buy_hold']['sharpe']} maxDD {row['buy_hold']['max_drawdown']}")
    print(f"  trades: {rep['trades']}  exposure (oos): {rep['exposure_oos']}")


def print_research(rep: dict) -> None:
    def fmt(x: object) -> str:
        return "—" if x is None else (f"{x:.3f}" if isinstance(x, float) else str(x))

    print(f"\n{rep['strategy_name']} on {rep['timeframe']}: {rep['verdict']}")
    print(f"  {rep['instruments']} instruments, {rep['period']['from']} → {rep['period']['to']}, "
          f"out of sample from {rep['split_date']}")
    print(f"  chosen parameters: {rep['params']}  ({rep['exit_policy']})")
    for seg in ("is", "oos"):
        m = rep[seg]
        print(f"  {seg.upper():3} trades {m['trades']:5}  win {fmt(m['win_rate'])}  avg R {fmt(m['avg_r'])}  "
              f"PF {fmt(m['profit_factor'])}  Sharpe {fmt(m['sharpe'])}  max DD {fmt(m['max_drawdown'])}")
    print(f"  buy & hold Sharpe: IS {fmt(rep['buy_hold']['is']['sharpe'])}  OOS {fmt(rep['buy_hold']['oos']['sharpe'])}")
    print(f"  2x costs OOS: avg R {fmt(rep['cost_stress']['avg_r'])}  PF {fmt(rep['cost_stress']['profit_factor'])}")
    for g in rep["gates"]:
        print(f"  [{'pass' if g['passed'] else 'FAIL'}] {g['label']}: {g['value']}")
    for s in rep["skipped"]:
        print("  skipped:", s)


if __name__ == "__main__":
    main()
