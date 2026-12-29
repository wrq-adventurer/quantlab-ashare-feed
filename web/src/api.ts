import type {
  ActiveMarket,
  BootstrapData,
  CandlesResponse,
  CompareResponse,
  MarketItem,
  MarketStatus,
  OOSStatus,
  OOSTaskBundle,
  PlanConfig,
  RunSummary,
  SerializedPlan,
  StrategyCatalog,
  TapeData,
} from "./types";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const method = (init?.method || "GET").toUpperCase();
  const headers: Record<string, string> = {
    Accept: "application/json",
    ...(init?.headers as Record<string, string> | undefined),
  };
  if (method !== "GET" && method !== "HEAD") {
    headers["Content-Type"] = "application/json";
    headers["X-Assayer-Client"] = "web";
  }
  const resp = await fetch(path, { ...init, method, headers });
  const text = await resp.text();
  let data: unknown = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = null;
  }
  if (!resp.ok) {
    const detail =
      data && typeof data === "object" && "detail" in data
        ? String((data as { detail: unknown }).detail)
        : `请求失败（HTTP ${resp.status}）`;
    throw new Error(detail);
  }
  return data as T;
}

export const api = {
  bootstrap: () => request<BootstrapData>("/api/bootstrap"),

  markets: (params: { q?: string; region?: string; limit?: number; offset?: number } = {}) => {
    const sp = new URLSearchParams();
    if (params.q) sp.set("q", params.q);
    if (params.region) sp.set("region", params.region);
    if (params.limit) sp.set("limit", String(params.limit));
    if (params.offset) sp.set("offset", String(params.offset));
    return request<{ total: number; offset: number; limit: number; items: MarketItem[] }>(
      `/api/markets?${sp.toString()}`,
    );
  },

  candles: (
    code: string,
    params: { period?: string; start?: string; end?: string; adjust?: string; tail?: number; indicator?: string } = {},
  ) => {
    const sp = new URLSearchParams();
    if (params.period) sp.set("period", params.period);
    if (params.start) sp.set("start", params.start);
    if (params.end) sp.set("end", params.end);
    if (params.adjust) sp.set("adjust", params.adjust);
    if (params.tail) sp.set("tail", String(params.tail));
    if (params.indicator) sp.set("indicator", params.indicator);
    return request<CandlesResponse>(`/api/markets/${encodeURIComponent(code)}/candles?${sp.toString()}`);
  },

  updateSettings: (payload: {
    market?: string;
    period?: string;
    start?: string;
    end?: string;
    adjust?: string;
  }) =>
    request<ActiveMarket>("/api/workspace/settings", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  toggleFavorite: (code: string) =>
    request<{ code: string; favorite: boolean; favorites: string[] }>(
      `/api/markets/${encodeURIComponent(code)}/favorite`,
      { method: "POST", body: "{}" },
    ),

  syncStatus: () => request<{ auto_sync: MarketStatus["auto_sync"]; status: MarketStatus }>("/api/sync/status"),

  syncAshare: () =>
    request<{ ok: boolean; changed: boolean; message: string; status: MarketStatus }>("/api/sync/ashare", {
      method: "POST",
      body: "{}",
    }),

  syncGlobal: (force = false) =>
    request<{ ok: boolean; complete: boolean; message: string; status: MarketStatus }>("/api/sync/global", {
      method: "POST",
      body: JSON.stringify({ force }),
    }),

  catalog: () => request<StrategyCatalog>("/api/strategies/catalog"),

  previewPlan: (config: PlanConfig) =>
    request<SerializedPlan>("/api/strategies/preview-plan", {
      method: "POST",
      body: JSON.stringify({ config }),
    }),

  savePlan: (config: PlanConfig) =>
    request<{ stem: string; file: string; plan: SerializedPlan }>("/api/strategies/save-plan", {
      method: "POST",
      body: JSON.stringify({ config }),
    }),

  deleteSavedPlan: (stem: string) =>
    request<{ deleted: string }>(`/api/strategies/saved/${encodeURIComponent(stem)}`, {
      method: "DELETE",
    }),

  generatePlan: (payload: { provider: "deepseek" | "codex"; prompt: string; model?: string; key?: string }) =>
    request<SerializedPlan>("/api/strategies/generate", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  backtestPlan: (payload: {
    config: PlanConfig;
    market?: string;
    start?: string;
    end?: string;
    adjust?: string;
    save?: boolean;
  }) =>
    request<{ result: RunSummary; tape: TapeData }>("/api/backtest/plan", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  backtestEma: (payload: {
    name: string;
    fast: number;
    slow: number;
    market?: string;
    period?: string;
    start?: string;
    end?: string;
    adjust?: string;
    save?: boolean;
  }) =>
    request<{ result: RunSummary; tape: TapeData }>("/api/backtest/ema", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  runs: (market?: string) => {
    const sp = market ? `?market=${encodeURIComponent(market)}` : "";
    return request<{ total: number; runs: RunSummary[]; matching: RunSummary[]; examples: RunSummary[] }>(
      `/api/runs${sp}`,
    );
  },

  runDetail: (key: string) => request<TapeData>(`/api/runs/${encodeURIComponent(key)}`),

  compare: (left_key: string, right_key: string) =>
    request<CompareResponse>("/api/compare", {
      method: "POST",
      body: JSON.stringify({ left_key, right_key }),
    }),

  oosStatus: () => request<OOSStatus>("/api/oos/status"),

  oosTask: (task: string) => request<OOSTaskBundle>(`/api/oos/tasks/${encodeURIComponent(task)}`),

  oosResearch: (task: string, plan: PlanConfig, phase: "dev" | "validation") =>
    request<Record<string, unknown>>(`/api/oos/tasks/${encodeURIComponent(task)}/research`, {
      method: "POST",
      body: JSON.stringify({ plan, phase }),
    }),

  oosSubmit: (task: string, attempt: number) =>
    request<Record<string, unknown>>(`/api/oos/tasks/${encodeURIComponent(task)}/submit`, {
      method: "POST",
      body: JSON.stringify({ attempt, confirm: true }),
    }),

  oosRegister: (task: string) =>
    request<Record<string, unknown>>(`/api/oos/tasks/${encodeURIComponent(task)}/register`, {
      method: "POST",
      body: JSON.stringify({ confirm: true }),
    }),

  oosReplay: (task: string, attempt: number) =>
    request<TapeData>(`/api/oos/tasks/${encodeURIComponent(task)}/replay/${attempt}`),
};
