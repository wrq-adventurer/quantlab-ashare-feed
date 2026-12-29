import { useEffect, useState } from "react";
import { ArrowUpRight, Calendar, Play, Sparkles, Star, TrendingUp } from "lucide-react";
import { api } from "../api";
import { MarketChart } from "../components/MarketChart";
import type { ActiveMarket, CandlesResponse, MarketItem, PlanConfig, StrategyCatalog } from "../types";

interface MarketOverviewPageProps {
  active: ActiveMarket;
  catalog: StrategyCatalog;
  running: boolean;
  onSelectMarket: (code: string) => Promise<void>;
  onToggleFavorite: (code: string) => Promise<void>;
  onQuickRunPlan: (config: PlanConfig) => Promise<void>;
  onQuickRunEma: (name: string, fast: number, slow: number) => Promise<void>;
  onOpenStudioWith: (config: PlanConfig) => void;
}

const PREVIEW_INDICATORS = ["", "MA", "EMA", "BOLL", "DONCHIAN", "MACD", "RSI", "KDJ", "ATR"];

export function MarketOverviewPage({
  active,
  catalog,
  running,
  onSelectMarket,
  onToggleFavorite,
  onQuickRunPlan,
  onQuickRunEma,
  onOpenStudioWith,
}: MarketOverviewPageProps) {
  const [candles, setCandles] = useState<CandlesResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [overlayInd, setOverlayInd] = useState("MA");
  const [watchlist, setWatchlist] = useState<MarketItem[]>([]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError("");
    api
      .candles(active.market, {
        period: active.span.period,
        start: active.span.start,
        end: active.span.end,
        adjust: active.adjust,
        tail: 600,
        indicator: overlayInd,
      })
      .then((res) => {
        if (!cancelled) setCandles(res);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "加载行情失败");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [active.market, active.span.period, active.span.start, active.span.end, active.adjust, overlayInd]);

  useEffect(() => {
    api
      .markets({ limit: 16 })
      .then((res) => setWatchlist(res.items))
      .catch(() => setWatchlist([]));
  }, [active.favorite]);

  const macdPreset = catalog.studies.find((s) => s.name === "MACD")?.preset;
  const donchianPreset = catalog.studies.find((s) => s.name === "DONCHIAN")?.preset;
  const rsiPreset = catalog.studies.find((s) => s.name === "RSI")?.preset;

  const actionMarkers =
    candles?.actions.map((a, idx) => ({
      idx,
      time: a.time,
      position: "belowBar" as const,
      shape: "square" as const,
      color: "#38bdf8",
      text: "除权",
      kind: "action" as const,
    })) || [];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {/* Hero Stock Strip */}
      <div className="panel">
        <div
          className="panel-body"
          style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 14 }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
            <div>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span style={{ fontSize: 20, fontWeight: 700 }}>{active.name}</span>
                <span className="mono muted" style={{ fontSize: 15 }}>
                  {active.symbol}
                </span>
                <span className={`badge ${active.is_stock ? "badge-emerald" : "badge-sky"}`}>
                  {active.board} · {active.currency}
                </span>
                {active.is_stock && (
                  <span className="badge mono">
                    {active.adjust_label}
                    {active.events_count > 0 ? ` · ${active.events_count} 次除权` : ""}
                  </span>
                )}
              </div>
              <div className="muted mono" style={{ fontSize: 11.5, marginTop: 4 }}>
                周期 {active.span.period} · 可用区间 {active.date_limits.min || "—"} → {active.date_limits.max || "—"}
                {candles ? ` · 已加载 ${candles.bars.length} 根 K 线` : ""}
              </div>
            </div>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
            {candles?.latest && (
              <div style={{ textAlign: "right" }} className="mono">
                <div style={{ fontSize: 22, fontWeight: 700 }}>
                  {candles.latest.close.toFixed(2)}{" "}
                  <span style={{ fontSize: 12 }} className="muted">
                    {candles.currency}
                  </span>
                </div>
                {candles.change_pct !== null && (
                  <div className={candles.change_pct >= 0 ? "pos" : "neg"} style={{ fontSize: 12, fontWeight: 600 }}>
                    {candles.change_pct >= 0 ? "+" : ""}
                    {candles.change_pct.toFixed(2)}% ({candles.latest.label})
                  </div>
                )}
              </div>
            )}
            {active.is_stock && (
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => onToggleFavorite(active.market)}
                title="加入或取消自选"
              >
                <Star
                  size={14}
                  fill={active.favorite ? "#f59e0b" : "none"}
                  color={active.favorite ? "#f59e0b" : "#94a3b8"}
                />
                {active.favorite ? "已自选" : "自选"}
              </button>
            )}
          </div>
        </div>
      </div>

      {/* Main Split: Chart + Right Rail */}
      <div className="grid-market">
        {/* Left: Interactive K-Line & Technical Study Preview */}
        <div className="panel">
          <div className="panel-header">
            <div className="panel-title">
              <TrendingUp size={15} className="pos" />
              交互式行情与技术指标
            </div>
            <div className="segmented" title="实时叠加技术指标">
              {PREVIEW_INDICATORS.map((ind) => (
                <button
                  key={ind || "none"}
                  type="button"
                  className={overlayInd === ind ? "active mono" : "mono"}
                  onClick={() => setOverlayInd(ind)}
                >
                  {ind || "无"}
                </button>
              ))}
            </div>
          </div>

          {error ? (
            <div className="panel-body neg">{error}</div>
          ) : loading && !candles ? (
            <div className="panel-body muted" style={{ height: 420, display: "grid", placeItems: "center" }}>
              正在读取并校验本地行情快照...
            </div>
          ) : candles ? (
            <MarketChart
              bars={candles.bars}
              currency={candles.currency}
              isIntraday={candles.is_intraday}
              indicator={candles.indicator}
              markers={actionMarkers}
              height={400}
            />
          ) : null}
        </div>

        {/* Right: Quick Start + Watchlist + Corporate Actions */}
        <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          {/* Beginner 1-Click Starter Strategies */}
          <div className="panel">
            <div className="panel-header">
              <span className="panel-title">
                <Sparkles size={15} className="pos" />
                零代码一键体验回测
              </span>
              <span className="badge badge-emerald">NautilusTrader</span>
            </div>
            <div className="panel-body" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              <div className="muted" style={{ fontSize: 12 }}>
                无需编写任何 Python 或接入 AI，直接用当前标的运行真实撮合（T+1 / 涨跌停 / 佣金印花税 / 基准与过拟合诊断）：
              </div>

              {active.is_stock && macdPreset && (
                <div
                  style={{
                    padding: "9px 11px",
                    borderRadius: "var(--radius-md)",
                    background: "var(--bg-surface)",
                    border: "1px solid var(--border-subtle)",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 8,
                  }}
                >
                  <div>
                    <div style={{ fontWeight: 600 }}>MACD 金叉/死叉（50% 仓位）</div>
                    <div className="muted" style={{ fontSize: 11.5 }}>
                      含未来函数门禁 + 参数高原 + DSR
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: 4 }}>
                    <button type="button" className="btn btn-sm" onClick={() => onOpenStudioWith(macdPreset)}>
                      改参数
                    </button>
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      disabled={running}
                      onClick={() => onQuickRunPlan(macdPreset)}
                    >
                      <Play size={12} /> 跑
                    </button>
                  </div>
                </div>
              )}

              {active.is_stock && donchianPreset && (
                <div
                  style={{
                    padding: "9px 11px",
                    borderRadius: "var(--radius-md)",
                    background: "var(--bg-surface)",
                    border: "1px solid var(--border-subtle)",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 8,
                  }}
                >
                  <div>
                    <div style={{ fontWeight: 600 }}>DONCHIAN 20日海龟突破</div>
                    <div className="muted" style={{ fontSize: 11.5 }}>
                      收盘突破昨日上轨买入 · 跌破下轨卖出
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: 4 }}>
                    <button type="button" className="btn btn-sm" onClick={() => onOpenStudioWith(donchianPreset)}>
                      改参数
                    </button>
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      disabled={running}
                      onClick={() => onQuickRunPlan(donchianPreset)}
                    >
                      <Play size={12} /> 跑
                    </button>
                  </div>
                </div>
              )}

              {active.is_stock && rsiPreset && (
                <div
                  style={{
                    padding: "9px 11px",
                    borderRadius: "var(--radius-md)",
                    background: "var(--bg-surface)",
                    border: "1px solid var(--border-subtle)",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 8,
                  }}
                >
                  <div>
                    <div style={{ fontWeight: 600 }}>RSI 超卖反弹（30 / 70）</div>
                    <div className="muted" style={{ fontSize: 11.5 }}>
                      均值回归经典动量规则
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: 4 }}>
                    <button type="button" className="btn btn-sm" onClick={() => onOpenStudioWith(rsiPreset)}>
                      改参数
                    </button>
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      disabled={running}
                      onClick={() => onQuickRunPlan(rsiPreset)}
                    >
                      <Play size={12} /> 跑
                    </button>
                  </div>
                </div>
              )}

              <div
                style={{
                  padding: "9px 11px",
                  borderRadius: "var(--radius-md)",
                  background: "var(--bg-surface)",
                  border: "1px solid var(--border-subtle)",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 8,
                }}
              >
                <div>
                  <div style={{ fontWeight: 600 }}>EMA 10/20 双均线基准</div>
                  <div className="muted" style={{ fontSize: 11.5 }}>
                    支持 A 股 / 港股 / 美股及全周期盘中
                  </div>
                </div>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  disabled={running}
                  onClick={() => onQuickRunEma("双均线基准", 10, 20)}
                >
                  <Play size={12} /> 跑
                </button>
              </div>
            </div>
          </div>

          {/* Quick Watchlist */}
          <div className="panel">
            <div className="panel-header">
              <span className="panel-title">快捷标的切换</span>
              <span className="muted mono" style={{ fontSize: 11 }}>
                Ctrl+K 搜全市场
              </span>
            </div>
            <div style={{ maxHeight: 224, overflowY: "auto" }}>
              {watchlist.map((item) => (
                <div
                  key={item.code}
                  onClick={() => onSelectMarket(item.code)}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    padding: "8px 14px",
                    borderBottom: "1px solid rgba(28,38,53,0.5)",
                    cursor: "pointer",
                    background: item.code === active.market ? "rgba(16,185,129,0.1)" : "transparent",
                  }}
                >
                  <div>
                    <div style={{ fontWeight: 500 }}>
                      {item.name}{" "}
                      <span className="mono muted" style={{ fontSize: 11.5 }}>
                        {item.symbol}
                      </span>
                    </div>
                  </div>
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <span className="badge mono" style={{ fontSize: 10.5 }}>
                      {item.currency}
                    </span>
                    <ArrowUpRight size={13} className="muted" />
                  </div>
                </div>
              ))}
            </div>
          </div>

          {/* Corporate Actions */}
          {candles && candles.actions.length > 0 && (
            <div className="panel">
              <div className="panel-header">
                <span className="panel-title">
                  <Calendar size={14} style={{ color: "#38bdf8" }} />
                  窗口内除权除息事件（{candles.actions.length}）
                </span>
              </div>
              <div style={{ maxHeight: 150, overflowY: "auto" }}>
                {candles.actions.slice().reverse().map((act) => (
                  <div
                    key={act.date}
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      padding: "6px 14px",
                      borderBottom: "1px solid rgba(28,38,53,0.45)",
                      fontSize: 12,
                    }}
                  >
                    <span className="mono muted">{act.date}</span>
                    <span className="mono" style={{ color: "#7dd3fc" }}>
                      {act.text}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
