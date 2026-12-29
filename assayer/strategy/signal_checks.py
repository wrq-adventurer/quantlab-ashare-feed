"""Causal signal checks and repeatability across stocks."""
import hashlib

import numpy as np
import pandas as pd


def _first_diff(base: pd.Series, other: pd.Series,
                upto: int) -> int | None:
    """base[0..upto] 与 other[0..upto] 第一个不一致的位置, 无则 None。"""
    a = base.iloc[:upto + 1].values
    b = other.iloc[:upto + 1].values
    bad = np.where(~np.isclose(a, b, atol=1e-9, equal_nan=True))[0]
    return int(bad[0]) if len(bad) else None


def _positions_raw(fn, df: pd.DataFrame) -> pd.Series:
    """检查策略的原始仓位序列，保留越界值与缺失值供检查。"""
    out = fn(df.copy())
    return pd.Series(np.asarray(out, dtype=float), index=df.index)


def gate_no_peek(fn, df: pd.DataFrame, n_cutpoints: int = 5,
                 seed: int = 20261216) -> tuple[bool, str]:
    """未偷看未来: 随机切点上扰动价格列 / 截断数据, 历史仓位不许变。

    扰动开高低收和成交量，覆盖使用多列行情的策略。
    """
    base = _positions_raw(fn, df)
    rng = np.random.default_rng(seed)
    candidates = (np.arange(100, len(df) - 50) if len(df) >= 150 + n_cutpoints
                  else np.arange(1, len(df)))
    if not len(candidates):
        return False, "数据不足，无法进行扰动检查"
    checkpoints = sorted(rng.choice(candidates, size=min(n_cutpoints, len(candidates)),
                                    replace=False).tolist())
    for t in checkpoints:
        for factor in (3.0, 0.3):
            perturbed = df.copy()
            perturbed["volume"] = perturbed["volume"].astype(float)
            perturbed.loc[perturbed.index[t:], ["open", "high", "low", "close", "volume"]] *= factor
            bad = _first_diff(base, _positions_raw(fn, perturbed), t)
            if bad is not None:
                return False, (f"把 {df['date'].iloc[t].date()} 之后的价格"
                               f"{'放大3倍' if factor > 1 else '缩小到0.3倍'}后, "
                               f"{df['date'].iloc[bad].date()} 的仓位变了 — 用了未来数据")
        bad = _first_diff(base, _positions_raw(fn, df.iloc[:t + 1]), t)
        if bad is not None:
            return False, (f"只给到 {df['date'].iloc[t].date()} 的数据重跑, "
                           f"{df['date'].iloc[bad].date()} 的仓位变了 — "
                           f"仓位依赖未来样本 (len/全局统计量偷看)")
    return True, "扰动/截断未来数据后历史仓位不变"


def gate_other_market(fn, df: pd.DataFrame) -> tuple[bool, str]:
    """用另一只股票检查可复现性、仓位范围和缺失值。"""
    pos1 = _positions_raw(fn, df)
    pos2 = _positions_raw(fn, df)
    h = lambda p: hashlib.sha256(np.round(p.values, 10).tobytes()).hexdigest()
    if h(pos1) != h(pos2):
        return False, "跑两遍结果不一致, 不可复现 (是不是用了没固定种子的随机数?)"
    if pos1.isna().any():
        return False, "仓位含 NaN, 预热期记得 fillna(0)"
    if pos1.abs().max() > 1.0 + 1e-9 or pos1.min() < -1e-9:
        return False, f"仓位越界 [{pos1.min():.2f}, {pos1.max():.2f}], 只允许 0~1"
    return True, "对照股票的结果可复现，仓位合法"
