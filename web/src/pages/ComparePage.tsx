import { useEffect, useRef, useState } from "react";
import { ColorType, CrosshairMode, LineStyle, createChart, type Time } from "lightweight-charts";
import { ArrowLeftRight, GitCompare, Sparkles } from "lucide-react";
import { api } from "../api";
import type { CompareResponse, RunSummary } from "../types";

interface ComparePageProps {
  runs: RunSummary[];
  initialLeft: string;
  initialRight: string;
  onNotify: (msg: string, kind?: "ok" | "err") => void;
}

function fmtDelta(v: number | null | undefined, suffix = "%"): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return `${v >= 0 ? "+" : ""}${v.toFixed(2)}${suffix}`;
}

export function ComparePage({ runs, initialLeft, initialRight, onNotify }: ComparePageProps) {
  const [leftKey, setLeftKey] = useState(initialLeft || runs[0]?.key || "");
  const [rightKey, setRightKey] = useState(initialRight || runs[1]?.key || "");
  const [data, setData] = useState<CompareResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const chartHostRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (initialLeft) setLeftKey(initialLeft);
  }, [initialLeft]);

  useEffect(() => {
    if (initialRight) setRightKey(initialRight);
  }, [initialRight]);

  useEffect(() => {
    if (!leftKey && runs.length >= 1) setLeftKey(runs[0].key);
    if (!rightKey && runs.length >= 2) {
      const sameDataset = runs.find((r) => r.key !== (leftKey || runs[0].key) && r.dataset === runs[0].dataset);
      setRightKey(sameDataset?.key || runs[1].key);
    }
  }, [runs, leftKey, rightKey]);

  async function runCompare() {
    if (!leftKey || !rightKey) {
      onNotify("请先选择两条回测记录", "err");
      return;
    }
    setLoading(true);
    setError("");
    try {
      const res = await api.compare(leftKey, rightKey);
      setData(res);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "对比失败";
      setError(msg);
      setData(null);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    const host = chartHostRef.current;
    if (!host || !data) return;
    const chart = createChart(host, {
      width: host.clientWidth,
      height: 310,
      layout: {
        background: { type: ColorType.Solid, color: "#0b1018" },
        textColor: "#8b9cb3",
        fontFamily: '"JetBrains Mono", Consolas, monospace',
        fontSize: 11,
      },
      grid: {
        vertLines: { color: "rgba(30, 41, 59, 0.55)" },
        horzLines: { color: "rgba(30, 41, 59, 0.55)" },
      },
      crosshair: { mode: CrosshairMode.Normal },
      rightPriceScale: { borderColor: "#1e293b" },
      timeScale: { borderColor: "#1e293b", timeVisible: data.left.is_intraday },
    });

    const leftSeries = chart.addLineSeries({
      color: "#10b981",
      lineWidth: 2,
      title: `A · ${data.left.plan.name}`,
    });
    leftSeries.setData(data.left.equity.map((e) => ({ time: e.time as Time, value: e.return_pct })));

    const rightSeries = chart.addLineSeries({
      color: "#38bdf8",
      lineWidth: 2,
      title: `B · ${data.right.plan.name}`,
    });
    rightSeries.setData(data.right.equity.map((e) => ({ time: e.time as Time, value: e.return_pct })));

    const bhPts = data.left.equity
      .filter((e) => e.benchmark_return_pct !== null)
      .map((e) => ({ time: e.time as Time, value: e.benchmark_return_pct as number }));
    if (bhPts.length) {
      const bh = chart.addLineSeries({
        color: "#64748b",
        lineWidth: 1,
        lineStyle: LineStyle.Dashed,
        title: "买入持有%",
      });
      bh.setData(bhPts);
    }

    if (data.first_diff_idx !== null && data.left.equity[data.first_diff_idx]) {
      const t = data.left.equity[data.first_diff_idx].time as Time;
      leftSeries.setMarkers([
        {
          time: t,
          position: "aboveBar",
          shape: "circle",
          color: "#f59e0b",
          text: `首个分歧日 ${data.first_diff_label || ""}`,
        },
      ]);
    }

    chart.timeScale().fitContent();
    const obs = new ResizeObserver(() => {
      if (host.clientWidth > 0) chart.applyOptions({ width: host.clientWidth });
    });
    obs.observe(host);
    return () => {
      obs.disconnect();
      chart.remove();
    };
  }, [data]);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {/* Selector Bar */}
      <div className="panel">
        <div className="panel-header">
          <span className="panel-title">
            <GitCompare size={15} className="pos" />
            A/B 双策略首分歧诊断（严格校验相同标的 · 行情快照 · 复权口径与撮合引擎）
          </span>
        </div>
        <div className="panel-body" style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 10 }}>
          <select
            className="select"
            style={{ flex: 1, minWidth: 240 }}
            value={leftKey}
            onChange={(e) => setLeftKey(e.target.value)}
          >
            <option value="">选择策略 A（翡翠绿曲线）...</option>
            {runs.map((r) => (
              <option key={r.key} value={r.key}>
                [A] {r.market_name}({r.symbol}) · {r.name} · {r.span.period} · {r.return_pct >= 0 ? "+" : ""}
                {r.return_pct}% ({r.created.slice(5, 16)})
              </option>
            ))}
          </select>

          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              setLeftKey(rightKey);
              setRightKey(leftKey);
            }}
            title="交换 A / B"
          >
            <ArrowLeftRight size={14} />
          </button>

          <select
            className="select"
            style={{ flex: 1, minWidth: 240 }}
            value={rightKey}
            onChange={(e) => setRightKey(e.target.value)}
          >
            <option value="">选择策略 B（天蓝曲线）...</option>
            {runs.map((r) => (
              <option key={r.key} value={r.key}>
                [B] {r.market_name}({r.symbol}) · {r.name} · {r.span.period} · {r.return_pct >= 0 ? "+" : ""}
                {r.return_pct}% ({r.created.slice(5, 16)})
              </option>
            ))}
          </select>

          <button type="button" className="btn btn-primary" disabled={loading || !leftKey || !rightKey} onClick={runCompare}>
            <Sparkles size={14} /> {loading ? "计算首分歧..." : "开始 A/B 对比"}
          </button>
        </div>
      </div>

      {error && (
        <div className="panel" style={{ borderColor: "rgba(244,63,94,0.45)" }}>
          <div className="panel-body neg">{error}</div>
        </div>
      )}

      {data && (
        <>
          {/* First Divergence Highlight */}
          <div className="kpi-grid">
            <div className="kpi-card">
              <div className="kpi-label">首个成交分歧日</div>
              <div className="kpi-value" style={{ fontSize: 17, color: "#fbbf24" }}>
                {data.first_diff_label || "完全一致"}
              </div>
              <div className="kpi-sub">累计成交分歧 {data.diff_count} 个交易周期</div>
            </div>
            <div className="kpi-card">
              <div className="kpi-label">收益差（A − B）</div>
              <div className={`kpi-value ${(data.delta.return_pct ?? 0) >= 0 ? "pos" : "neg"}`}>
                {fmtDelta(data.delta.return_pct, " pp")}
              </div>
              <div className="kpi-sub mono">
                A {data.left.metrics.return_pct}% vs B {data.right.metrics.return_pct}%
              </div>
            </div>
            <div className="kpi-card">
              <div className="kpi-label">回撤差（A − B）</div>
              <div className={`kpi-value ${(data.delta.max_dd_pct ?? 0) <= 0 ? "pos" : "neg"}`}>
                {fmtDelta(data.delta.max_dd_pct, " pp")}
              </div>
              <div className="kpi-sub mono">
                A -{data.left.metrics.max_dd_pct}% vs B -{data.right.metrics.max_dd_pct}%
              </div>
            </div>
            <div className="kpi-card">
              <div className="kpi-label">成交笔数 / 费用差</div>
              <div className="kpi-value">
                {data.delta.trades >= 0 ? `+${data.delta.trades}` : data.delta.trades} 笔
              </div>
              <div className="kpi-sub mono">
                费用差 {fmtDelta(data.delta.fees_paid, ` ${data.left.currency}`)}
              </div>
            </div>
          </div>

          {/* Overlay Equity Chart */}
          <div className="panel">
            <div className="panel-header">
              <span className="panel-title">同步收益曲线对照（翡翠绿 = A · 天蓝 = B · 虚线 = 买入持有）</span>
              <span className="badge badge-emerald mono">
                {data.left.market_name} ({data.left.symbol}) · {data.left.span.period}
              </span>
            </div>
            <div ref={chartHostRef} style={{ width: "100%", height: 310 }} />
          </div>

          {/* Divergence Table */}
          <div className="panel">
            <div className="panel-header">
              <span className="panel-title">成交分歧明细（前 {data.divergences.length} 处）</span>
            </div>
            <div style={{ maxHeight: 300, overflowY: "auto" }}>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>日期</th>
                    <th className="num-col">收盘价</th>
                    <th>策略 A 成交</th>
                    <th>策略 B 成交</th>
                    <th className="num-col">A 权益</th>
                    <th className="num-col">B 权益</th>
                    <th className="num-col">权益差 (A − B)</th>
                  </tr>
                </thead>
                <tbody>
                  {data.divergences.map((d) => (
                    <tr key={d.idx}>
                      <td className="mono">{d.label}</td>
                      <td className="num-col">{d.close.toFixed(2)}</td>
                      <td className="mono">
                        {d.left_fill ? (
                          <span className={d.left_fill.side > 0 ? "pos" : "neg"}>
                            {d.left_fill.side > 0 ? "买" : "卖"} {d.left_fill.shares} @ {d.left_fill.price.toFixed(2)}
                          </span>
                        ) : (
                          <span className="muted">无成交</span>
                        )}
                      </td>
                      <td className="mono">
                        {d.right_fill ? (
                          <span className={d.right_fill.side > 0 ? "pos" : "neg"}>
                            {d.right_fill.side > 0 ? "买" : "卖"} {d.right_fill.shares} @ {d.right_fill.price.toFixed(2)}
                          </span>
                        ) : (
                          <span className="muted">无成交</span>
                        )}
                      </td>
                      <td className="num-col">{d.left_equity.toLocaleString()}</td>
                      <td className="num-col">{d.right_equity.toLocaleString()}</td>
                      <td className={`num-col ${d.equity_delta >= 0 ? "pos" : "neg"}`}>
                        {d.equity_delta >= 0 ? "+" : ""}
                        {d.equity_delta.toLocaleString()}
                      </td>
                    </tr>
                  ))}
                  {data.divergences.length === 0 && (
                    <tr>
                      <td colSpan={7} style={{ textAlign: "center", padding: 24 }} className="muted">
                        两条策略在所有交易日上的成交完全一致，无分歧记录。
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
