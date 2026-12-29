import { useMemo, useState } from "react";
import { GitCompare, History, Play, RefreshCw } from "lucide-react";
import { Sparkline } from "../components/Sparkline";
import type { RunSummary } from "../types";

interface HistoryPageProps {
  runs: RunSummary[];
  loading: boolean;
  onRefresh: () => Promise<void>;
  onOpenRun: (key: string) => Promise<void>;
  onPickCompare: (slot: "left" | "right", key: string) => void;
}

export function HistoryPage({ runs, loading, onRefresh, onOpenRun, onPickCompare }: HistoryPageProps) {
  const [filter, setFilter] = useState("");

  const filtered = useMemo(() => {
    const q = filter.trim().toLowerCase();
    if (!q) return runs;
    return runs.filter(
      (r) =>
        r.market_name.toLowerCase().includes(q) ||
        r.symbol.toLowerCase().includes(q) ||
        r.name.toLowerCase().includes(q) ||
        r.description.toLowerCase().includes(q),
    );
  }, [runs, filter]);

  return (
    <div className="panel">
      <div className="panel-header">
        <span className="panel-title">
          <History size={15} className="pos" />
          本地战绩记录与精确快照回放（共 {runs.length} 条 · workspace/runs/）
        </span>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <input
            className="input"
            style={{ width: 220 }}
            placeholder="筛选股票或策略名..."
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
          <button type="button" className="btn btn-sm" disabled={loading} onClick={onRefresh}>
            <RefreshCw size={13} className={loading ? "spin" : ""} /> 刷新
          </button>
        </div>
      </div>

      <div style={{ overflowX: "auto" }}>
        <table className="data-table">
          <thead>
            <tr>
              <th>时间</th>
              <th>标的</th>
              <th>策略</th>
              <th>周期 / 区间</th>
              <th>权益走势</th>
              <th className="num-col">累计收益</th>
              <th className="num-col">超额 (vs B&amp;H)</th>
              <th className="num-col">成交</th>
              <th className="num-col">操作</th>
            </tr>
          </thead>
          <tbody>
            {filtered.map((r) => (
              <tr key={r.key}>
                <td className="mono muted" style={{ fontSize: 11.5 }}>
                  {r.created}
                </td>
                <td>
                  <div style={{ fontWeight: 600 }}>{r.market_name}</div>
                  <div className="mono muted" style={{ fontSize: 11 }}>
                    {r.symbol} · {r.currency}
                  </div>
                </td>
                <td>
                  <div style={{ fontWeight: 600 }}>{r.name}</div>
                  <div className="muted" style={{ fontSize: 11.5, maxWidth: 260, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {r.description}
                  </div>
                </td>
                <td className="mono muted" style={{ fontSize: 11.5 }}>
                  {r.span.period} · {r.coverage[0]} → {r.coverage[1]}
                </td>
                <td>
                  <Sparkline values={r.curve} />
                </td>
                <td className={`num-col ${r.return_pct >= 0 ? "pos" : "neg"}`} style={{ fontWeight: 600 }}>
                  {r.return_pct >= 0 ? "+" : ""}
                  {r.return_pct.toFixed(2)}%
                </td>
                <td
                  className={`num-col ${(r.excess_pct ?? 0) >= 0 ? "pos" : "neg"}`}
                  style={{ fontWeight: 600 }}
                >
                  {r.excess_pct !== null ? `${r.excess_pct >= 0 ? "+" : ""}${r.excess_pct.toFixed(2)} pp` : "—"}
                </td>
                <td className="num-col">{r.fills} 笔</td>
                <td className="num-col">
                  <div style={{ display: "inline-flex", gap: 4 }}>
                    <button type="button" className="btn btn-primary btn-sm" onClick={() => onOpenRun(r.key)}>
                      <Play size={12} /> 回放
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      title="设为 A/B 对比左侧策略 A"
                      onClick={() => onPickCompare("left", r.key)}
                    >
                      <GitCompare size={12} /> A
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      title="设为 A/B 对比右侧策略 B"
                      onClick={() => onPickCompare("right", r.key)}
                    >
                      B
                    </button>
                  </div>
                </td>
              </tr>
            ))}
            {filtered.length === 0 && (
              <tr>
                <td colSpan={9} style={{ textAlign: "center", padding: 36 }} className="muted">
                  暂无保存的回测战绩。运行任意 35 指标或双均线回测后，精确快照会自动保存在此。
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
