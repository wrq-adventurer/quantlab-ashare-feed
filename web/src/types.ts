export interface AdjustMode {
  id: "qfq" | "hfq" | "none";
  label: string;
  description: string;
}

export interface SpanConfig {
  period: string;
  start: string;
  end: string;
}

export interface ActiveMarket {
  market: string;
  symbol: string;
  name: string;
  region: "CN" | "HK" | "US" | "ETF";
  board: string;
  currency: string;
  is_stock: boolean;
  is_global: boolean;
  favorite: boolean;
  adjust: "qfq" | "hfq" | "none";
  adjust_label: string;
  adjust_modes: AdjustMode[];
  events_count: number;
  span: SpanConfig;
  periods: string[];
  date_limits: { min: string; max: string };
}

export interface AutoSyncState {
  enabled: boolean;
  running: boolean;
  started_at: string;
  finished_at: string;
  ashare: { ok: boolean | null; changed: boolean; message: string };
  global: { ok: boolean | null; changed: boolean; message: string };
}

export interface MarketStatus {
  ashare: {
    count: number;
    latest: string;
    directory_date: string;
    adjust_installed: boolean;
    adjust_stocks: number;
    adjust_events: number;
    adjust_updated_at: string;
    references: Record<string, { exists: boolean; size_kb: number }>;
    references_complete: boolean;
    benchmarks_latest: string;
  };
  auto_sync?: AutoSyncState;
  global: {
    total: number;
    hk_count: number;
    us_count: number;
    feeds_total: number;
    feeds_verified: number;
  };
  credentials: {
    hithink_configured: boolean;
    hithink_source: string;
    deepseek_env: boolean;
    codex_available: boolean;
  };
  errors: string[];
}

export interface ConditionConfig {
  indicator: string;
  line: string;
  op: "gt" | "lt" | "cross_up" | "cross_down";
  target: string;
  params: number[];
}

export interface PlanConfig {
  indicator: string;
  buy: ConditionConfig;
  sell: ConditionConfig;
  exposure: number;
}

export interface SerializedPlan {
  config: PlanConfig;
  indicator: string;
  group: string;
  name: string;
  description: string;
  exposure: number;
  min_bars: number;
  ema_periods: [number, number] | null;
  buy_text: string;
  sell_text: string;
  source?: string;
  stem?: string;
  file?: string;
  saved_at?: string;
}

export interface ParamLimit {
  index: number;
  kind: string;
  min: number;
  max: number;
  integer: boolean;
  default: number;
}

export interface StudyMeta {
  name: string;
  group: string;
  params: number[];
  limits: ParamLimit[];
  parameter_hint: string;
  lines: { id: string; label: string }[];
  hint: string;
  overlay: boolean;
  preset: PlanConfig;
  preset_description: string;
}

export interface EmaSpec {
  name: string;
  fast: number;
  slow: number;
}

export interface StrategyCatalog {
  groups: string[];
  by_group: Record<string, string[]>;
  ops: { id: ConditionConfig["op"]; label: string }[];
  price_lines: { id: string; label: string }[];
  self_ma_targets: { id: string; label: string }[];
  studies: StudyMeta[];
  ema_templates: EmaSpec[];
  ema_specs: EmaSpec[];
  saved_plans: SerializedPlan[];
  deepseek_default_model: string;
}

export interface BootstrapData {
  health: {
    app: string;
    version: string;
    engine_version: string;
    talib_version: string;
    workspace: string;
  };
  active: ActiveMarket;
  status: MarketStatus;
  catalog: StrategyCatalog;
  favorites: string[];
  runs_count: number;
}

export interface MarketItem {
  code: string;
  symbol: string;
  name: string;
  region: "CN" | "HK" | "US" | "ETF";
  board: string;
  currency: string;
  favorite: boolean;
  periods: string[];
  start: string;
  end: string;
  count: number;
}

