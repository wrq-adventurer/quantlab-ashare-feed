import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  CandlestickChart,
  Database,
  GitCompare,
  History,
  Play,
  Search,
  Shield,
  Sliders,
} from "lucide-react";
import { api } from "./api";
import { DataHubModal } from "./components/DataHubModal";
import { StockPickerModal } from "./components/StockPickerModal";
import { BacktestLabPage } from "./pages/BacktestLabPage";
import { ComparePage } from "./pages/ComparePage";
import { HistoryPage } from "./pages/HistoryPage";
import { MarketOverviewPage } from "./pages/MarketOverviewPage";
import { OOSPage } from "./pages/OOSPage";
import { StrategyStudioPage } from "./pages/StrategyStudioPage";
import type {
  BootstrapData,
  MarketStatus,
  NavTab,
  PlanConfig,
  RunSummary,
  TapeData,
} from "./types";

interface ToastItem {
  id: number;
  msg: string;
  kind: "ok" | "err";
}

const DEFAULT_PLAN: PlanConfig = {
  indicator: "MACD",
  buy: { indicator: "MACD", line: "DIF", op: "cross_up", target: "DEA", params: [12, 26, 9] },
  sell: { indicator: "MACD", line: "DIF", op: "cross_down", target: "DEA", params: [12, 26, 9] },
  exposure: 50,
};

const VALID_TABS: readonly NavTab[] = ["market", "studio", "lab", "compare", "history", "oos"];

