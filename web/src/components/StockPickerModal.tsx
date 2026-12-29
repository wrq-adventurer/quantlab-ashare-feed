import { useEffect, useState } from "react";
import { Search, Star, X } from "lucide-react";
import { api } from "../api";
import type { MarketItem } from "../types";

interface StockPickerModalProps {
  open: boolean;
  activeMarket: string;
  onClose: () => void;
  onSelect: (code: string) => void;
  onToggleFavorite: (code: string) => Promise<void>;
}

const REGIONS = [
  { id: "all", label: "全部标的" },
  { id: "fav", label: "我的自选" },
  { id: "cn", label: "A 股" },
  { id: "hk", label: "港股" },
  { id: "us", label: "美股" },
];

export function StockPickerModal({
  open,
  activeMarket,
  onClose,
  onSelect,
  onToggleFavorite,
}: StockPickerModalProps) {
  const [q, setQ] = useState("");
  const [region, setRegion] = useState("all");
  const [items, setItems] = useState<MarketItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    const timer = window.setTimeout(() => {
      api
        .markets({ q, region, limit: 80 })
        .then((res) => {
          if (!cancelled) {
            setItems(res.items);
            setTotal(res.total);
          }
        })
        .catch(() => {
          if (!cancelled) setItems([]);
        })
        .finally(() => {
          if (!cancelled) setLoading(false);
        });
    }, 90);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [open, q, region]);

  if (!open) return null;

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" onClick={(e) => e.stopPropagation()}>
        <div className="panel-header">
          <div style={{ display: "flex", alignItems: "center", gap: 8, flex: 1 }}>
            <Search size={16} className="muted" />
            <input
              autoFocus
              className="input"
              style={{ flex: 1, border: "none", background: "transparent", padding: "2px 4px", fontSize: 14 }}
              placeholder="搜索代码或名称：600519 / 宁德时代 / 0700.HK / NVDA / AAPL..."
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
          </div>
          <button type="button" className="btn btn-ghost btn-sm" onClick={onClose}>
            <X size={15} />
          </button>
        </div>

        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            padding: "8px 16px",
            borderBottom: "1px solid var(--border-subtle)",
            background: "var(--bg-surface)",
          }}
        >
          <div className="segmented">
            {REGIONS.map((r) => (
              <button key={r.id} type="button" className={region === r.id ? "active" : ""} onClick={() => setRegion(r.id)}>
                {r.label}
              </button>
            ))}
          </div>
          <span className="muted mono" style={{ fontSize: 11.5 }}>
            {loading ? "检索中..." : `匹配 ${total.toLocaleString()} 只标的`}
          </span>
        </div>

        <div style={{ overflowY: "auto", maxHeight: "56vh" }}>
          <table className="data-table">
            <thead>
              <tr>
                <th style={{ width: 34 }}></th>
                <th>代码</th>
                <th>名称</th>
                <th>板块 / 币种</th>
                <th>本地周期</th>
                <th className="num-col">覆盖区间</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr
                  key={item.code}
                  className="clickable"
                  style={item.code === activeMarket ? { background: "rgba(16, 185, 129, 0.1)" } : undefined}
                  onClick={() => {
                    onSelect(item.code);
                    onClose();
                  }}
                >
                  <td
                    onClick={async (e) => {
                      e.stopPropagation();
                      if (item.region !== "CN") return;
                      await onToggleFavorite(item.code);
                      setItems((prev) =>
                        prev.map((x) => (x.code === item.code ? { ...x, favorite: !x.favorite } : x)),
                      );
                    }}
                  >
                    {item.region === "CN" ? (
                      <Star
                        size={14}
                        fill={item.favorite ? "#f59e0b" : "none"}
                        color={item.favorite ? "#f59e0b" : "#475569"}
                      />
                    ) : (
                      <span className="muted">·</span>
                    )}
                  </td>
                  <td className="mono" style={{ fontWeight: 600 }}>
                    {item.symbol}
                  </td>
                  <td>{item.name}</td>
                  <td>
                    <span className={`badge ${item.region === "CN" ? "badge-emerald" : "badge-sky"}`}>
                      {item.board} · {item.currency}
                    </span>
                  </td>
                  <td className="mono muted" style={{ fontSize: 11.5 }}>
                    {item.periods.join(" / ")}
                  </td>
                  <td className="num-col muted" style={{ fontSize: 11.5 }}>
                    {item.start && item.end ? `${item.start} → ${item.end}` : "—"}
                  </td>
                </tr>
              ))}
              {!loading && items.length === 0 && (
                <tr>
                  <td colSpan={6} style={{ textAlign: "center", padding: 30 }} className="muted">
                    未找到匹配的本地行情标的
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
