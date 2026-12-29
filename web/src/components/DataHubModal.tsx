import { useState } from "react";
import { CheckCircle2, Database, RefreshCw, ShieldCheck, X } from "lucide-react";
import { api } from "../api";
import type { MarketStatus } from "../types";

interface DataHubModalProps {
  open: boolean;
  status: MarketStatus;
  onClose: () => void;
  onStatusUpdated: (next: MarketStatus, message: string) => void;
}

const REF_LABELS: Record<string, string> = {
  "calendar.csv": "XSHG 交易日历",
  "benchmarks.csv": "五大指数基准（含沪深300）",
  "universe.csv": "上市名录与真实 list_date",
  "suspensions.csv": "上市后停牌股日记录",
};

export function DataHubModal({ open, status, onClose, onStatusUpdated }: DataHubModalProps) {
  const [syncing, setSyncing] = useState<"ashare" | "global" | null>(null);
  const [error, setError] = useState("");

  if (!open) return null;

  async function runSync(kind: "ashare" | "global") {
    setSyncing(kind);
    setError("");
    try {
      if (kind === "ashare") {
        const res = await api.syncAshare();
        onStatusUpdated(res.status, res.message);
      } else {
        const res = await api.syncGlobal(false);
        onStatusUpdated(res.status, res.message);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "同步失败");
    } finally {
      setSyncing(null);
    }
  }

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" onClick={(e) => e.stopPropagation()}>
        <div className="panel-header">
          <div className="panel-title">
            <Database size={16} className="pos" />
            本地行情资产与自动增量同步中心
          </div>
          <button type="button" className="btn btn-ghost btn-sm" onClick={onClose}>
            <X size={15} />
          </button>
        </div>

        <div className="panel-body" style={{ display: "flex", flexDirection: "column", gap: 14, overflowY: "auto" }}>
          <div className="grid-2">
            {/* A-Share Pack */}
            <div className="panel" style={{ background: "var(--bg-surface)" }}>
              <div className="panel-header">
                <span className="panel-title">A 股全市场日线与复权因子</span>
                <span className="badge badge-emerald mono">截至 {status.ashare.latest || "未装"}</span>
              </div>
              <div className="panel-body" style={{ display: "flex", flexDirection: "column", gap: 8, fontSize: 12.5 }}>
                <div className="health-row">
                  <span>在市日线覆盖</span>
                  <strong className="mono">{status.ashare.count.toLocaleString()} 只</strong>
                </div>
                <div className="health-row">
                  <span>等比复权事件库</span>
                  <strong className="mono">
                    {status.ashare.adjust_installed
                      ? `${status.ashare.adjust_stocks.toLocaleString()} 股 · ${status.ashare.adjust_events.toLocaleString()} 条`
                      : "未安装"}
                  </strong>
                </div>
                <div className="health-row">
                  <span>5 大市场基准指数</span>
                  <strong className="mono pos">
                    {status.ashare.benchmarks_latest ? `截至 ${status.ashare.benchmarks_latest}（随日线自动追更）` : "未安装"}
                  </strong>
                </div>
                <div className="health-row">
                  <span>同花顺企业凭据</span>
                  <strong className="mono">
                    {status.credentials.hithink_configured
                      ? `已配置（${status.credentials.hithink_source}）`
                      : "免密钥云端补丁模式"}
                  </strong>
                </div>
                <button
                  type="button"
                  className="btn btn-primary"
                  style={{ marginTop: 6 }}
                  disabled={syncing !== null}
                  onClick={() => runSync("ashare")}
                >
                  <RefreshCw size={14} className={syncing === "ashare" ? "spin" : ""} />
                  {syncing === "ashare" ? "正在拉取日线/复权/基准指数..." : "同步 A 股日线 · 复权 · 基准指数"}
                </button>
              </div>
            </div>

            {/* Global Stocks */}
            <div className="panel" style={{ background: "var(--bg-surface)" }}>
              <div className="panel-header">
                <span className="panel-title">港美股日线与盘中缓存</span>
                <span className="badge badge-sky mono">
                  {status.global.feeds_verified}/{status.global.feeds_total} 已核验
                </span>
              </div>
              <div className="panel-body" style={{ display: "flex", flexDirection: "column", gap: 8, fontSize: 12.5 }}>
                <div className="health-row">
                  <span>恒生指数成分（HKD）</span>
                  <strong className="mono">{status.global.hk_count} 只</strong>
                </div>
                <div className="health-row">
                  <span>纳指 100 / 美股（USD）</span>
                  <strong className="mono">{status.global.us_count} 只</strong>
                </div>
                <div className="health-row">
                  <span>盘中时间戳覆盖（observed_at）</span>
                  <strong className="mono pos">
                    {status.global.feeds_total
                      ? `${Math.round((status.global.feeds_verified / status.global.feeds_total) * 100)}%`
                      : "0%"}
                  </strong>
                </div>
                <button
                  type="button"
                  className="btn"
                  style={{ marginTop: 6 }}
                  disabled={syncing !== null}
                  onClick={() => runSync("global")}
                >
                  <RefreshCw size={14} className={syncing === "global" ? "spin" : ""} />
                  {syncing === "global" ? "正在同步港美股收盘与盘中..." : "增量同步港美股行情"}
                </button>
              </div>
            </div>
          </div>

          {/* 4 Reference Tables */}
          <div className="panel" style={{ background: "var(--bg-surface)" }}>
            <div className="panel-header">
              <span className="panel-title">
                <ShieldCheck size={15} className="pos" />
                A 股 4 张严格参考表（基准对比 · 幸存者偏差 · 停牌核验）
              </span>
              <span className={`badge ${status.ashare.references_complete ? "badge-emerald" : "badge-amber"}`}>
                {status.ashare.references_complete ? "4/4 已就绪" : "待补齐"}
              </span>
            </div>
            <div className="panel-body">
              <div className="grid-2" style={{ gap: 8 }}>
                {Object.entries(status.ashare.references).map(([name, info]) => (
                  <div
                    key={name}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      padding: "8px 10px",
                      background: "var(--bg-input)",
                      borderRadius: "var(--radius-sm)",
                      border: "1px solid var(--border-subtle)",
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <CheckCircle2 size={14} color={info.exists ? "#10b981" : "#64748b"} />
                      <div>
                        <div className="mono" style={{ fontSize: 12 }}>
                          {name}
                        </div>
                        <div className="muted" style={{ fontSize: 11 }}>
                          {REF_LABELS[name] || name}
                        </div>
                      </div>
                    </div>
                    <span className="mono muted" style={{ fontSize: 11.5 }}>
                      {info.exists ? `${info.size_kb} KB` : "缺失"}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          </div>

          {error && (
            <div className="badge badge-rose" style={{ padding: "8px 12px", borderRadius: "var(--radius-md)" }}>
              同步异常：{error}
            </div>
          )}

          {status.auto_sync?.enabled && (
            <div
              style={{
                padding: "9px 12px",
                borderRadius: "var(--radius-md)",
                background: "var(--bg-surface)",
                border: "1px solid var(--border-subtle)",
                fontSize: 12,
                display: "flex",
                flexDirection: "column",
                gap: 4,
              }}
            >
              <div style={{ fontWeight: 600 }}>
                启动后台自动同步：{status.auto_sync.running ? "执行中..." : `已完成（${status.auto_sync.finished_at || "刚刚"}）`}
              </div>
              <div className="muted">A 股：{status.auto_sync.ashare.message || "—"}</div>
              <div className="muted">港美股：{status.auto_sync.global.message || "—"}</div>
            </div>
          )}

          <div className="muted" style={{ fontSize: 11.5 }}>
            安全声明：Web 工作台仅绑定 127.0.0.1 回环接口，与终端版共享本地 workspace/，不会向浏览器暴露任何 API 密钥或 OOS 令牌。
          </div>
        </div>
      </div>
    </div>
  );
}