function readHashTab(): NavTab {
  const raw = window.location.hash.replace(/^#\/?/, "") as NavTab;
  return VALID_TABS.includes(raw) ? raw : "market";
}

export function App() {
  const [boot, setBoot] = useState<BootstrapData | null>(null);
  const [bootErr, setBootErr] = useState("");
  const [tab, setTabState] = useState<NavTab>(readHashTab);
  const setTab = useCallback((next: NavTab) => {
    setTabState(next);
    if (window.location.hash !== `#${next}`) {
      window.history.replaceState(null, "", `#${next}`);
    }
  }, []);
  const [plan, setPlan] = useState<PlanConfig>(DEFAULT_PLAN);
  const [activeTape, setActiveTape] = useState<TapeData | null>(null);
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [runsLoading, setRunsLoading] = useState(false);
  const [running, setRunning] = useState(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [dataHubOpen, setDataHubOpen] = useState(false);
  const [compareLeft, setCompareLeft] = useState("");
  const [compareRight, setCompareRight] = useState("");
  const [toasts, setToasts] = useState<ToastItem[]>([]);

  const notify = useCallback((msg: string, kind: "ok" | "err" = "ok") => {
    const id = Date.now() + Math.random();
    setToasts((prev) => [...prev.slice(-3), { id, msg, kind }]);
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 4200);
  }, []);

  const loadRuns = useCallback(async () => {
    setRunsLoading(true);
    try {
      const res = await api.runs();
      setRuns(res.runs);
    } catch {
      // Ignore transient load error
    } finally {
      setRunsLoading(false);
    }
  }, []);

  const loadBootstrap = useCallback(async () => {
    try {
      const data = await api.bootstrap();
      setBoot(data);
      const macd = data.catalog.studies.find((s) => s.name === "MACD")?.preset;
      if (macd) setPlan(structuredClone(macd));
      setBootErr("");
    } catch (err) {
      setBootErr(err instanceof Error ? err.message : "无法连接到 Assayer 本地后端");
    }
  }, []);

  useEffect(() => {
    const onHash = () => setTabState(readHashTab());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    loadBootstrap();
    loadRuns();
  }, [loadBootstrap, loadRuns]);

  // Poll startup background auto-sync only while it is actively running
  useEffect(() => {
    if (!boot?.status.auto_sync?.running) return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      api
        .syncStatus()
        .then((res) => {
          if (cancelled) return;
          setBoot((prev) => (prev ? { ...prev, status: res.status } : prev));
          if (!res.auto_sync?.running) {
            window.clearInterval(timer);
            const notes: string[] = [];
            if (res.auto_sync?.ashare.changed && res.auto_sync.ashare.message) {
              notes.push(res.auto_sync.ashare.message);
            }
            if (res.auto_sync?.global.changed && res.auto_sync.global.message) {
              notes.push(res.auto_sync.global.message);
            }
            if (notes.length) {
              notify(`启动自动同步完成：${notes.join("；")}`, "ok");
            }
          }
        })
        .catch(() => {});
    }, 2500);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [boot?.status.auto_sync?.running, notify]);

  // Global Ctrl+K shortcut for Stock Picker
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPickerOpen((v) => !v);
      } else if (e.key === "Escape") {
        setPickerOpen(false);
        setDataHubOpen(false);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  async function updateWorkspace(patch: {
    market?: string;
    period?: string;
    start?: string;
    end?: string;
    adjust?: string;
  }) {
    try {
      const nextActive = await api.updateSettings(patch);
      setBoot((prev) => (prev ? { ...prev, active: nextActive } : prev));
    } catch (err) {
      notify(err instanceof Error ? err.message : "更新设置失败", "err");
    }
  }

  async function handleToggleFavorite(code: string) {
    try {
      const res = await api.toggleFavorite(code);
      setBoot((prev) => {
        if (!prev) return prev;
        return {
          ...prev,
          favorites: res.favorites,
          active:
            prev.active.market === code ? { ...prev.active, favorite: res.favorite } : prev.active,
        };
      });
    } catch (err) {
      notify(err instanceof Error ? err.message : "自选更新失败", "err");
    }
  }

  async function handleRunPlan(config: PlanConfig) {
    if (!boot) return;
    setRunning(true);
    try {
      const res = await api.backtestPlan({
        config,
        market: boot.active.market,
        start: boot.active.span.start,
        end: boot.active.span.end,
        adjust: boot.active.adjust,
        save: true,
      });
      setActiveTape(res.tape);
      setTab("lab");
      await loadRuns();
      notify(`回测完成并已校验：收益 ${res.tape.metrics.return_pct >= 0 ? "+" : ""}${res.tape.metrics.return_pct}%`, "ok");
    } catch (err) {
      notify(err instanceof Error ? err.message : "回测失败", "err");
    } finally {
      setRunning(false);
    }
  }

  async function handleRunEma(name: string, fast: number, slow: number) {
    if (!boot) return;
    setRunning(true);
    try {
      const res = await api.backtestEma({
        name,
        fast,
        slow,
        market: boot.active.market,
        period: boot.active.span.period,
        start: boot.active.span.start,
        end: boot.active.span.end,
        adjust: boot.active.adjust,
        save: true,
      });
      setActiveTape(res.tape);
      setTab("lab");
      await loadRuns();
      notify(`双均线回测完成：${res.tape.market_name} ${res.tape.span.period}`, "ok");
    } catch (err) {
      notify(err instanceof Error ? err.message : "回测失败", "err");
    } finally {
      setRunning(false);
    }
  }

  async function handleOpenRun(key: string) {
    setRunning(true);
    try {
      const tape = await api.runDetail(key);
      setActiveTape(tape);
      setTab("lab");
    } catch (err) {
      notify(err instanceof Error ? err.message : "加载回放快照失败", "err");
    } finally {
      setRunning(false);
    }
  }

  async function handleRefreshCatalog() {
    try {
      const catalog = await api.catalog();
      setBoot((prev) => (prev ? { ...prev, catalog } : prev));
    } catch {
      // ignore
    }
  }

  function handleStatusUpdated(next: MarketStatus, message: string) {
    setBoot((prev) => (prev ? { ...prev, status: next } : prev));
    notify(message, "ok");
  }

  if (bootErr) {
    return (
      <div style={{ height: "100vh", display: "grid", placeItems: "center", padding: 24 }}>
        <div className="panel" style={{ maxWidth: 460 }}>
          <div className="panel-body" style={{ textAlign: "center" }}>
            <div className="neg" style={{ fontSize: 15, fontWeight: 700, marginBottom: 8 }}>
              无法连接到 Assayer 本地服务
            </div>
            <div className="muted" style={{ marginBottom: 14 }}>
              {bootErr}
            </div>
            <button type="button" className="btn btn-primary" onClick={loadBootstrap}>
              重试连接
            </button>
          </div>
        </div>
      </div>
    );
  }

  if (!boot) {
    return (
      <div style={{ height: "100vh", display: "grid", placeItems: "center" }} className="muted mono">
        正在初始化 Assayer Local-First 量化工作台...
      </div>
    );
  }

  const { active, status, catalog, health } = boot;

  return (
    <div className="app-shell">
      {/* Left Navigation Rail */}
      <aside className="sidebar">
        <div className="brand-header">
          <div className="brand-mark">A</div>
          <div>
            <div className="brand-title">
              ASSAYER <span className="badge badge-emerald mono" style={{ fontSize: 10 }}>v{health.version}</span>
            </div>
            <div className="brand-sub mono">Nautilus {health.engine_version}</div>
          </div>
        </div>

        <div className="nav-section-label">Workbench</div>
        <nav className="nav-list">
          <button type="button" className={`nav-item ${tab === "market" ? "active" : ""}`} onClick={() => setTab("market")}>
            <CandlestickChart size={16} />
            <span>行情与市场</span>
          </button>
          <button type="button" className={`nav-item ${tab === "studio" ? "active" : ""}`} onClick={() => setTab("studio")}>
            <Sliders size={16} />
            <span>35 指标搭建器</span>
            <span className="nav-badge">35</span>
          </button>
          <button type="button" className={`nav-item ${tab === "lab" ? "active" : ""}`} onClick={() => setTab("lab")}>
            <Activity size={16} />
            <span>回测与诊断</span>
            {activeTape && <span className="nav-badge">●</span>}
          </button>
          <button type="button" className={`nav-item ${tab === "compare" ? "active" : ""}`} onClick={() => setTab("compare")}>
            <GitCompare size={16} />
            <span>A/B 策略对比</span>
          </button>
          <button type="button" className={`nav-item ${tab === "history" ? "active" : ""}`} onClick={() => setTab("history")}>
            <History size={16} />
            <span>战绩记录</span>
            <span className="nav-badge">{runs.length}</span>
          </button>
        </nav>

        <div className="nav-section-label">Audit &amp; Governance</div>
        <nav className="nav-list">
          <button type="button" className={`nav-item ${tab === "oos" ? "active" : ""}`} onClick={() => setTab("oos")}>
            <Shield size={16} />
            <span>严格 OOS 隔离</span>
          </button>
        </nav>

        {/* Bottom Data Health Card */}
        <div className="sidebar-footer">
          <button type="button" className="health-card" onClick={() => setDataHubOpen(true)}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", fontWeight: 600, fontSize: 12 }}>
              <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                <Database size={13} className="pos" />{" "}
                {status.auto_sync?.running ? "后台自动同步中..." : "数据与同步中心"}
              </span>
              <span
                className={`dot ${
                  status.auto_sync?.running
                    ? "dot-warn"
                    : status.ashare.references_complete
                      ? "dot-ok"
                      : "dot-warn"
                }`}
              />
            </div>
            <div className="health-row mono">
              <span>A股全市场</span>
              <span>
                {status.ashare.count.toLocaleString()} · {status.ashare.latest || "—"}
              </span>
            </div>
            <div className="health-row mono">
              <span>港美股覆盖</span>
              <span>
                {status.global.total} 股 · {status.global.feeds_verified}/{status.global.feeds_total}
              </span>
            </div>
            <div className="health-row mono">
              <span>指数与参考表</span>
              <span className={status.ashare.references_complete ? "pos" : "neg"}>
                {status.ashare.benchmarks_latest || (status.ashare.references_complete ? "已核验" : "未完整")}
              </span>
            </div>
          </button>
        </div>
      </aside>

      {/* Main Content Column */}
      <div className="main-area">
        {/* Top Context Bar */}
        <header className="topbar">
          <button type="button" className="stock-trigger" onClick={() => setPickerOpen(true)}>
            <Search size={14} className="pos" />
            <strong style={{ fontSize: 13.5 }}>{active.name}</strong>
            <span className="mono muted">{active.symbol}</span>
            <span className="badge mono" style={{ fontSize: 10.5 }}>
              {active.currency}
            </span>
            <span className="kbd-hint">Ctrl+K</span>
          </button>

          <div className="topbar-divider" />

          {/* Period Switcher (prioritize 1d, 1w, 1h, 5m, 1m + current period) */}
          <div className="segmented" title="K 线周期">
            {(() => {
              const preferred = ["1d", "1w", "1h", "15m", "5m", "1m"];
              const ordered = preferred.filter((p) => active.periods.includes(p)).slice(0, 4);
              if (!ordered.includes(active.span.period) && active.periods.includes(active.span.period)) {
                ordered.unshift(active.span.period);
              }
              return (ordered.length ? ordered : active.periods.slice(0, 4)).map((p) => (
                <button
                  key={p}
                  type="button"
                  className={active.span.period === p ? "active mono" : "mono"}
                  onClick={() => updateWorkspace({ period: p })}
                >
                  {p}
                </button>
              ));
            })()}
          </div>

          {/* Adjustment Mode (A-shares) */}
          {active.is_stock && (
            <>
              <div className="topbar-divider" />
              <div className="segmented" title="A 股复权口径">
                {active.adjust_modes.map((m) => (
                  <button
                    key={m.id}
                    type="button"
                    className={active.adjust === m.id ? "active" : ""}
                    title={m.description}
                    onClick={() => updateWorkspace({ adjust: m.id })}
                  >
                    {m.label}
                  </button>
                ))}
              </div>
            </>
          )}

          {/* Quick Date Range Preset */}
          {active.span.period === "1d" && active.date_limits.max && (
            <>
              <div className="topbar-divider" />
              <div className="segmented" title="回测时间窗口">
                {[
                  { id: "all", label: "全历史", years: 0 },
                  { id: "3y", label: "近3年", years: 3 },
                  { id: "1y", label: "近1年", years: 1 },
                ].map((opt) => {
                  const computeStart = () => {
                    if (!opt.years) return "";
                    const end = new Date(active.date_limits.max + "T00:00:00");
                    end.setFullYear(end.getFullYear() - opt.years);
                    const iso = end.toISOString().slice(0, 10);
                    return iso < active.date_limits.min ? active.date_limits.min : iso;
                  };
                  const targetStart = computeStart();
                  const isActive = opt.years === 0 ? !active.span.start && !active.span.end : active.span.start === targetStart;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      className={isActive ? "active" : ""}
                      onClick={() => updateWorkspace({ start: targetStart, end: "" })}
                    >
                      {opt.label}
                    </button>
                  );
                })}
              </div>
            </>
          )}

          {/* Top-right Primary Actions */}
          <div className="topbar-actions">
            <button type="button" className="btn btn-sm" onClick={() => setDataHubOpen(true)}>
              <Database size={13} /> 数据同步
            </button>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              disabled={running}
              onClick={() =>
                active.is_stock ? handleRunPlan(plan) : handleRunEma("双均线基准", 10, 20)
              }
            >
              <Play size={13} />
              {running ? "回测运行中..." : active.is_stock ? `回测 ${plan.indicator}` : "运行双均线"}
            </button>
          </div>
        </header>

        {/* Active Page Canvas */}
        <main className="page-scroll">
          {tab === "market" && (
            <MarketOverviewPage
              active={active}
              catalog={catalog}
              running={running}
              onSelectMarket={(code) => updateWorkspace({ market: code })}
              onToggleFavorite={handleToggleFavorite}
              onQuickRunPlan={handleRunPlan}
              onQuickRunEma={handleRunEma}
              onOpenStudioWith={(cfg) => {
                setPlan(structuredClone(cfg));
                setTab("studio");
              }}
            />
          )}

          {tab === "studio" && (
            <StrategyStudioPage
              active={active}
              catalog={catalog}
              plan={plan}
              running={running}
              onChangePlan={setPlan}
              onRunPlan={handleRunPlan}
              onRunEma={handleRunEma}
              onCatalogRefresh={handleRefreshCatalog}
              onNotify={notify}
            />
          )}

          {tab === "lab" && (
            <BacktestLabPage
              tape={activeTape}
              onGoStudio={() => setTab("studio")}
              onSetCompare={(key) => {
                if (!compareLeft || compareLeft === key) {
                  setCompareLeft(key);
                } else {
                  setCompareRight(key);
                }
                setTab("compare");
              }}
            />
          )}

          {tab === "compare" && (
            <ComparePage
              runs={runs}
              initialLeft={compareLeft}
              initialRight={compareRight}
              onNotify={notify}
            />
          )}

          {tab === "history" && (
            <HistoryPage
              runs={runs}
              loading={runsLoading}
              onRefresh={loadRuns}
              onOpenRun={handleOpenRun}
              onPickCompare={(slot, key) => {
                if (slot === "left") setCompareLeft(key);
                else setCompareRight(key);
                setTab("compare");
              }}
            />
          )}

          {tab === "oos" && (
            <OOSPage
              currentPlan={plan}
              onOpenTape={(tape) => {
                setActiveTape(tape);
                setTab("lab");
              }}
              onNotify={notify}
            />
          )}
        </main>
      </div>

      {/* Modals */}
      <StockPickerModal
        open={pickerOpen}
        activeMarket={active.market}
        onClose={() => setPickerOpen(false)}
        onSelect={(code) => updateWorkspace({ market: code })}
        onToggleFavorite={handleToggleFavorite}
      />

      <DataHubModal
        open={dataHubOpen}
        status={status}
        onClose={() => setDataHubOpen(false)}
        onStatusUpdated={handleStatusUpdated}
      />

      {/* Toast Stack */}
      <div className="toast-stack">
        {toasts.map((t) => (
          <div key={t.id} className={`toast ${t.kind === "ok" ? "toast-ok" : "toast-err"}`}>
            <span className={`dot ${t.kind === "ok" ? "dot-ok" : "dot-err"}`} />
            <span>{t.msg}</span>
          </div>
        ))}
      </div>
    </div>
  );
}
