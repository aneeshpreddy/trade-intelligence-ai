import { useEffect, useRef } from "react";
import { BaselineSeries, createChart, type IChartApi, type ISeriesApi, type Time, type UTCTimestamp } from "lightweight-charts";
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
