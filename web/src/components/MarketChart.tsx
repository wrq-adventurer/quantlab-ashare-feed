import { useEffect, useMemo, useRef, useState } from "react";
import {
  ColorType,
  CrosshairMode,
  LineStyle,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type LogicalRange,
  type SeriesMarker,
  type Time,
} from "lightweight-charts";
import type { BarPoint, ChartMarker, EquityPoint, IndicatorSeries } from "../types";

interface MarketChartProps {
  bars: BarPoint[];
  currency: string;
  isIntraday?: boolean;
  indicator?: IndicatorSeries | null;
  markers?: ChartMarker[];
  equity?: EquityPoint[];
  indexCode?: string | null;
  cursorIdx?: number | null;
  height?: number;
  onSelectBar?: (idx: number) => void;
}

const LINE_COLORS = ["#38bdf8", "#f59e0b", "#a78bfa", "#34d399", "#fb7185"];

function baseChartOptions(height: number, isIntraday: boolean) {
  return {
    height,
    layout: {
      background: { type: ColorType.Solid, color: "#0b1018" },
      textColor: "#8b9cb3",
      fontFamily: '"JetBrains Mono", "Cascadia Mono", Consolas, monospace',
      fontSize: 11,
    },
    grid: {
      vertLines: { color: "rgba(30, 41, 59, 0.55)" },
      horzLines: { color: "rgba(30, 41, 59, 0.55)" },
    },
    crosshair: {
      mode: CrosshairMode.Normal,
      vertLine: { color: "#475569", labelBackgroundColor: "#1e293b" },
      horzLine: { color: "#475569", labelBackgroundColor: "#1e293b" },
    },
    rightPriceScale: {
      borderColor: "#1e293b",
      scaleMargins: { top: 0.1, bottom: 0.22 },
    },
    timeScale: {
      borderColor: "#1e293b",
      timeVisible: isIntraday,
      secondsVisible: false,
      rightOffset: 4,
    },
  };
}

