import { useEffect, useRef } from "react";
import {
  CandlestickSeries,
  HistogramSeries,
  LineSeries,
  LineStyle,
  createChart,
  createSeriesMarkers,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import type { ChartData } from "../api";
import { marketTime } from "../format";

export interface Overlays {
  ema: boolean;
  vwap: boolean;
  bb: boolean;
  patterns: boolean;
}

const C = {
  up: "#22b59a",
  down: "#ef5b5b",
  grid: "#161d27",
  text: "#8592a3",
  ema20: "#5b9dff",
  ema50: "#e8b04b",
  ema200: "#b07cff",
  vwap: "#e879a6",
  bb: "#3a4656",
  rsi: "#9fb3c8",
};

const ABBR: Record<string, string> = {
  "Bullish Engulfing": "BE", "Bearish Engulfing": "BE", Hammer: "H", "Hanging Man": "HM", "Inverted Hammer": "IH",
  "Shooting Star": "SS", "Morning Star": "MS", "Evening Star": "ES", "Piercing Line": "PL", "Dark Cloud Cover": "DC",
  "Three White Soldiers": "3W", "Three Black Crows": "3B", "Bullish Harami": "Hr", "Bearish Harami": "Hr",
  "Bullish Marubozu": "M", "Bearish Marubozu": "M", Doji: "D",
};

const t = (s: number) => s as UTCTimestamp;

export function PriceChart({ data, overlays, height }: { data: ChartData | null; overlays: Overlays; height?: number }) {
  const host = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const series = useRef<{
    candles: ISeriesApi<"Candlestick">;
    volume: ISeriesApi<"Histogram">;
    lines: Record<string, ISeriesApi<"Line">>;
    rsi: ISeriesApi<"Line">;
    markers: ISeriesMarkersPluginApi<Time>;
    priceLines: IPriceLine[];
  } | null>(null);
  const lastKey = useRef<string>("");
  const tzRef = useRef<string>("UTC");

  // create once
  useEffect(() => {
    if (!host.current) return;
    const c = createChart(host.current, {
      autoSize: true,
      layout: {
        background: { color: "transparent" },
        textColor: C.text,
        fontFamily: 'ui-monospace, "SF Mono", Menlo, monospace',
        fontSize: 11,
        attributionLogo: false,
        panes: { separatorColor: "#1e2631", enableResize: true },
      },
      grid: { vertLines: { color: C.grid }, horzLines: { color: C.grid } },
      rightPriceScale: { borderColor: "#1e2631" },
      timeScale: {
        borderColor: "#1e2631",
        timeVisible: true,
        secondsVisible: false,
        rightOffset: 6,
        tickMarkFormatter: (time: Time, type: number) => {
          const sec = time as number;
          if (type <= 2) {
            const [day, month] = marketTime(sec, tzRef.current).split(" "); // year/month/day tick: "19 Dec"
            return `${day} ${month}`;
          }
          return marketTime(sec, tzRef.current, false); // intraday tick: "09:15" (exchange time)
        },
      },
      localization: { timeFormatter: (time: Time) => marketTime(time as number, tzRef.current) },
      crosshair: { mode: 0 },
    });
    const candles = c.addSeries(CandlestickSeries, {
      upColor: C.up, downColor: C.down, borderVisible: false, wickUpColor: C.up, wickDownColor: C.down,
    });
    const volume = c.addSeries(HistogramSeries, { priceScaleId: "vol", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false });
    c.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    const line = (color: string, width: 1 | 2 = 1, style: LineStyle = LineStyle.Solid) =>
      c.addSeries(LineSeries, { color, lineWidth: width, lineStyle: style, lastValueVisible: false, priceLineVisible: false, crosshairMarkerVisible: false });
    const lines = {
      ema20: line(C.ema20),
      ema50: line(C.ema50),
      ema200: line(C.ema200),
      vwap: line(C.vwap, 1, LineStyle.Dashed),
      bb_upper: line(C.bb, 1, LineStyle.Dotted),
      bb_lower: line(C.bb, 1, LineStyle.Dotted),
    };
    const rsi = c.addSeries(LineSeries, { color: C.rsi, lineWidth: 1, priceLineVisible: false, lastValueVisible: true }, 1);
    rsi.createPriceLine({ price: 70, color: "#3a4656", lineStyle: LineStyle.Dashed, lineWidth: 1, axisLabelVisible: false });
    rsi.createPriceLine({ price: 30, color: "#3a4656", lineStyle: LineStyle.Dashed, lineWidth: 1, axisLabelVisible: false });
    const panes = c.panes();
    panes[0]?.setStretchFactor(0.78);
    panes[1]?.setStretchFactor(0.22);
    const markers = createSeriesMarkers(candles, []);
    chart.current = c;
    series.current = { candles, volume, lines, rsi, markers, priceLines: [] };
    return () => {
      c.remove();
      chart.current = null;
      series.current = null;
      lastKey.current = "";
    };
  }, []);

  // data updates
  useEffect(() => {
    const c = chart.current;
    const s = series.current;
    if (!c || !s || !data) return;
    tzRef.current = data.instrument.timezone;
    const key = `${data.instrument.id}:${data.timeframe}`;
    const range = key === lastKey.current ? c.timeScale().getVisibleLogicalRange() : null;

    s.candles.setData(data.bars.map((b) => ({ time: t(b.time), open: b.open, high: b.high, low: b.low, close: b.close })));
    s.volume.setData(
      data.bars.map((b) => ({ time: t(b.time), value: b.volume, color: b.close >= b.open ? "rgba(34,181,154,0.28)" : "rgba(239,91,91,0.28)" })),
    );
    const ov = data.overlays;
    const setLine = (k: string, on: boolean) => s.lines[k].setData(on ? (ov[k] ?? []).map((p) => ({ time: t(p.time), value: p.value })) : []);
    setLine("ema20", overlays.ema);
    setLine("ema50", overlays.ema);
    setLine("ema200", overlays.ema);
    setLine("vwap", overlays.vwap);
    setLine("bb_upper", overlays.bb);
    setLine("bb_lower", overlays.bb);
    s.rsi.setData((data.oscillators.rsi14 ?? []).map((p) => ({ time: t(p.time), value: p.value })));

    const ms: SeriesMarker<Time>[] = [];
    if (overlays.patterns) {
      for (const p of data.patterns) {
        // Only confirmed, reasonably strong patterns: unconfirmed candidates are noise on a chart.
        if (p.strength < 60 || p.direction === "NEUTRAL" || !p.confirmed) continue;
        const bull = p.direction === "BULLISH";
        ms.push({
          time: t(p.time), position: bull ? "belowBar" : "aboveBar", shape: "circle", size: 0.5,
          color: bull ? "rgba(34,181,154,0.7)" : "rgba(239,91,91,0.7)", text: ABBR[p.name] ?? "",
        });
      }
    }
    for (const sg of data.signals) {
      const long = sg.direction === "LONG";
      ms.push({
        time: t(sg.time), position: long ? "belowBar" : "aboveBar", shape: long ? "arrowUp" : "arrowDown",
        color: sg.status === "REJECTED" ? "#5b6676" : long ? C.up : C.down, text: `#${sg.id}`, size: 1.2,
      });
    }
    for (const tr of data.trades) {
      ms.push({ time: t(tr.entry_time), position: "inBar", shape: "square", color: C.ema20, size: 0.6 });
      if (tr.exit_time) ms.push({ time: t(tr.exit_time), position: "inBar", shape: "square", color: "#dfe6ee", size: 0.6 });
    }
    ms.sort((a, b) => (a.time as number) - (b.time as number));
    s.markers.setMarkers(ms);

    for (const pl of s.priceLines) s.candles.removePriceLine(pl);
    s.priceLines = [];
    const addPL = (price: number, color: string, title: string) =>
      s.priceLines.push(s.candles.createPriceLine({ price, color, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title }));
    for (const tr of data.trades.filter((x) => x.status === "OPEN")) {
      addPL(tr.entry, C.ema20, "entry");
      addPL(tr.stop, C.down, "SL");
      if (tr.target !== null) addPL(tr.target, C.up, "TGT");
    }
    for (const sg of data.signals.filter((x) => x.status === "ACTIVE")) {
      addPL(sg.stop, C.down, `#${sg.id} SL`);
      if (sg.target !== null) addPL(sg.target, C.up, `#${sg.id} TGT`);
    }

    if (range) {
      c.timeScale().setVisibleLogicalRange(range);
    } else {
      const n = data.bars.length;
      c.timeScale().setVisibleLogicalRange({ from: Math.max(0, n - 160), to: n + 6 });
    }
    lastKey.current = key;
  }, [data, overlays]);

  return <div ref={host} style={{ position: "absolute", inset: 0, height }} />;
}
