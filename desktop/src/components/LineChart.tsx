import { useEffect, useRef } from "react";
import {
  BaselineSeries,
  createChart,
  createSeriesMarkers,
  LineSeries,
  LineStyle,
  type IChartApi,
  type ISeriesApi,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import type { Point } from "../api";

/** Equity-curve chart: green above the starting value, red below. */
export function EquityChart({ points, base, height = 180 }: { points: Point[]; base: number; height?: number }) {
  const host = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const series = useRef<ISeriesApi<"Baseline"> | null>(null);

  useEffect(() => {
    if (!host.current) return;
    const c = createChart(host.current, {
      autoSize: true,
      layout: { background: { color: "transparent" }, textColor: "#8592a3", fontSize: 10, attributionLogo: false,
                fontFamily: 'ui-monospace, "SF Mono", Menlo, monospace' },
      grid: { vertLines: { visible: false }, horzLines: { color: "#161d27" } },
      rightPriceScale: { borderVisible: false },
      timeScale: { borderVisible: false, timeVisible: true },
      handleScroll: false,
      handleScale: false,
    });
    series.current = c.addSeries(BaselineSeries, {
      baseValue: { type: "price", price: base },
      topLineColor: "#22b59a", topFillColor1: "rgba(34,181,154,0.25)", topFillColor2: "rgba(34,181,154,0.02)",
      bottomLineColor: "#ef5b5b", bottomFillColor1: "rgba(239,91,91,0.02)", bottomFillColor2: "rgba(239,91,91,0.25)",
      lineWidth: 2, priceLineVisible: false,
    });
    chart.current = c;
    return () => c.remove();
  }, [base]);

  useEffect(() => {
    if (!series.current || !chart.current) return;
    // Equal timestamps are not allowed: nudge duplicates forward by a second
    let last = 0;
    const data = points.map((p) => {
      const time = Math.max(p.time, last + 1);
      last = time;
      return { time: time as UTCTimestamp as Time, value: p.value };
    });
    series.current.setData(data);
    chart.current.timeScale().fitContent();
  }, [points]);

  return <div ref={host} style={{ height, position: "relative" }} />;
}

/** Two cumulative-return lines over calendar dates (strategy vs. a benchmark), with a marker at the split. */
export function CompareChart({
  a, b, aLabel, bLabel, marker, height = 220,
}: {
  a: { date: string; value: number }[];
  b: { date: string; value: number }[];
  aLabel: string;
  bLabel: string;
  marker?: { date: string; text: string };
  height?: number;
}) {
  const host = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!host.current) return;
    const c = createChart(host.current, {
      autoSize: true,
      layout: { background: { color: "transparent" }, textColor: "#8592a3", fontSize: 10, attributionLogo: false,
                fontFamily: 'ui-monospace, "SF Mono", Menlo, monospace' },
      grid: { vertLines: { visible: false }, horzLines: { color: "#161d27" } },
      rightPriceScale: { borderVisible: false },
      timeScale: { borderVisible: false },
      localization: { priceFormatter: (v: number) => `${(v * 100).toFixed(0)}%` },
      handleScroll: false,
      handleScale: false,
    });
    const toData = (pts: { date: string; value: number }[]) => {
      const seen = new Set<string>();
      return pts.filter((p) => !seen.has(p.date) && seen.add(p.date)).map((p) => ({ time: p.date as Time, value: p.value }));
    };
    const sa = c.addSeries(LineSeries, { color: "#5b9dff", lineWidth: 2, priceLineVisible: false, title: aLabel });
    const sb = c.addSeries(LineSeries, { color: "#8592a3", lineWidth: 1, lineStyle: LineStyle.Dashed, priceLineVisible: false, title: bLabel });
    const da = toData(a);
    sa.setData(da);
    sb.setData(toData(b));
    if (marker) {
      const at = da.find((p) => (p.time as string) >= marker.date);
      if (at) createSeriesMarkers(sa, [{ time: at.time, position: "aboveBar", color: "#e8b04b", shape: "arrowDown", text: marker.text }]);
    }
    c.timeScale().fitContent();
    return () => c.remove();
  }, [a, b, aLabel, bLabel, marker]);

  return <div ref={host} style={{ height, position: "relative" }} />;
}
