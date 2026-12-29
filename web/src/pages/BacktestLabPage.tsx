import { useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  FastForward,
  GitCompare,
  Layers,
  Pause,
  Play,
  Rewind,
  ShieldCheck,
  SkipBack,
  SkipForward,
  Sliders,
} from "lucide-react";
import { MarketChart } from "../components/MarketChart";
import type { TapeData } from "../types";

interface BacktestLabPageProps {
  tape: TapeData | null;
  onGoStudio: () => void;
  onSetCompare: (key: string) => void;
}

const SPEEDS = [1, 2, 4, 8, 16, 32];

function fmtPct(v: number | null | undefined, digits = 2): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return `${v >= 0 ? "+" : ""}${v.toFixed(digits)}%`;
}

function fmtPp(v: number | null | undefined, digits = 2): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return `${v >= 0 ? "+" : ""}${v.toFixed(digits)} pp`;
}

function formatTrialField(field: string): string {
  return field
    .replace("buy/sell", "买卖")
    .replace("buy", "买入")
    .replace("sell", "卖出")
    .replace("target", "阈值")
    .replace("exposure", "仓位%");
}

export function BacktestLabPage({ tape, onGoStudio, onSetCompare }: BacktestLabPageProps) {
  const [cursorIdx, setCursorIdx] = useState<number | null>(null);
  const [playing, setPlaying] = useState(false);
  const [speedIdx, setSpeedIdx] = useState(2);
  const [ledgerFilter, setLedgerFilter] = useState<"all" | "fill" | "event" | "action">("all");

  useEffect(() => {
    setPlaying(false);
    setCursorIdx(null);
  }, [tape?.key, tape?.dataset, tape?.plan.name]);

  useEffect(() => {
    if (!playing || !tape) return;
    const step = SPEEDS[speedIdx] || 4;
    const timer = window.setInterval(() => {
      setCursorIdx((prev) => {
        const next = (prev ?? 0) + step;
        if (next >= tape.bars.length - 1) {
          setPlaying(false);
          return tape.bars.length - 1;
        }
        return next;
      });
    }, 120);
    return () => window.clearInterval(timer);
  }, [playing, speedIdx, tape]);

  const filteredLedger = useMemo(() => {
    if (!tape) return [];
    if (ledgerFilter === "all") return tape.ledger;
    if (ledgerFilter === "fill") return tape.ledger.filter((x) => x.fill !== null);
    if (ledgerFilter === "event") return tape.ledger.filter((x) => x.fill === null && x.messages.length > 0);
    return tape.ledger.filter((x) => x.actions.length > 0);
  }, [tape, ledgerFilter]);

  const plateauMaxAbs = useMemo(() => {
    const p = tape?.analysis.plateau;
    if (!p?.trials?.length) return 10;
    const vals = p.trials
      .map((t) => Math.abs(t.excess_pct ?? 0))
      .concat([Math.abs(tape?.metrics.excess_pct ?? 0)]);
    return Math.max(5, ...vals);
  }, [tape]);

  if (!tape) {
    return (
      <div className="panel">
        <div className="panel-body" style={{ padding: 48, textAlign: "center" }}>
          <Activity size={36} className="muted" style={{ marginBottom: 12 }} />
          <div style={{ fontSize: 16, fontWeight: 600, marginBottom: 6 }}>尚未加载回测结果</div>
          <div className="muted" style={{ marginBottom: 18 }}>
            请前往「35 指标搭建器」运行一次 NautilusTrader 核验回测，或从「战绩记录」打开历史回放。
          </div>
          <button type="button" className="btn btn-primary" onClick={onGoStudio}>
            <Sliders size={14} /> 前往策略搭建器
          </button>
        </div>
      </div>
    );
  }

  const m = tape.metrics;
  const plateau = tape.analysis.plateau;
  const selection = tape.analysis.selection;
  const activeFrame =
    cursorIdx !== null && tape.equity[cursorIdx]
      ? tape.equity[cursorIdx]
      : tape.equity[tape.equity.length - 1];

  function jumpEvent(dir: -1 | 1) {
    if (!tape || !tape.event_indices.length) return;
    setPlaying(false);
    const cur = cursorIdx ?? tape.bars.length - 1;
    if (dir < 0) {
      const prev = [...tape.event_indices].reverse().find((i) => i < cur);
      setCursorIdx(prev ?? tape.event_indices[0]);
    } else {
      const next = tape.event_indices.find((i) => i > cur);
      setCursorIdx(next ?? tape.event_indices[tape.event_indices.length - 1]);
    }
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {/* Header Banner */}
      <div className="panel">
        <div
          className="panel-body"
          style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 10 }}
        >
          <div>
            <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
              <span style={{ fontSize: 17, fontWeight: 700 }}>{tape.plan.name}</span>
              <span className="badge badge-emerald mono">
                {tape.market_name} ({tape.symbol})
              </span>
              <span className="badge mono">
                {tape.span.period} · {m.start_date} → {m.end_date} ({m.bars} 根)
              </span>
              <span className="badge badge-sky mono">NautilusTrader {tape.version}</span>
            </div>
            <div className="muted" style={{ marginTop: 4, fontSize: 12.5 }}>
              {tape.plan.description}
            </div>
          </div>

          <div style={{ display: "flex", gap: 8 }}>
            {tape.key && (
              <button type="button" className="btn btn-sm" onClick={() => onSetCompare(tape.key)}>
                <GitCompare size={14} /> 加入 A/B 对比
              </button>
            )}
            <button type="button" className="btn btn-sm" onClick={onGoStudio}>
              <Sliders size={14} /> 调整参数重跑
            </button>
          </div>
        </div>
      </div>

      {/* 6 Institutional KPI Cards */}
      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">
            <span>策略累计收益</span>
            <span className="mono">{tape.currency}</span>
          </div>
          <div className={`kpi-value ${m.return_pct >= 0 ? "pos" : "neg"}`}>{fmtPct(m.return_pct)}</div>
          <div className="kpi-sub mono">
            期末权益 {m.final_equity.toLocaleString()}
          </div>
        </div>

        <div className="kpi-card">
          <div className="kpi-label">
            <span>相对买入持有超额</span>
          </div>
          <div className={`kpi-value ${(m.excess_pct ?? 0) >= 0 ? "pos" : "neg"}`}>{fmtPp(m.excess_pct)}</div>
          <div className="kpi-sub mono">买入持有 {fmtPct(m.benchmark_return_pct)}</div>
        </div>

        <div className="kpi-card">
          <div className="kpi-label">
            <span>相对 {m.market_benchmark?.codes?.[0] || "沪深300"}</span>
          </div>
          <div className={`kpi-value ${(m.market_benchmark?.excess_pct ?? 0) >= 0 ? "pos" : "neg"}`}>
            {fmtPp(m.market_benchmark?.excess_pct)}
          </div>
          <div className="kpi-sub mono">
            指数同期 {fmtPct(m.market_benchmark?.return_pct)}
          </div>
        </div>

        <div className="kpi-card">
          <div className="kpi-label">
            <span>最大回撤</span>
          </div>
          <div className="kpi-value neg">-{m.max_dd_pct.toFixed(2)}%</div>
          <div className="kpi-sub mono">
            拒单/受限 {m.blocked} 次
          </div>
        </div>

        <div className="kpi-card">
          <div className="kpi-label">
            <span>年化夏普 / 信息比</span>
          </div>
          <div className="kpi-value">
            {m.sharpe !== null ? m.sharpe.toFixed(2) : "—"}
            <span className="muted" style={{ fontSize: 13 }}>
              {" "}
              / {m.information_ratio !== null ? m.information_ratio.toFixed(2) : "—"}
            </span>
          </div>
          <div className="kpi-sub">Sharpe · Information Ratio</div>
        </div>

        <div className="kpi-card">
          <div className="kpi-label">
            <span>成交笔数与实扣费用</span>
          </div>
          <div className="kpi-value">{m.trades} 笔</div>
          <div className="kpi-sub mono">
            扣费 {m.fees_paid.toLocaleString()} {tape.currency}
          </div>
        </div>
      </div>

      {/* Verification Gates Bar */}
      {tape.checks.length > 0 && (
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
          {tape.checks.map((c, idx) => (
            <div
              key={idx}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 7,
                padding: "6px 11px",
                borderRadius: "var(--radius-md)",
                background: "rgba(16, 185, 129, 0.08)",
                border: "1px solid rgba(16, 185, 129, 0.25)",
                fontSize: 12,
              }}
            >
              <CheckCircle2 size={14} className="pos" />
              <strong className="pos">{c.title}</strong>
              <span className="muted">· {c.detail}</span>
            </div>
          ))}
        </div>
      )}

      {/* Interactive Dual-Pane Chart + Playback Controls */}
      <div className="panel">
        <div className="panel-header">
          <span className="panel-title">
            K 线买卖点 · 指标信号 · 策略/基准/沪深300 同步曲线
          </span>
          <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => {
                setPlaying(false);
                setCursorIdx(0);
              }}
              title="回到起点"
            >
              <SkipBack size={13} />
            </button>
            <button type="button" className="btn btn-sm" onClick={() => jumpEvent(-1)} title="上一笔交易事件">
              <Rewind size={13} />
            </button>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={() => {
                if (!playing && (cursorIdx === null || cursorIdx >= tape.bars.length - 1)) {
                  setCursorIdx(0);
                }
                setPlaying((p) => !p);
              }}
            >
              {playing ? <Pause size={13} /> : <Play size={13} />}
              {playing ? "暂停回放" : "逐根回放"}
            </button>
            <button type="button" className="btn btn-sm" onClick={() => jumpEvent(1)} title="下一笔交易事件">
              <FastForward size={13} />
            </button>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => {
                setPlaying(false);
                setCursorIdx(null);
              }}
              title="恢复全览"
            >
              <SkipForward size={13} /> 全览
            </button>
            <select
              className="select mono"
              style={{ padding: "3px 6px", fontSize: 11.5 }}
              value={speedIdx}
              onChange={(e) => setSpeedIdx(Number(e.target.value))}
            >
              {SPEEDS.map((s, i) => (
                <option key={s} value={i}>
                  {s}x
                </option>
              ))}
            </select>
          </div>
        </div>

        <MarketChart
          bars={tape.bars}
          currency={tape.currency}
          isIntraday={tape.is_intraday}
          indicator={tape.indicator}
          markers={tape.markers}
          equity={tape.equity}
          indexCode={tape.index_code}
          cursorIdx={cursorIdx}
          height={360}
          onSelectBar={(idx) => {
            setPlaying(false);
            setCursorIdx(idx);
          }}
        />

        {/* Playback Scrubber & Frame Inspector */}
        {activeFrame && (
          <div
            style={{
              padding: "8px 14px",
              borderTop: "1px solid var(--border-subtle)",
              background: "var(--bg-surface)",
              display: "flex",
              flexWrap: "wrap",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 10,
              fontSize: 12,
            }}
          >
            <input
              type="range"
              min={0}
              max={Math.max(0, tape.bars.length - 1)}
              value={cursorIdx ?? tape.bars.length - 1}
              onChange={(e) => {
                setPlaying(false);
                setCursorIdx(Number(e.target.value));
              }}
              style={{ width: 220, accentColor: "#10b981" }}
            />
            <div style={{ display: "flex", flexWrap: "wrap", gap: 14 }} className="mono">
              <span>
                <span className="muted">帧 </span>
                <strong>{activeFrame.label}</strong>
              </span>
              <span>
                <span className="muted">目标仓位 </span>
                <strong>{Math.round(activeFrame.target * 100)}%</strong>
              </span>
              <span>
                <span className="muted">持仓 </span>
                <strong>{activeFrame.shares.toLocaleString()} 股</strong>
              </span>
              <span>
                <span className="muted">现金 </span>
                <strong>{activeFrame.cash.toLocaleString()}</strong>
              </span>
              <span>
                <span className="muted">总权益 </span>
                <strong className={activeFrame.return_pct >= 0 ? "pos" : "neg"}>
                  {activeFrame.equity.toLocaleString()}
                </strong>
              </span>
              <span>
                <span className="muted">累计费用 </span>
                <strong>{activeFrame.fees.toLocaleString()}</strong>
              </span>
            </div>
          </div>
        )}
      </div>

      {/* Overfitting & Robustness Diagnostics (Plateau + DSR) */}
      {(plateau || selection) && (
        <div className="grid-2">
          {/* Parameter Plateau Visualization */}
          <div className="panel">
            <div className="panel-header">
              <span className="panel-title">
                <Layers size={15} style={{ color: "#38bdf8" }} />
                参数高原稳健性诊断（±10% / ±20% 单因子扰动）
              </span>
              {plateau && (
                <span
                  className={`badge mono ${
                    (plateau.win_rate ?? 0) >= 0.6 ? "badge-emerald" : "badge-amber"
                  }`}
                >
                  胜基准 {plateau.win_rate !== null ? `${Math.round(plateau.win_rate * 100)}%` : "—"}
                </span>
              )}
            </div>
            <div className="panel-body">
              {plateau ? (
                <>
                  <div
                    style={{
                      display: "grid",
                      gridTemplateColumns: "repeat(4, 1fr)",
                      gap: 8,
                      marginBottom: 12,
                      padding: 10,
                      borderRadius: "var(--radius-md)",
                      background: "var(--bg-surface)",
                      fontSize: 12,
                    }}
                    className="mono"
                  >
                    <div>
                      <div className="muted" style={{ fontSize: 11 }}>有效扰动</div>
                      <strong>
                        {plateau.valid}/{plateau.total}
                      </strong>
                    </div>
                    <div>
                      <div className="muted" style={{ fontSize: 11 }}>中位超额</div>
                      <strong className={(plateau.median_excess_pct ?? 0) >= 0 ? "pos" : "neg"}>
                        {fmtPp(plateau.median_excess_pct)}
                      </strong>
                    </div>
                    <div>
                      <div className="muted" style={{ fontSize: 11 }}>最差超额</div>
                      <strong className={(plateau.min_excess_pct ?? 0) >= 0 ? "pos" : "neg"}>
                        {fmtPp(plateau.min_excess_pct)}
                      </strong>
                    </div>
                    <div>
                      <div className="muted" style={{ fontSize: 11 }}>独立路径</div>
                      <strong>{plateau.unique_paths ?? "—"} 条</strong>
                    </div>
                  </div>

                  <div style={{ maxHeight: 270, overflowY: "auto" }}>
                    {plateau.trials.map((t, idx) => {
                      const ex = t.excess_pct;
                      const pctWidth =
                        ex !== undefined ? Math.min(48, (Math.abs(ex) / plateauMaxAbs) * 48) : 0;
                      const leftPos = ex !== undefined && ex >= 0 ? 50 : 50 - pctWidth;
                      return (
                        <div key={`${t.plan_id}-${idx}`} className="plateau-row">
                          <div style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                            {formatTrialField(t.field)}{" "}
                            <span className="mono muted">
                              {t.shift > 0 ? `+${t.shift}%` : `${t.shift}%`}
                            </span>
                          </div>
                          <div className="mono muted" style={{ fontSize: 11.5 }}>
                            {t.old} → {t.value}
                          </div>
                          {t.error ? (
                            <div className="muted" style={{ fontSize: 11.5 }}>
                              {t.error}
                            </div>
                          ) : (
                            <div className="plateau-track">
                              <div className="plateau-zero" style={{ left: "50%" }} />
                              <div
                                className="plateau-fill"
                                style={{
                                  left: `${leftPos}%`,
                                  width: `${pctWidth}%`,
                                  background: (ex ?? 0) >= 0 ? "#10b981" : "#f43f5e",
                                }}
                              />
                            </div>
                          )}
                          <div
                            className={`num-col ${(ex ?? 0) >= 0 ? "pos" : "neg"}`}
                            style={{ fontSize: 11.5, fontWeight: 600 }}
                          >
                            {ex !== undefined ? fmtPp(ex) : "—"}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </>
              ) : (
                <div className="muted">本次回测未附带参数高原邻域探测数据。</div>
              )}
            </div>
          </div>

          {/* DSR Trial-Bias Ledger */}
          <div className="panel">
            <div className="panel-header">
              <span className="panel-title">
                <ShieldCheck size={15} style={{ color: "#f59e0b" }} />
                DSR 选择偏差审计（Bailey &amp; López de Prado 2014）
              </span>
              {selection && (
                <span
                  className={`badge mono ${
                    selection.dsr !== null && selection.dsr >= 0.7
                      ? "badge-emerald"
                      : selection.dsr !== null
                        ? "badge-amber"
                        : ""
                  }`}
                >
                  {selection.dsr !== null ? `DSR ${(selection.dsr * 100).toFixed(1)}%` : "样本累积中"}
                </span>
              )}
            </div>
            <div className="panel-body" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              {selection ? (
                <>
                  <div
                    style={{
                      padding: 14,
                      borderRadius: "var(--radius-md)",
                      background: "var(--bg-surface)",
                      border: "1px solid var(--border-subtle)",
                    }}
                  >
                    <div className="muted" style={{ fontSize: 11.5 }}>
                      Deflated Sharpe Ratio 真实显著性估计
                    </div>
                    <div className="mono" style={{ fontSize: 28, fontWeight: 700, marginTop: 4 }}>
                      {selection.dsr !== null ? (
                        <span className={selection.dsr >= 0.7 ? "pos" : "neg"}>
                          {(selection.dsr * 100).toFixed(1)}%
                        </span>
                      ) : (
                        <span className="muted" style={{ fontSize: 16 }}>
                          {selection.reason || "暂无有效 DSR 估计"}
                        </span>
                      )}
                    </div>
                    {selection.dsr !== null && (
                      <div
                        style={{
                          marginTop: 10,
                          height: 8,
                          borderRadius: 99,
                          background: "var(--bg-input)",
                          overflow: "hidden",
                        }}
                      >
                        <div
                          style={{
                            width: `${Math.round(selection.dsr * 100)}%`,
                            height: "100%",
                            background: selection.dsr >= 0.7 ? "#10b981" : "#f59e0b",
                          }}
                        />
                      </div>
                    )}
                  </div>

                  <div className="grid-2" style={{ gap: 8 }}>
                    <div className="kpi-card" style={{ background: "var(--bg-surface)" }}>
                      <div className="kpi-label">同窗口历史试验</div>
                      <div className="kpi-value" style={{ fontSize: 18 }}>
                        {selection.runs} 次
                      </div>
                      <div className="kpi-sub">失败 {selection.failed} 次</div>
                    </div>
                    <div className="kpi-card" style={{ background: "var(--bg-surface)" }}>
                      <div className="kpi-label">去重有效收益路径 N</div>
                      <div className="kpi-value" style={{ fontSize: 18 }}>
                        {selection.n} 条
                      </div>
                      <div className="kpi-sub">邻域试算 {selection.probes} 组</div>
                    </div>
                  </div>

                  <div
                    style={{
                      display: "flex",
                      gap: 8,
                      padding: "10px 12px",
                      borderRadius: "var(--radius-md)",
                      background: "rgba(245, 158, 11, 0.08)",
                      border: "1px solid rgba(245, 158, 11, 0.25)",
                      fontSize: 12,
                      color: "#fde68a",
                    }}
                  >
                    <AlertTriangle size={16} style={{ flexShrink: 0, marginTop: 2 }} />
                    <div>
                      多次调参会导致回测夏普虚高。Assayer 自动在本地记录同一标的窗口下的全部试验与邻域试算，对精确收益路径去重后计算 DSR，避免“把运气当 Alpha”。
                    </div>
                  </div>
                </>
              ) : (
                <div className="muted">当前回测无选择偏差账本数据。</div>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Itemized Trade, Rejection & Corporate Action Ledger */}
      <div className="panel">
        <div className="panel-header">
          <span className="panel-title">
            逐笔成交、风控拒单与除权事件账本（共 {tape.ledger.length} 条记录）
          </span>
          <div className="segmented">
            <button
              type="button"
              className={ledgerFilter === "all" ? "active" : ""}
              onClick={() => setLedgerFilter("all")}
            >
              全部 ({tape.ledger.length})
            </button>
            <button
              type="button"
              className={ledgerFilter === "fill" ? "active" : ""}
              onClick={() => setLedgerFilter("fill")}
            >
              成交 ({tape.ledger.filter((x) => x.fill).length})
            </button>
            <button
              type="button"
              className={ledgerFilter === "event" ? "active" : ""}
              onClick={() => setLedgerFilter("event")}
            >
              拒单/风控 ({tape.ledger.filter((x) => !x.fill && x.messages.length).length})
            </button>
            <button
              type="button"
              className={ledgerFilter === "action" ? "active" : ""}
              onClick={() => setLedgerFilter("action")}
            >
              除权 ({tape.ledger.filter((x) => x.actions.length).length})
            </button>
          </div>
        </div>
        <div style={{ maxHeight: 320, overflowY: "auto" }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>时间</th>
                <th>类型</th>
                <th className="num-col">成交价</th>
                <th className="num-col">股数</th>
                <th className="num-col">实扣费用</th>
                <th className="num-col">收盘持仓</th>
                <th className="num-col">期末权益</th>
                <th>账本说明（点击跳转图表）</th>
              </tr>
            </thead>
            <tbody>
              {filteredLedger.map((entry) => (
                <tr
                  key={`${entry.idx}-${entry.label}`}
                  className="clickable"
                  onClick={() => {
                    setPlaying(false);
                    setCursorIdx(entry.idx);
                  }}
                >
                  <td className="mono">{entry.label}</td>
                  <td>
                    {entry.fill ? (
                      <span className={`badge ${entry.fill.side > 0 ? "badge-emerald" : "badge-rose"}`}>
                        {entry.fill.side > 0 ? "买入成交" : "卖出成交"}
                      </span>
                    ) : entry.actions.length ? (
                      <span className="badge badge-sky">除权除息</span>
                    ) : (
                      <span className="badge badge-amber">拒单/提醒</span>
                    )}
                  </td>
                  <td className="num-col">{entry.fill ? entry.fill.price.toFixed(2) : "—"}</td>
                  <td className="num-col">{entry.fill ? entry.fill.shares.toLocaleString() : "—"}</td>
                  <td className="num-col">{entry.fill ? entry.fill.fee.toFixed(2) : "—"}</td>
                  <td className="num-col">{entry.shares.toLocaleString()}</td>
                  <td className="num-col">{entry.equity.toLocaleString()}</td>
                  <td className="muted" style={{ fontSize: 12 }}>
                    {entry.messages.join(" · ") || "除权权益调整"}
                  </td>
                </tr>
              ))}
              {filteredLedger.length === 0 && (
                <tr>
                  <td colSpan={8} style={{ textAlign: "center", padding: 24 }} className="muted">
                    当前筛选条件下暂无记录
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
