import { useEffect, useMemo, useState } from "react";
import {
  Bot,
  Check,
  Code2,
  Copy,
  FolderOpen,
  Link2,
  Play,
  Save,
  Sliders,
  Sparkles,
  Trash2,
  Wand2,
} from "lucide-react";
import { api } from "../api";
import type {
  ActiveMarket,
  ConditionConfig,
  PlanConfig,
  SerializedPlan,
  StrategyCatalog,
  StudyMeta,
} from "../types";

interface StrategyStudioPageProps {
  active: ActiveMarket;
  catalog: StrategyCatalog;
  plan: PlanConfig;
  running: boolean;
  onChangePlan: (next: PlanConfig) => void;
  onRunPlan: (config: PlanConfig) => Promise<void>;
  onRunEma: (name: string, fast: number, slow: number) => Promise<void>;
  onCatalogRefresh: () => Promise<void>;
  onNotify: (msg: string, kind?: "ok" | "err") => void;
}

export function StrategyStudioPage({
  active,
  catalog,
  plan,
  running,
  onChangePlan,
  onRunPlan,
  onRunEma,
  onCatalogRefresh,
  onNotify,
}: StrategyStudioPageProps) {
  const [preview, setPreview] = useState<SerializedPlan | null>(null);
  const [previewErr, setPreviewErr] = useState("");
  const [copied, setCopied] = useState(false);
  const [saving, setSaving] = useState(false);
  const [rightTab, setRightTab] = useState<"library" | "source">(
    catalog.saved_plans.length > 0 ? "library" : "source",
  );
  const [lastSavedStem, setLastSavedStem] = useState("");

  // Optional AI assistant state
  const [showAI, setShowAI] = useState(false);
  const [provider, setProvider] = useState<"deepseek" | "codex">("deepseek");
  const [aiPrompt, setAiPrompt] = useState("");
  const [aiModel, setAiModel] = useState("");
  const [aiKey, setAiKey] = useState("");
  const [aiBusy, setAiBusy] = useState(false);

  // Multi-market EMA shortcut state
  const [emaName, setEmaName] = useState("双均线基准");
  const [emaFast, setEmaFast] = useState(10);
  const [emaSlow, setEmaSlow] = useState(20);

  const studyMap = useMemo(() => {
    const m = new Map<string, StudyMeta>();
    for (const s of catalog.studies) m.set(s.name, s);
    return m;
  }, [catalog.studies]);

  const currentStudy = studyMap.get(plan.indicator);

  // Live validate + fetch exact standalone Python code from backend
  useEffect(() => {
    let cancelled = false;
    const timer = window.setTimeout(() => {
      api
        .previewPlan(plan)
        .then((res) => {
          if (!cancelled) {
            setPreview(res);
            setPreviewErr("");
          }
        })
        .catch((err) => {
          if (!cancelled) {
            setPreviewErr(err instanceof Error ? err.message : "策略参数校验失败");
          }
        });
    }, 180);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [plan]);

  function selectStudy(name: string) {
    const meta = studyMap.get(name);
    if (!meta) return;
    onChangePlan(structuredClone(meta.preset));
  }

  function updateSide(side: "buy" | "sell", patch: Partial<ConditionConfig>) {
    onChangePlan({
      ...plan,
      [side]: {
        ...plan[side],
        ...patch,
      },
    });
  }

  function updateParam(side: "buy" | "sell", index: number, raw: string) {
    const meta = studyMap.get(plan[side].indicator);
    const lim = meta?.limits[index];
    const parsed = lim?.integer ? parseInt(raw, 10) : parseFloat(raw);
    if (!Number.isFinite(parsed)) return;
    const nextParams = [...plan[side].params];
    nextParams[index] = parsed;
    updateSide(side, { params: nextParams });
  }

  function syncBuyToSellParams() {
    if (plan.buy.indicator !== plan.sell.indicator) {
      onNotify("买入与卖出指标不同，仅同指标支持参数同步", "err");
      return;
    }
    updateSide("sell", { params: [...plan.buy.params] });
    onNotify("已将买入参数同步至卖出条件", "ok");
  }

  async function handleSavePlan() {
    setSaving(true);
    try {
      const res = await api.savePlan(plan);
      await onCatalogRefresh();
      setLastSavedStem(res.stem);
      setRightTab("library");
      onNotify(`已保存到策略库：workspace/agent_strategies/${res.file}`, "ok");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "保存失败", "err");
    } finally {
      setSaving(false);
    }
  }

  async function handleDeleteSaved(stem: string) {
    try {
      await api.deleteSavedPlan(stem);
      await onCatalogRefresh();
      if (lastSavedStem === stem) setLastSavedStem("");
      onNotify("已从策略库移除该策略文件", "ok");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "删除失败", "err");
    }
  }

  async function handleCopySource() {
    if (!preview?.source) return;
    try {
      await navigator.clipboard.writeText(preview.source);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      onNotify("复制失败，请手动选中代码复制", "err");
    }
  }

  async function handleGenerateAI() {
    if (!aiPrompt.trim()) {
      onNotify("请输入中文策略描述，例如：MACD 金叉买入、死叉卖出、半仓", "err");
      return;
    }
    setAiBusy(true);
    try {
      const res = await api.generatePlan({
        provider,
        prompt: aiPrompt.trim(),
        model: aiModel.trim(),
        key: aiKey.trim(),
      });
      onChangePlan(res.config);
      onNotify(`AI 已翻译为严格校验的 ${res.name} 策略规则`, "ok");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "AI 策略翻译失败", "err");
    } finally {
      setAiBusy(false);
    }
  }

  function renderConditionEditor(side: "buy" | "sell", title: string, accent: string) {
    const cond = plan[side];
    const meta = studyMap.get(cond.indicator);
    const lineOptions = [
      ...(meta?.lines || []),
      ...catalog.price_lines,
    ];
    const targetOptions = [
      ...(meta?.lines || []).map((l) => ({ id: l.id, label: l.label })),
      ...(meta?.lines || []).map((l) => ({ id: `prev_${l.id}`, label: `昨日${l.label}` })),
      ...catalog.self_ma_targets,
      ...catalog.price_lines,
    ];
    const isPresetTarget = targetOptions.some((o) => o.id === cond.target);

    return (
      <div
        className="panel"
        style={{
          background: "var(--bg-surface)",
          borderColor: side === "buy" ? "rgba(16,185,129,0.28)" : "rgba(244,63,94,0.28)",
        }}
      >
        <div className="panel-header" style={{ padding: "9px 14px" }}>
          <span className="panel-title" style={{ color: accent }}>
            {title}
          </span>
          <span className="muted mono" style={{ fontSize: 11 }}>
            {meta?.parameter_hint || ""}
          </span>
        </div>
        <div className="panel-body" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          {/* Row 1: Indicator / Line / Op / Target */}
          <div style={{ display: "grid", gridTemplateColumns: "1.1fr 1fr 0.9fr 1.2fr", gap: 8 }}>
            <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span className="muted" style={{ fontSize: 11 }}>指标</span>
              <select
                className="select mono"
                value={cond.indicator}
                onChange={(e) => {
                  const m = studyMap.get(e.target.value);
                  if (!m) return;
                  const presetCond = m.preset[side];
                  updateSide(side, { ...presetCond });
                }}
              >
                {catalog.studies.map((s) => (
                  <option key={s.name} value={s.name}>
                    {s.name} ({s.group})
                  </option>
                ))}
              </select>
            </label>

            <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span className="muted" style={{ fontSize: 11 }}>左侧数据线</span>
              <select
                className="select"
                value={cond.line}
                onChange={(e) => updateSide(side, { line: e.target.value })}
              >
                {lineOptions.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.label}
                  </option>
                ))}
              </select>
            </label>

            <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span className="muted" style={{ fontSize: 11 }}>比较关系</span>
              <select
                className="select"
                value={cond.op}
                onChange={(e) => updateSide(side, { op: e.target.value as ConditionConfig["op"] })}
              >
                {catalog.ops.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.label}
                  </option>
                ))}
              </select>
            </label>

            <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span className="muted" style={{ fontSize: 11 }}>对比目标（线或数值）</span>
              <div style={{ display: "flex", gap: 4 }}>
                <input
                  className="input mono"
                  style={{ width: "100%", minWidth: 0 }}
                  value={cond.target}
                  onChange={(e) => updateSide(side, { target: e.target.value })}
                  list={`targets-${side}-${cond.indicator}`}
                  placeholder="线名或阈值如 30"
                />
                <datalist id={`targets-${side}-${cond.indicator}`}>
                  {targetOptions.map((o) => (
                    <option key={o.id} value={o.id}>
                      {o.label}
                    </option>
                  ))}
                </datalist>
              </div>
              {!isPresetTarget && (
                <span className="muted" style={{ fontSize: 10.5 }}>
                  数值阈值：{cond.target}
                </span>
              )}
            </label>
          </div>

          {/* Row 2: Typed numeric parameters */}
          {meta && meta.limits.length > 0 && (
            <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
              {meta.limits.map((lim) => (
                <label
                  key={lim.index}
                  style={{ display: "flex", alignItems: "center", gap: 6, background: "var(--bg-input)", padding: "4px 8px", borderRadius: 6, border: "1px solid var(--border-subtle)" }}
                >
                  <span className="muted" style={{ fontSize: 11 }}>
                    {lim.kind}#{lim.index + 1}
                  </span>
                  <input
                    type="number"
                    className="input mono"
                    style={{ width: 68, padding: "2px 6px", fontSize: 12 }}
                    min={lim.min}
                    max={lim.max}
                    step={lim.integer ? 1 : 0.01}
                    value={cond.params[lim.index] ?? lim.default}
                    onChange={(e) => updateParam(side, lim.index, e.target.value)}
                  />
                </label>
              ))}
            </div>
          )}
        </div>
      </div>
    );
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {/* 4 Grouped Indicator Selector Strip */}
      <div className="panel">
        <div className="panel-header">
          <div className="panel-title">
            <Sliders size={15} className="pos" />
            35 项内置 TA-Lib 指标策略库（零代码可视化搭建 · 严禁执行外部任意代码）
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <button
              type="button"
              className="btn btn-sm"
              disabled={saving || Boolean(previewErr)}
              onClick={handleSavePlan}
            >
              <Save size={13} /> {saving ? "保存中..." : "保存到策略库"}
            </button>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              disabled={running || Boolean(previewErr) || !active.is_stock}
              onClick={() => onRunPlan(plan)}
            >
              <Play size={13} /> {running ? "回测中..." : "运行核验回测"}
            </button>
            <button
              type="button"
              className={`btn btn-sm ${showAI ? "btn-primary" : ""}`}
              onClick={() => setShowAI((v) => !v)}
            >
              <Bot size={14} />
              {showAI ? "收起 AI 助手" : "AI 翻译"}
            </button>
          </div>
        </div>

        <div className="panel-body" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(4, minmax(0, 1fr))", gap: 10 }}>
            {catalog.groups.map((grp) => {
              const members = catalog.by_group[grp] || [];
              const inGroup = members.includes(plan.indicator);
              return (
                <div
                  key={grp}
                  style={{
                    background: inGroup ? "rgba(16, 185, 129, 0.08)" : "var(--bg-surface)",
                    border: `1px solid ${inGroup ? "rgba(16, 185, 129, 0.35)" : "var(--border-subtle)"}`,
                    borderRadius: "var(--radius-md)",
                    padding: "8px 10px",
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 6, fontSize: 12 }}>
                    <strong style={{ color: inGroup ? "var(--emerald-bright)" : "var(--text-primary)" }}>
                      {grp}类
                    </strong>
                    <span className="mono muted">{members.length} 项</span>
                  </div>
                  <select
                    className="select mono"
                    style={{ width: "100%" }}
                    value={inGroup ? plan.indicator : ""}
                    onChange={(e) => {
                      if (e.target.value) selectStudy(e.target.value);
                    }}
                  >
                    <option value="">选择{grp}指标...</option>
                    {members.map((name) => (
                      <option key={name} value={name}>
                        {name}
                      </option>
                    ))}
                  </select>
                </div>
              );
            })}
          </div>

          {currentStudy && (
            <div
              style={{
                display: "flex",
                flexWrap: "wrap",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 8,
                padding: "8px 12px",
                borderRadius: "var(--radius-sm)",
                background: "var(--bg-input)",
                border: "1px solid var(--border-subtle)",
                fontSize: 12,
              }}
            >
              <div>
                <strong className="mono pos">{currentStudy.name}</strong>
                <span className="muted"> · {currentStudy.hint}</span>
              </div>
              <span className="badge mono">
                {currentStudy.overlay ? "主图叠加指标" : "独立副图指标"} · 预热 ≥ {preview?.min_bars ?? "—"} 根
              </span>
            </div>
          )}

          {/* Optional Collapsible AI Assistant */}
          {showAI && (
            <div
              style={{
                padding: 12,
                borderRadius: "var(--radius-md)",
                background: "rgba(56, 189, 248, 0.06)",
                border: "1px solid rgba(56, 189, 248, 0.28)",
                display: "flex",
                flexDirection: "column",
                gap: 8,
              }}
            >
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                <span style={{ fontWeight: 600, color: "#7dd3fc", display: "flex", alignItems: "center", gap: 6 }}>
                  <Wand2 size={14} /> 自然语言转 35 指标结构化规则（JSON Schema 严格校验，不执行模型代码）
                </span>
                <div className="segmented">
                  <button
                    type="button"
                    className={provider === "deepseek" ? "active" : ""}
                    onClick={() => setProvider("deepseek")}
                  >
                    DeepSeek ({catalog.deepseek_default_model})
                  </button>
                  <button
                    type="button"
                    className={provider === "codex" ? "active" : ""}
                    onClick={() => setProvider("codex")}
                  >
                    Codex CLI
                  </button>
                </div>
              </div>
              <div style={{ display: "grid", gridTemplateColumns: "1fr 180px 220px", gap: 8 }}>
                <input
                  className="input"
                  placeholder="例如：布林带跌破下轨买入，突破中轨卖出，80%仓位"
                  value={aiPrompt}
                  onChange={(e) => setAiPrompt(e.target.value)}
                />
                <input
                  className="input mono"
                  placeholder={provider === "deepseek" ? catalog.deepseek_default_model : "默认模型"}
                  value={aiModel}
                  onChange={(e) => setAiModel(e.target.value)}
                />
                <input
                  className="input mono"
                  type="password"
                  placeholder={provider === "deepseek" ? "本次 Key（留空读环境变量）" : "Codex 无需 Key"}
                  disabled={provider === "codex"}
                  value={aiKey}
                  onChange={(e) => setAiKey(e.target.value)}
                />
              </div>
              <div style={{ display: "flex", justifyContent: "flex-end" }}>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  disabled={aiBusy}
                  onClick={handleGenerateAI}
                >
                  <Sparkles size={13} />
                  {aiBusy ? "正在生成并校验规则..." : "生成规则填入搭建器"}
                </button>
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Main Split: Left Rule Builder + Right Python Code & Saved Library */}
      <div className="grid-studio">
        <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          {renderConditionEditor("buy", "买入信号条件（收盘确认 → 次日开盘买入）", "#34d399")}
          {renderConditionEditor("sell", "卖出信号条件（收盘确认 → 次日按 T+1 卖出）", "#fb7185")}

          {/* Exposure + Live Rule Summary + Run CTA */}
          <div className="panel">
            <div className="panel-body" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 10, flex: 1 }}>
                  <span style={{ fontWeight: 600 }}>目标仓位</span>
                  <input
                    type="range"
                    min={1}
                    max={100}
                    value={plan.exposure}
                    onChange={(e) => onChangePlan({ ...plan, exposure: Number(e.target.value) })}
                    style={{ flex: 1, accentColor: "#10b981" }}
                  />
                  <span className="mono badge badge-emerald" style={{ fontSize: 13 }}>
                    {plan.exposure}%
                  </span>
                </div>
                <button type="button" className="btn btn-sm" onClick={syncBuyToSellParams}>
                  <Link2 size={13} /> 买参 → 卖参
                </button>
              </div>

              <div
                style={{
                  padding: "10px 12px",
                  borderRadius: "var(--radius-md)",
                  background: previewErr ? "var(--rose-dim)" : "rgba(16, 185, 129, 0.08)",
                  border: `1px solid ${previewErr ? "rgba(244,63,94,0.4)" : "rgba(16,185,129,0.28)"}`,
                }}
              >
                {previewErr ? (
                  <div className="neg" style={{ fontWeight: 600 }}>
                    规则校验未通过：{previewErr}
                  </div>
                ) : (
                  <>
                    <div style={{ fontWeight: 600, color: "var(--emerald-bright)" }}>
                      {preview?.name || plan.indicator}
                    </div>
                    <div style={{ marginTop: 2, fontSize: 12.5 }}>{preview?.description}</div>
                  </>
                )}
              </div>

              <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <div style={{ display: "flex", gap: 8 }}>
                  <button
                    type="button"
                    className="btn"
                    disabled={saving || Boolean(previewErr)}
                    onClick={handleSavePlan}
                  >
                    <Save size={14} /> {saving ? "保存中..." : "保存到策略库"}
                  </button>
                </div>

                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={running || Boolean(previewErr) || !active.is_stock}
                  onClick={() => onRunPlan(plan)}
                  title={!active.is_stock ? "35 指标完整核验仅支持 A 股日线，请在顶部切换 A 股或使用下方双均线模式" : ""}
                >
                  <Play size={14} />
                  {running
                    ? "正在执行 NautilusTrader 撮合 + 参数高原诊断..."
                    : active.is_stock
                      ? `在 ${active.name} (${active.symbol}) 上运行核验回测`
                      : "请先切换 A 股运行 35 指标核验"}
                </button>
              </div>
            </div>
          </div>

          {/* Multi-Market / Intraday EMA Runner */}
          <div className="panel">
            <div className="panel-header">
              <span className="panel-title">双均线全市场 / 盘中快捷引擎（支持 A 股分钟线 & 196 只港美股）</span>
              <span className="badge badge-sky mono">
                {active.name} · {active.span.period}
              </span>
            </div>
            <div className="panel-body" style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 10 }}>
              <input
                className="input"
                style={{ width: 130 }}
                value={emaName}
                onChange={(e) => setEmaName(e.target.value)}
                placeholder="策略名"
              />
              <label style={{ display: "flex", alignItems: "center", gap: 6 }}>
                <span className="muted">快线 EMA</span>
                <input
                  type="number"
                  className="input mono"
                  style={{ width: 68 }}
                  min={2}
                  max={249}
                  value={emaFast}
                  onChange={(e) => setEmaFast(Number(e.target.value))}
                />
              </label>
              <label style={{ display: "flex", alignItems: "center", gap: 6 }}>
                <span className="muted">慢线 EMA</span>
                <input
                  type="number"
                  className="input mono"
                  style={{ width: 68 }}
                  min={3}
                  max={250}
                  value={emaSlow}
                  onChange={(e) => setEmaSlow(Number(e.target.value))}
                />
              </label>
              <button
                type="button"
                className="btn btn-primary"
                style={{ marginLeft: "auto" }}
                disabled={running || emaFast >= emaSlow}
                onClick={() => onRunEma(emaName.trim() || `EMA ${emaFast}/${emaSlow}`, emaFast, emaSlow)}
              >
                <Play size={14} /> 运行当前周期回测
              </button>
            </div>
          </div>
        </div>

        {/* Right Column: Top-of-Fold Tabbed Saved Strategy Library & Live Standalone Python Export */}
        <div className="panel" style={{ display: "flex", flexDirection: "column" }}>
          <div className="panel-header">
            <div className="segmented">
              <button
                type="button"
                className={rightTab === "library" ? "active" : ""}
                onClick={() => setRightTab("library")}
              >
                <FolderOpen size={12} style={{ marginRight: 4, verticalAlign: "-2px" }} />
                已保存策略库 ({catalog.saved_plans.length})
              </button>
              <button
                type="button"
                className={rightTab === "source" ? "active" : ""}
                onClick={() => setRightTab("source")}
              >
                <Code2 size={12} style={{ marginRight: 4, verticalAlign: "-2px" }} />
                实时独立 Python 源码
              </button>
            </div>
            {rightTab === "source" ? (
              <button type="button" className="btn btn-sm" onClick={handleCopySource} disabled={!preview?.source}>
                {copied ? <Check size={13} className="pos" /> : <Copy size={13} />}
                {copied ? "已复制" : "复制源码"}
              </button>
            ) : (
              <span className="muted mono" style={{ fontSize: 11 }}>
                workspace/agent_strategies/
              </span>
            )}
          </div>

          {rightTab === "library" ? (
            <div style={{ maxHeight: 540, overflowY: "auto" }}>
              {catalog.saved_plans.length === 0 ? (
                <div className="panel-body muted" style={{ padding: 28, textAlign: "center" }}>
                  <div>暂无已保存策略</div>
                  <div style={{ fontSize: 12, marginTop: 6 }}>
                    点击左侧「保存到策略库」后，策略规则（.json）与独立可运行脚本（.py）会立即显示在此处，并保存在{" "}
                    <code className="mono">workspace/agent_strategies/</code>。
                  </div>
                </div>
              ) : (
                catalog.saved_plans.map((sp, i) => {
                  const isFresh = Boolean(sp.stem && sp.stem === lastSavedStem);
                  return (
                    <div
                      key={sp.stem || `${sp.name}-${i}`}
                      style={{
                        padding: "10px 14px",
                        borderBottom: "1px solid rgba(28,38,53,0.6)",
                        background: isFresh ? "rgba(16,185,129,0.1)" : "transparent",
                        display: "flex",
                        flexDirection: "column",
                        gap: 6,
                      }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                        <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0 }}>
                          <strong style={{ fontSize: 13 }}>{sp.name}</strong>
                          <span className="badge mono" style={{ fontSize: 10.5 }}>
                            {sp.group}
                          </span>
                          {isFresh && (
                            <span className="badge badge-emerald" style={{ fontSize: 10.5 }}>
                              刚保存
                            </span>
                          )}
                        </div>
                        <div style={{ display: "flex", gap: 5, flexShrink: 0 }}>
                          <button
                            type="button"
                            className="btn btn-sm"
                            onClick={() => {
                              onChangePlan(structuredClone(sp.config));
                              onNotify(`已载入策略：${sp.name}`, "ok");
                            }}
                          >
                            载入
                          </button>
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            disabled={running || !active.is_stock}
                            onClick={() => {
                              onChangePlan(structuredClone(sp.config));
                              onRunPlan(sp.config);
                            }}
                          >
                            <Play size={11} /> 回测
                          </button>
                          {sp.stem && (
                            <button
                              type="button"
                              className="btn btn-ghost btn-sm"
                              title="删除本地策略文件"
                              onClick={() => handleDeleteSaved(sp.stem!)}
                            >
                              <Trash2 size={12} />
                            </button>
                          )}
                        </div>
                      </div>
                      <div className="muted" style={{ fontSize: 12 }}>
                        {sp.description}
                      </div>
                      <div className="mono muted" style={{ fontSize: 11, display: "flex", justifyContent: "space-between" }}>
                        <span>{sp.file || ""}</span>
                        <span>{sp.saved_at || ""}</span>
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          ) : (
            <div className="panel-body">
              <div className="muted" style={{ fontSize: 11.5, marginBottom: 8 }}>
                以下源码与回测引擎逐行同源，可复制到任意装有 pandas / numpy / TA-Lib 的环境独立运行：
              </div>
              <pre className="code-block" style={{ maxHeight: 480 }}>
                {preview?.source || "# 正在生成对应策略的独立 Python 源码..."}
              </pre>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
