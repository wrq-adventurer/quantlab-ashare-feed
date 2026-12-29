import { useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Lock,
  Play,
  RefreshCw,
  Shield,
  Terminal,
} from "lucide-react";
import { api } from "../api";
import type { OOSStatus, OOSTaskBundle, PlanConfig, TapeData } from "../types";

interface OOSPageProps {
  currentPlan: PlanConfig;
  onOpenTape: (tape: TapeData) => void;
  onNotify: (msg: string, kind?: "ok" | "err") => void;
}

export function OOSPage({ currentPlan, onOpenTape, onNotify }: OOSPageProps) {
  const [status, setStatus] = useState<OOSStatus | null>(null);
  const [selectedTask, setSelectedTask] = useState("");
  const [bundle, setBundle] = useState<OOSTaskBundle | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirmAction, setConfirmAction] = useState<{ kind: "submit" | "register"; attempt?: number } | null>(null);

  async function refreshStatus() {
    setBusy(true);
    try {
      const st = await api.oosStatus();
      setStatus(st);
      if (st.connected && st.tasks.length) {
        const nextTask = st.tasks.some((t) => t.task === selectedTask) ? selectedTask : st.tasks[0].task;
        setSelectedTask(nextTask);
        const detail = await api.oosTask(nextTask);
        setBundle(detail);
      } else {
        setBundle(null);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "刷新 OOS 状态失败", "err");
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    refreshStatus();
  }, []);

  async function selectTask(task: string) {
    setSelectedTask(task);
    setBusy(true);
    try {
      setBundle(await api.oosTask(task));
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "读取任务失败", "err");
    } finally {
      setBusy(false);
    }
  }

  async function runResearch(phase: "dev" | "validation") {
    if (!selectedTask) return;
    setBusy(true);
    try {
      await api.oosResearch(selectedTask, currentPlan, phase);
      onNotify(`已提交至严格评估端（${phase === "dev" ? "开发期 IS" : "研究验证期"}）`, "ok");
      setBundle(await api.oosTask(selectedTask));
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "研究请求失败", "err");
    } finally {
      setBusy(false);
    }
  }

  async function openAttemptReplay(attempt: number) {
    if (!selectedTask) return;
    setBusy(true);
    try {
      const tape = await api.oosReplay(selectedTask, attempt);
      onOpenTape(tape);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "当前令牌权限无法回放此尝试", "err");
    } finally {
      setBusy(false);
    }
  }

  async function executeConfirmed() {
    if (!confirmAction || !selectedTask) return;
    setBusy(true);
    try {
      if (confirmAction.kind === "submit" && confirmAction.attempt) {
        await api.oosSubmit(selectedTask, confirmAction.attempt);
        onNotify(`候选 #${confirmAction.attempt} 已冻结并提交唯一一次终测`, "ok");
      } else if (confirmAction.kind === "register") {
        await api.oosRegister(selectedTask);
        onNotify("已登记前向影子账本，将在后续收盘自动记账", "ok");
      }
      setConfirmAction(null);
      setBundle(await api.oosTask(selectedTask));
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "操作失败", "err");
    } finally {
      setBusy(false);
    }
  }

  const state = (bundle?.state || null) as Record<string, any> | null;
  const history = (bundle?.history || []) as Record<string, any>[];
  const forward = (bundle?.forward || null) as Record<string, any> | null;
  const caps = (state?.capabilities || {}) as Record<string, boolean>;
  const closedReport = state?.report as Record<string, any> | undefined;
  const finalResult = closedReport?.final as Record<string, any> | undefined;
  const blind = finalResult?.blind as Record<string, any> | undefined;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {/* Connection & Security Isolation Banner */}
      <div className="panel">
        <div className="panel-header">
          <div className="panel-title">
            <Shield size={16} style={{ color: "#f59e0b" }} />
            严格样本外隔离评估中心（Strict OOS Vault · Loopback Token Gate）
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <span className={`badge ${status?.connected ? "badge-emerald" : "badge-amber"} mono`}>
              {status?.connected
                ? `已连接 127.0.0.1:${status.port}`
                : `评估端离线 (127.0.0.1:${status?.port ?? 18746})`}
            </span>
            <span className="badge mono">
              {status?.role === "operator"
                ? "操作员全权限令牌"
                : status?.role === "research"
                  ? "受限研究令牌"
                  : "未配置令牌"}
            </span>
            <button type="button" className="btn btn-sm" disabled={busy} onClick={refreshStatus}>
              <RefreshCw size={13} className={busy ? "spin" : ""} /> 刷新状态
            </button>
          </div>
        </div>

        {/* Offline Architecture Guide */}
        {status && !status.connected && (
          <div className="panel-body" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
            <div
              style={{
                padding: "12px 14px",
                borderRadius: "var(--radius-md)",
                background: "rgba(245, 158, 11, 0.08)",
                border: "1px solid rgba(245, 158, 11, 0.3)",
                display: "flex",
                gap: 10,
                alignItems: "flex-start",
              }}
            >
              <Lock size={17} style={{ color: "#fbbf24", flexShrink: 0, marginTop: 2 }} />
              <div>
                <div style={{ fontWeight: 600, color: "#fde68a" }}>
                  物理隔离保护生效：{status.error || "独立 OOS 评估服务尚未启动"}
                </div>
                <div className="muted" style={{ marginTop: 4, fontSize: 12.5 }}>
                  为彻底杜绝策略研发阶段偷看留出期数据（Data Leakage），Assayer Web 工作台绝不直接读取 <code>oos.sqlite3</code>，而是严格通过本地受权 HTTP 客户端（<code>assayer.oos.client</code>）与独立进程通信。
                </div>
              </div>
            </div>

            <div className="oos-timeline">
              <div className="oos-stage">
                <div style={{ fontWeight: 600, color: "#34d399" }}>1. 独立评估库（workspace 之外）</div>
                <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                  管理员在独立目录初始化 <code>oos.sqlite3</code>，封存主标的留出期与独立盲测池。
                </div>
              </div>
              <div className="oos-stage">
                <div style={{ fontWeight: 600, color: "#38bdf8" }}>2. 双令牌权限隔离</div>
                <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                  研究令牌（Agent/初学者）仅可做开发/验证试错；操作员令牌独享一次性终测与前向登记。
                </div>
              </div>
              <div className="oos-stage sealed">
                <div style={{ fontWeight: 600, color: "#fbbf24" }}>3. 唯一终测券 + 离线复现包</div>
                <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                  终测冻结源码与环境哈希，无论成败仅限一次并自动结案，支持导出 <code>.assayer</code> 离线独立核验。
                </div>
              </div>
            </div>

            <div className="panel" style={{ background: "#070b10" }}>
              <div className="panel-header">
                <span className="panel-title mono" style={{ fontSize: 12 }}>
                  <Terminal size={14} className="pos" /> 快速启动本地严格 OOS 演练评估端（PowerShell 示例）
                </span>
              </div>
              <pre className="code-block" style={{ border: "none", maxHeight: 200 }}>{`# 1. 在新终端设置 24 位以上随机令牌并启动独立评估服务（库路径位于 workspace 之外）
$env:ASSAYER_OOS_TOKEN = "AssayerOperatorToken2026Secure01"
$env:ASSAYER_OOS_RESEARCH_TOKEN = "AssayerResearchToken2026Secure02"
.\\.venv\\Scripts\\assayer.exe admin create --vault D:\\assayer-oos-vault --source .\\workspace --rehearsal \`
  --goal "验证动量规则样本外稳健性" --symbol sh600519 --peer sz000001 \`
  --start 2019-01-02 --dev-end 2022-12-30 --cutoff 2024-12-31 --end 2026-12-28
.\\.venv\\Scripts\\assayer.exe admin serve --vault D:\\assayer-oos-vault

# 2. 在当前终端携带相同环境变量启动 assayer web，然后点击右上角「刷新状态」即可接管！`}</pre>
            </div>
          </div>
        )}
      </div>

      {/* Live Connected OOS Workspace */}
      {status?.connected && state && (
        <>
          {/* Task Selector + Timeline */}
          <div className="panel">
            <div className="panel-header">
              <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                <select
                  className="select mono"
                  value={selectedTask}
                  onChange={(e) => selectTask(e.target.value)}
                >
                  {status.tasks.map((t) => (
                    <option key={t.task} value={t.task}>
                      [{t.phase.toUpperCase()}] {t.symbol} · {t.goal}
                    </option>
                  ))}
                </select>
                <span className={`badge ${state.rehearsal ? "badge-sky" : "badge-amber"}`}>
                  {state.rehearsal ? "公开行情演练" : "严格物理隔离 OOS"}
                </span>
                <span className="badge mono">
                  {state.phase === "open" ? "研究中" : state.phase === "running" ? "终测执行中" : "已结案"}
                </span>
              </div>
              <span className="muted mono" style={{ fontSize: 11.5 }}>
                主标的 {state.symbol} / 对照 {state.peer} · 基准 {state.market_index} · 盲测池 {state.blind_count} 只
              </span>
            </div>

            <div className="panel-body" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              <div className="oos-timeline">
                <div className="oos-stage">
                  <div className="muted" style={{ fontSize: 11 }}>阶段 1 · 开发期 IS（可回放）</div>
                  <div className="mono" style={{ fontSize: 14, fontWeight: 700, marginTop: 4, color: "#34d399" }}>
                    {state.start} → {state.dev_end}
                  </div>
                </div>
                <div className="oos-stage">
                  <div className="muted" style={{ fontSize: 11 }}>阶段 2 · 研究验证期（计入试错账本）</div>
                  <div className="mono" style={{ fontSize: 14, fontWeight: 700, marginTop: 4, color: "#38bdf8" }}>
                    {state.dev_end} → {state.cutoff}
                  </div>
                </div>
                <div className="oos-stage sealed">
                  <div className="muted" style={{ fontSize: 11 }}>阶段 3 · 物理封存留出终测期（仅限 1 次）</div>
                  <div className="mono" style={{ fontSize: 14, fontWeight: 700, marginTop: 4, color: "#fbbf24" }}>
                    {state.cutoff} → {state.end}
                  </div>
                </div>
              </div>

              {state.phase === "open" && (
                <div
                  style={{
                    display: "flex",
                    flexWrap: "wrap",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 10,
                    padding: "10px 12px",
                    background: "var(--bg-surface)",
                    borderRadius: "var(--radius-md)",
                    border: "1px solid var(--border-subtle)",
                  }}
                >
                  <div>
                    <div style={{ fontWeight: 600 }}>
                      当前策略搭建器候选：<span className="mono pos">{currentPlan.indicator}</span>（仓位{" "}
                      {currentPlan.exposure}%）
                    </div>
                    <div className="muted" style={{ fontSize: 12 }}>
                      所有验证尝试将不可篡改地写入评估端试错账本并计算真实 DSR。
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: 8 }}>
                    <button type="button" className="btn" disabled={busy} onClick={() => runResearch("dev")}>
                      <Play size={13} /> 运行开发期 IS
                    </button>
                    <button
                      type="button"
                      className="btn btn-primary"
                      disabled={busy}
                      onClick={() => runResearch("validation")}
                    >
                      <Play size={13} /> 运行研究验证期
                    </button>
                  </div>
                </div>
              )}
            </div>
          </div>

          {/* Open Attempts Table */}
          {state.phase === "open" && (
            <div className="panel">
              <div className="panel-header">
                <span className="panel-title">研究尝试账本（共 {history.length} 次）</span>
              </div>
              <div style={{ overflowX: "auto" }}>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>阶段</th>
                      <th>指标 / 仓位</th>
                      <th className="num-col">策略收益</th>
                      <th className="num-col">超额</th>
                      <th className="num-col">最大回撤</th>
                      <th className="num-col">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {history.slice().reverse().map((item) => {
                      const res = item.result || {};
                      const met = res.metrics;
                      const canSubmit = Boolean(caps.submit && item.phase === "validation" && met);
                      return (
                        <tr key={item.id}>
                          <td className="mono">#{item.id}</td>
                          <td>
                            <span className={`badge ${item.phase === "validation" ? "badge-sky" : "badge-emerald"}`}>
                              {item.phase}
                            </span>
                          </td>
                          <td className="mono">
                            {item.plan?.indicator} · {item.plan?.exposure}%
                          </td>
                          <td className="num-col">
                            {met ? `${met.return_pct >= 0 ? "+" : ""}${met.return_pct.toFixed(2)}%` : res.error || "—"}
                          </td>
                          <td className={`num-col ${(res.excess_pct ?? 0) >= 0 ? "pos" : "neg"}`}>
                            {res.excess_pct !== undefined ? `${res.excess_pct >= 0 ? "+" : ""}${res.excess_pct.toFixed(2)} pp` : "—"}
                          </td>
                          <td className="num-col neg">{met ? `-${met.max_dd.toFixed(2)}%` : "—"}</td>
                          <td className="num-col">
                            <div style={{ display: "inline-flex", gap: 6 }}>
                              {met && (
                                <button
                                  type="button"
                                  className="btn btn-sm"
                                  disabled={busy}
                                  onClick={() => openAttemptReplay(item.id)}
                                >
                                  回放
                                </button>
                              )}
                              {canSubmit && (
                                <button
                                  type="button"
                                  className="btn btn-amber btn-sm"
                                  disabled={busy}
                                  onClick={() => setConfirmAction({ kind: "submit", attempt: item.id })}
                                >
                                  <Lock size={12} /> 冻结终测
                                </button>
                              )}
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                    {history.length === 0 && (
                      <tr>
                        <td colSpan={7} style={{ textAlign: "center", padding: 24 }} className="muted">
                          暂无研究尝试，点击上方按钮在开发期或验证期试算当前策略。
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* Closed Report + Blind Pool Distribution + Forward Shadow Ledger */}
          {state.phase === "closed" && finalResult && (
            <div className="grid-2">
              <div className="panel">
                <div className="panel-header">
                  <span className="panel-title">
                    <CheckCircle2 size={15} className={finalResult.passed ? "pos" : "neg"} />
                    终测结案裁决（清单 {String(closedReport?.manifest_id || "").slice(0, 12)}）
                  </span>
                  <span className={`badge ${finalResult.passed ? "badge-emerald" : "badge-rose"}`}>
                    {finalResult.passed ? "主标的通过" : "主标的未通过"}
                  </span>
                </div>
                <div className="panel-body" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                  <pre className="code-block" style={{ maxHeight: 160 }}>
                    {finalResult.summary || finalResult.error || "无摘要"}
                  </pre>
                  {blind && (
                    <div>
                      <div style={{ fontWeight: 600, marginBottom: 6 }}>
                        独立盲测池分布（{blind.tested}/{blind.total} 只 · 中位超额{" "}
                        <span className="mono">{blind.median_excess_pct?.toFixed?.(2) ?? "—"} pp</span> · 胜率{" "}
                        <span className="mono">{blind.win_rate !== undefined ? `${Math.round(blind.win_rate * 100)}%` : "—"}</span>）
                      </div>
                      {(blind.members || []).map((mem: Record<string, any>) => (
                        <div key={mem.symbol} className="health-row mono" style={{ padding: "5px 0", borderBottom: "1px solid var(--border-subtle)" }}>
                          <span>{mem.symbol}</span>
                          <span className={(mem.excess_pct ?? 0) >= 0 ? "pos" : "neg"}>
                            {mem.error || `超额 ${mem.excess_pct >= 0 ? "+" : ""}${mem.excess_pct.toFixed(2)} pp · 回撤 -${mem.metrics.max_dd.toFixed(2)}%`}
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>

              <div className="panel">
                <div className="panel-header">
                  <span className="panel-title">前向影子账本（Forward Paper Ledger）</span>
                  {caps.register && forward && !forward.registered && (
                    <button
                      type="button"
                      className="btn btn-amber btn-sm"
                      disabled={busy}
                      onClick={() => setConfirmAction({ kind: "register" })}
                    >
                      登记前向影子账本
                    </button>
                  )}
                </div>
                <div className="panel-body">
                  {forward?.registered ? (
                    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                      <div className="mono muted" style={{ fontSize: 12 }}>
                        登记时间：{String(forward.registered).slice(0, 19)} · 已记账 {(forward.days || []).length} 日
                      </div>
                      {forward.days?.length > 0 && (
                        <div className="kpi-card" style={{ background: "var(--bg-surface)" }}>
                          <div className="kpi-label">最新前向盯市 ({forward.days[forward.days.length - 1].account.date})</div>
                          <div className="kpi-value">
                            {forward.days[forward.days.length - 1].account.equity.toLocaleString()}
                          </div>
                          <div className="kpi-sub mono">
                            收益 {forward.days[forward.days.length - 1].account.return_pct.toFixed(2)}% · 超额{" "}
                            {forward.days[forward.days.length - 1].account.excess_pct.toFixed(2)} pp
                          </div>
                        </div>
                      )}
                      {forward.warning && <div className="badge badge-amber">{forward.warning}</div>}
                    </div>
                  ) : (
                    <div className="muted">尚未登记前向模拟账本。登记后将按冻结规则在未来真实交易日收盘自动跟踪，不发送任何实盘订单。</div>
                  )}
                </div>
              </div>
            </div>
          )}
        </>
      )}

      {/* Irreversible Double-Confirmation Modal */}
      {confirmAction && (
        <div className="modal-backdrop" onClick={() => setConfirmAction(null)}>
          <div className="modal-card" style={{ maxWidth: 480 }} onClick={(e) => e.stopPropagation()}>
            <div className="panel-header">
              <span className="panel-title" style={{ color: "#fbbf24" }}>
                <AlertTriangle size={16} />
                {confirmAction.kind === "submit" ? "不可逆终测确认" : "登记前向影子账本确认"}
              </span>
            </div>
            <div className="panel-body" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <div>
                {confirmAction.kind === "submit"
                  ? `确认冻结候选 #${confirmAction.attempt} 并消耗本任务唯一一次严格样本外终测机会？终测无论成败都会立即结案，无法撤回。`
                  : "确认按已冻结策略规则登记前向影子账本？后续交易日将自动模拟记账，不连接任何券商实盘接口。"}
              </div>
              <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
                <button type="button" className="btn" onClick={() => setConfirmAction(null)}>
                  取消
                </button>
                <button type="button" className="btn btn-danger" disabled={busy} onClick={executeConfirmed}>
                  {busy ? "执行中..." : "我已了解，确认执行"}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