export function MarketChart({
  bars,
  currency,
  isIntraday = false,
  indicator = null,
  markers = [],
  equity,
  indexCode = null,
  cursorIdx = null,
  height = 380,
  onSelectBar,
}: MarketChartProps) {
  const priceHostRef = useRef<HTMLDivElement | null>(null);
  const indHostRef = useRef<HTMLDivElement | null>(null);
  const eqHostRef = useRef<HTMLDivElement | null>(null);
  const priceChartRef = useRef<IChartApi | null>(null);
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const [showDrawdown, setShowDrawdown] = useState(false);

  const hasSubIndicator = Boolean(indicator && !indicator.overlay && indicator.lines.length > 0);
  const hasEquity = Boolean(equity && equity.length > 0);

  const timeToIdx = useMemo(() => {
    const map = new Map<string | number, number>();
    for (const b of bars) {
      map.set(b.time, b.idx);
    }
    return map;
  }, [bars]);

  const activeBar = useMemo(() => {
    if (!bars.length) return null;
    if (hoverIdx !== null && bars[hoverIdx]) return bars[hoverIdx];
    if (cursorIdx !== null && bars[cursorIdx]) return bars[cursorIdx];
    return bars[bars.length - 1];
  }, [bars, hoverIdx, cursorIdx]);

  const activeEq = useMemo(() => {
    if (!equity?.length || !activeBar) return null;
    return equity[activeBar.idx] ?? equity[equity.length - 1];
  }, [equity, activeBar]);

  useEffect(() => {
    const priceHost = priceHostRef.current;
    if (!priceHost || !bars.length) return;

    const charts: IChartApi[] = [];
    const priceChart = createChart(priceHost, {
      ...baseChartOptions(height, isIntraday),
      width: priceHost.clientWidth,
    });
    priceChartRef.current = priceChart;
    charts.push(priceChart);

    const candleSeries = priceChart.addCandlestickSeries({
      upColor: "#10b981",
      downColor: "#f43f5e",
      wickUpColor: "#10b981",
      wickDownColor: "#f43f5e",
      borderVisible: false,
    });

    candleSeries.setData(
      bars.map((b) => ({
        time: b.time as Time,
        open: b.open,
        high: b.high,
        low: b.low,
        close: b.close,
      })),
    );

    const volSeries = priceChart.addHistogramSeries({
      priceFormat: { type: "volume" },
      priceScaleId: "vol",
      lastValueVisible: false,
      priceLineVisible: false,
    });
    priceChart.priceScale("vol").applyOptions({
      scaleMargins: { top: 0.82, bottom: 0 },
    });
    volSeries.setData(
      bars.map((b) => ({
        time: b.time as Time,
        value: b.volume,
        color: b.close >= b.open ? "rgba(16, 185, 129, 0.24)" : "rgba(244, 63, 94, 0.24)",
      })),
    );

    if (markers.length) {
      const sortedMarkers: SeriesMarker<Time>[] = [...markers]
        .sort((a, b) => a.idx - b.idx)
        .map((m) => ({
          time: m.time as Time,
          position: m.position,
          shape: m.shape,
          color: m.color,
          text: m.text,
        }));
      candleSeries.setMarkers(sortedMarkers);
    }

    if (indicator && indicator.overlay) {
      indicator.lines.forEach((line, idx) => {
        if (!line.points.length) return;
        const series = priceChart.addLineSeries({
          color: LINE_COLORS[idx % LINE_COLORS.length],
          lineWidth: 2,
          priceLineVisible: false,
          lastValueVisible: true,
          title: line.label,
        });
        series.setData(line.points.map((p) => ({ time: p.time as Time, value: p.value })));
      });
    }

    // Optional synchronized oscillator sub-pane
    if (hasSubIndicator && indHostRef.current && indicator) {
      const indChart = createChart(indHostRef.current, {
        ...baseChartOptions(138, isIntraday),
        width: indHostRef.current.clientWidth,
        rightPriceScale: { borderColor: "#1e293b", scaleMargins: { top: 0.14, bottom: 0.12 } },
      });
      charts.push(indChart);
      indicator.lines.forEach((line, idx) => {
        if (!line.points.length) return;
        if (line.kind === "histogram") {
          const hs = indChart.addHistogramSeries({
            priceLineVisible: false,
            lastValueVisible: false,
            title: line.label,
          });
          hs.setData(
            line.points.map((p) => ({
              time: p.time as Time,
              value: p.value,
              color: p.value >= 0 ? "rgba(16, 185, 129, 0.55)" : "rgba(244, 63, 94, 0.55)",
            })),
          );
        } else {
          const ls = indChart.addLineSeries({
            color: LINE_COLORS[idx % LINE_COLORS.length],
            lineWidth: 2,
            priceLineVisible: false,
            lastValueVisible: true,
            title: line.label,
          });
          ls.setData(line.points.map((p) => ({ time: p.time as Time, value: p.value })));
        }
      });
    }

    // Optional synchronized equity / drawdown comparison pane
    if (hasEquity && eqHostRef.current && equity) {
      const eqChart = createChart(eqHostRef.current, {
        ...baseChartOptions(176, isIntraday),
        width: eqHostRef.current.clientWidth,
        rightPriceScale: { borderColor: "#1e293b", scaleMargins: { top: 0.12, bottom: 0.1 } },
      });
      charts.push(eqChart);

      if (showDrawdown) {
        const ddSeries = eqChart.addAreaSeries({
          lineColor: "#f43f5e",
          topColor: "rgba(244, 63, 94, 0.04)",
          bottomColor: "rgba(244, 63, 94, 0.32)",
          lineWidth: 2,
          priceLineVisible: false,
          title: "动态回撤%",
        });
        ddSeries.setData(equity.map((e) => ({ time: e.time as Time, value: e.drawdown_pct })));
      } else {
        const stratSeries = eqChart.addAreaSeries({
          lineColor: "#10b981",
          topColor: "rgba(16, 185, 129, 0.22)",
          bottomColor: "rgba(16, 185, 129, 0.01)",
          lineWidth: 2,
          priceLineVisible: false,
          title: "策略收益%",
        });
        stratSeries.setData(equity.map((e) => ({ time: e.time as Time, value: e.return_pct })));

        const bhPts = equity
          .filter((e) => e.benchmark_return_pct !== null)
          .map((e) => ({ time: e.time as Time, value: e.benchmark_return_pct as number }));
        if (bhPts.length) {
          const bhSeries: ISeriesApi<"Line"> = eqChart.addLineSeries({
            color: "#94a3b8",
            lineWidth: 1,
            lineStyle: LineStyle.Dashed,
            priceLineVisible: false,
            title: "买入持有%",
          });
          bhSeries.setData(bhPts);
        }

        const idxPts = equity
          .filter((e) => e.index_return_pct !== null)
          .map((e) => ({ time: e.time as Time, value: e.index_return_pct as number }));
        if (idxPts.length) {
          const idxSeries = eqChart.addLineSeries({
            color: "#f59e0b",
            lineWidth: 1,
            lineStyle: LineStyle.Dotted,
            priceLineVisible: false,
            title: indexCode ? `${indexCode}%` : "指数%",
          });
          idxSeries.setData(idxPts);
        }
      }
    }

    // Synchronize visible logical time range across all panes
    let syncing = false;
    charts.forEach((source) => {
      source.timeScale().subscribeVisibleLogicalRangeChange((range: LogicalRange | null) => {
        if (syncing || !range) return;
        syncing = true;
        charts.forEach((target) => {
          if (target !== source) {
            target.timeScale().setVisibleLogicalRange(range);
          }
        });
        syncing = false;
      });
    });

    priceChart.subscribeCrosshairMove((param) => {
      if (!param.time) {
        setHoverIdx(null);
        return;
      }
      const found = timeToIdx.get(param.time as string | number);
      if (found !== undefined) {
        setHoverIdx(found);
      }
    });

    if (onSelectBar) {
      priceChart.subscribeClick((param) => {
        if (!param.time) return;
        const found = timeToIdx.get(param.time as string | number);
        if (found !== undefined) {
          onSelectBar(found);
        }
      });
    }

    priceChart.timeScale().fitContent();

    const observer = new ResizeObserver(() => {
      const w = priceHost.clientWidth;
      if (w > 0) {
        charts.forEach((c) => c.applyOptions({ width: w }));
      }
    });
    observer.observe(priceHost);

    return () => {
      observer.disconnect();
      charts.forEach((c) => c.remove());
      priceChartRef.current = null;
    };
  }, [bars, height, isIntraday, indicator, markers, equity, indexCode, hasSubIndicator, hasEquity, showDrawdown, timeToIdx, onSelectBar]);

  // Smoothly scroll chart window when playback cursor advances
  useEffect(() => {
    const chart = priceChartRef.current;
    if (!chart || cursorIdx === null || !bars.length) return;
    const span = Math.min(90, bars.length);
    const from = Math.max(0, cursorIdx - Math.floor(span * 0.72));
    const to = Math.min(bars.length + 2, from + span);
    chart.timeScale().setVisibleLogicalRange({ from, to });
  }, [cursorIdx, bars.length]);

  return (
    <div>
      {/* OHLCV + Equity Live HUD */}
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 10,
          padding: "8px 12px",
          background: "#0b1018",
          borderBottom: "1px solid var(--border-subtle)",
          fontSize: 12,
        }}
      >
        {activeBar ? (
          <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 12 }} className="mono">
            <span style={{ color: "var(--text-primary)", fontWeight: 600 }}>{activeBar.label}</span>
            <span className="muted">
              开 <strong style={{ color: "var(--text-primary)" }}>{activeBar.open.toFixed(2)}</strong>
            </span>
            <span className="muted">
              高 <strong className="pos">{activeBar.high.toFixed(2)}</strong>
            </span>
            <span className="muted">
              低 <strong className="neg">{activeBar.low.toFixed(2)}</strong>
            </span>
            <span className="muted">
              收{" "}
              <strong className={activeBar.close >= activeBar.open ? "pos" : "neg"}>
                {activeBar.close.toFixed(2)} {currency}
              </strong>
            </span>
            <span className="muted">
              量 <strong style={{ color: "var(--text-secondary)" }}>{activeBar.volume.toLocaleString()}</strong>
            </span>
          </div>
        ) : (
          <span className="muted">暂无 K 线数据</span>
        )}

        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          {indicator && (
            <span className="badge badge-sky mono">
              {indicator.name}({indicator.params.join(",")})
            </span>
          )}
          {hasEquity && (
            <div className="segmented">
              <button type="button" className={!showDrawdown ? "active" : ""} onClick={() => setShowDrawdown(false)}>
                累计收益%
              </button>
              <button type="button" className={showDrawdown ? "active" : ""} onClick={() => setShowDrawdown(true)}>
                动态回撤%
              </button>
            </div>
          )}
        </div>
      </div>

      {/* Main K-Line Canvas */}
      <div ref={priceHostRef} style={{ width: "100%", height }} />

      {/* Oscillator Sub-Pane */}
      {hasSubIndicator && indicator && (
        <div style={{ borderTop: "1px solid var(--border-subtle)" }}>
          <div
            style={{
              padding: "4px 12px",
              fontSize: 11,
              color: "var(--text-muted)",
              background: "#0b1018",
              display: "flex",
              alignItems: "center",
              gap: 10,
            }}
          >
            <strong style={{ color: "var(--text-secondary)" }}>
              副图指标 · {indicator.name}
            </strong>
            <span>{indicator.hint}</span>
          </div>
          <div ref={indHostRef} style={{ width: "100%", height: 138 }} />
        </div>
      )}

      {/* Synchronized Equity / Benchmark Pane */}
      {hasEquity && (
        <div style={{ borderTop: "1px solid var(--border-subtle)" }}>
          <div
            style={{
              padding: "5px 12px",
              fontSize: 11.5,
              background: "#0b1018",
              display: "flex",
              flexWrap: "wrap",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 10,
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 14 }} className="mono">
              <span style={{ color: "#10b981" }}>
                ● 策略 {activeEq ? `${activeEq.return_pct >= 0 ? "+" : ""}${activeEq.return_pct.toFixed(2)}%` : "—"}
              </span>
              {activeEq?.benchmark_return_pct !== null && activeEq?.benchmark_return_pct !== undefined && (
                <span style={{ color: "#94a3b8" }}>
                  -- 买入持有 {activeEq.benchmark_return_pct >= 0 ? "+" : ""}
                  {activeEq.benchmark_return_pct.toFixed(2)}%
                </span>
              )}
              {activeEq?.index_return_pct !== null && activeEq?.index_return_pct !== undefined && (
                <span style={{ color: "#f59e0b" }}>
                  ··· {indexCode || "沪深300"} {activeEq.index_return_pct >= 0 ? "+" : ""}
                  {activeEq.index_return_pct.toFixed(2)}%
                </span>
              )}
            </div>
            {activeEq && (
              <div style={{ display: "flex", gap: 12, color: "var(--text-secondary)" }} className="mono">
                <span>权益 {activeEq.equity.toLocaleString()}</span>
                <span>持仓 {activeEq.shares.toLocaleString()} 股</span>
                <span>回撤 {activeEq.drawdown_pct.toFixed(2)}%</span>
              </div>
            )}
          </div>
          <div ref={eqHostRef} style={{ width: "100%", height: 176 }} />
        </div>
      )}
    </div>
  );
}