export interface BarPoint {
  idx: number;
  time: string | number;
  label: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface IndicatorLine {
  id: string;
  label: string;
  kind: "line" | "histogram";
  points: { time: string | number; value: number }[];
}

export interface IndicatorSeries {
  name: string;
  group: string;
  params: number[];
  hint: string;
  overlay: boolean;
  lines: IndicatorLine[];
}

export interface CorporateActionItem {
  date: string;
  time: string | number;
  cash_div: number;
  bonus: number;
  transfer: number;
  rights: number;
  text: string;
}

export interface CandlesResponse {
  market: string;
  symbol: string;
  name: string;
  region: string;
  board: string;
  currency: string;
  favorite: boolean;
  period: string;
  periods: string[];
  adjust: string;
  date_limits: { min: string; max: string };
  is_intraday: boolean;
  latest: BarPoint | null;
  change_pct: number | null;
  bars: BarPoint[];
  actions: CorporateActionItem[];
  indicator: IndicatorSeries | null;
}

export interface EquityPoint {
  idx: number;
  time: string | number;
  label: string;
  equity: number;
  return_pct: number;
  benchmark_equity: number | null;
  benchmark_return_pct: number | null;
  index_equity: number | null;
  index_return_pct: number | null;
  drawdown_pct: number;
  shares: number;
  cash: number;
  target: number;
  fees: number;
  blocked: number;
}

export interface ChartMarker {
  idx: number;
  time: string | number;
  position: "aboveBar" | "belowBar";
  shape: "arrowUp" | "arrowDown" | "circle" | "square";
  color: string;
  text: string;
  kind: "buy" | "sell" | "event" | "action";
}

export interface LedgerEntry {
  idx: number;
  time: string | number;
  label: string;
  close: number;
  fill: { side: number; shares: number; price: number; fee: number } | null;
  messages: string[];
  actions: Record<string, unknown>[];
  shares: number;
  cash: number;
  equity: number;
  fees_paid: number;
  target: number;
}

export interface PlateauTrial {
  field: string;
  old: number;
  value: number;
  shift: number;
  plan_id: string;
  error?: string;
  return_pct?: number;
  excess_pct?: number;
  max_dd?: number;
  trades?: number;
}

export interface PlateauData {
  trials: PlateauTrial[];
  total: number;
  valid: number;
  unique_paths?: number;
  unique_win_rate?: number | null;
  cash?: number;
  unready?: number;
  median_excess_pct: number | null;
  min_excess_pct: number | null;
  win_rate: number | null;
  worst_drop_pp: number | null;
}

export interface SelectionData {
  dsr: number | null;
  n: number;
  runs: number;
  failed: number;
  probes: number;
  threshold_daily: number | null;
  reason?: string;
}

export interface TapeData {
  key: string;
  created: string;
  market: string;
  symbol: string;
  market_name: string;
  currency: string;
  span: SpanConfig;
  is_intraday: boolean;
  version: string;
  dataset: string;
  plan: SerializedPlan;
  template: EmaSpec | null;
  summary_text: string;
  metrics: {
    starting_cash: number;
    final_equity: number;
    final_cash: number;
    final_shares: number;
    pnl: number;
    return_pct: number;
    benchmark_return_pct: number | null;
    excess_pct: number | null;
    max_dd_pct: number;
    sharpe: number | null;
    information_ratio: number | null;
    trades: number;
    fees_paid: number;
    blocked: number;
    bars: number;
    start_date: string;
    end_date: string;
    market_benchmark: {
      codes?: string[];
      return_pct?: number | null;
      excess_pct?: number | null;
      max_dd?: number | null;
      covered?: number;
      bars?: number;
      reason?: string;
    } | null;
  };
  checks: { title: string; detail: string }[];
  analysis: {
    plateau?: PlateauData | null;
    selection?: SelectionData | null;
    benchmarks?: Record<string, unknown> | null;
    execution_issue?: string | null;
  };
  indicator: IndicatorSeries;
  index_code: string | null;
  bars: BarPoint[];
  equity: EquityPoint[];
  markers: ChartMarker[];
  ledger: LedgerEntry[];
  event_indices: number[];
}

export interface RunSummary {
  key: string;
  created: string;
  market: string;
  symbol: string;
  market_name: string;
  region: string;
  board: string;
  currency: string;
  is_plan: boolean;
  name: string;
  label: string;
  description: string;
  spec: Record<string, unknown>;
  span: SpanConfig;
  coverage: string[];
  count: number;
  pnl: number;
  return_pct: number;
  drawdown: number;
  fills: number;
  engine: string;
  dataset: string;
  benchmark_pct: number | null;
  excess_pct: number | null;
  curve: number[];
}

export interface CompareResponse {
  left: TapeData;
  right: TapeData;
  first_diff_idx: number | null;
  first_diff_label: string | null;
  diff_count: number;
  divergences: {
    idx: number;
    label: string;
    close: number;
    left_fill: { side: number; shares: number; price: number; fee: number } | null;
    right_fill: { side: number; shares: number; price: number; fee: number } | null;
    left_equity: number;
    right_equity: number;
    equity_delta: number;
  }[];
  delta: {
    return_pct: number | null;
    excess_pct: number | null;
    max_dd_pct: number | null;
    sharpe: number | null;
    trades: number;
    fees_paid: number | null;
  };
}

export interface OOSStatus {
  port: number;
  role: "operator" | "research" | "none";
  has_seal_token: boolean;
  has_research_token: boolean;
  connected: boolean;
  tasks: {
    task: string;
    phase: "open" | "running" | "closed";
    symbol: string;
    goal: string;
    rehearsal: boolean;
  }[];
  error: string;
}

export interface OOSTaskBundle {
  state: Record<string, unknown>;
  history: Record<string, unknown>[];
  forward: Record<string, unknown> | null;
}

export type NavTab = "market" | "studio" | "lab" | "compare" | "history" | "oos";
