"""Causal technical studies. Inputs always use the replay's own OHLCV."""
from dataclasses import dataclass
from math import isfinite
from ..market.stocks import is_global_stock, is_stock


@dataclass(frozen=True)
class Study:
    group: str
    name: str
    args: str
    params: tuple
    labels: str
    hint_template: str
    digits: int = 2

    @property
    def hint(self):
        return self.hint_template.format(*self.params)

    @property
    def display_labels(self):
        return output_labels(self.name, self.params)


def output_labels(name, params):
    """Line identifiers stay stable in saved rules, even when their periods change."""
    if name in ("MA", "EMA"):
        return tuple(f"{name}{period}" for period in params)
    if name == "VOL":
        return ("股", *(f"{period}日均量线" for period in params))
    return tuple(INDICATORS[name].labels.split())


def study(group, name, args, params, labels, hint, digits=2):
    return Study(group, name, args, params, labels, hint, digits)


STUDIES = (
    study("动量", "RSI", "c", (14,), "RSI", "比较近期涨跌幅度，取值 0 到 100。"),
    study("动量", "MACD", "c", (12,26,9), "DIF DEA 柱", "快慢均线差、信号线及两者之差。", 5),
    study("动量", "KDJ", "hlc", (9,3,3), "K D J", "K、D 为平滑随机值，J = 3K − 2D。"),
    study("动量", "STOCH", "hlc", (14,3,0,3,0), "K D", "收盘价在近期高低区间中的相对位置。"),
    study("动量", "STOCHRSI", "c", (14,5,3,0), "K D", "用 RSI 计算随机指标。"),
    study("动量", "CCI", "hlc", (20,), "CCI", "典型价格相对于近期均值的偏离。"),
    study("动量", "WILLR", "hlc", (14,), "W%R", "收盘距离近期高点的相对幅度。"),
    study("动量", "ROC", "c", (12,), "ROC%", "相对 {0} 根之前的价格变化百分比。", 4),
    study("动量", "MOM", "c", (10,), "MOM", "当前与 {0} 根前收盘价之差。", 5),
    study("动量", "CMO", "c", (14,), "CMO", "比较上涨与下跌的累计幅度。"),
    study("动量", "PPO", "c", (12,26,1), "PPO%", "快慢指数均线的相对差值。", 4),
    study("动量", "TRIX", "c", (15,), "TRIX%", "三重指数平滑后的变化率。", 5),
    study("动量", "ULTOSC", "hlc", (7,14,28), "UO", "三个时间窗口的买入压力对比。"),
    study("趋势", "MA", "c", (5,10,20), "MA5 MA10 MA20", "三条简单移动平均线。", 5),
    study("趋势", "EMA", "c", (5,10,20), "E5 E10 E20", "三条指数移动平均线，近期权重更大。", 5),
    study("趋势", "WMA", "c", (20,), "WMA", "近期收盘价按线性递增权重加权。", 5),
    study("趋势", "DEMA", "c", (20,), "DEMA", "双重指数均线，减少平滑带来的滞后。", 5),
    study("趋势", "TEMA", "c", (14,), "TEMA", "组合一至三重指数均线。", 5),
    study("趋势", "KAMA", "c", (10,), "KAMA", "随价格方向效率调整平滑系数。", 5),
    study("趋势", "SAR", "hl", (0.02,0.2), "SAR", "抛物线转向指标。", 5),
    study("趋势", "DMI", "hlc", (14,), "+DI −DI ADX", "前两项表示方向，ADX 衡量趋势强度。"),
    study("趋势", "ADX", "hlc", (14,), "ADX", "反映趋势强度，不区分方向。"),
    study("趋势", "AROON", "hl", (25,), "下行 上行", "观察最近高点和低点出现的时间。"),
    study("趋势", "LINEARREG", "c", (14,), "回归", "滚动线性回归在当前时刻的拟合值。", 5),
    study("波动", "BOLL", "c", (20,2.,2.,0), "上轨 中轨 下轨", "中轨为均线，两侧相距两倍标准差。", 5),
    study("波动", "ATR", "hlc", (14,), "ATR", "包含跳空影响的平均真实波幅。", 5),
    study("波动", "NATR", "hlc", (14,), "NATR%", "平均真实波幅占收盘价的百分比。", 4),
    study("波动", "TRANGE", "hlc", (), "TR", "本根高低价及前收共同确定的波幅。", 5),
    study("波动", "STDDEV", "c", (20,), "标准差", "最近 {0} 根收盘价的离散程度。", 5),
    study("波动", "DONCHIAN", "hl", (20,), "上轨 中轨 下轨", "近 {0} 根最高、区间中点、最低。", 5),
    study("量能", "VOL", "v", (5,10), "股 MA5 MA10", "本根成交股数与两条均量线。", 0),
    study("量能", "OBV", "cv", (), "OBV", "按收盘涨跌方向累计成交量。", 0),
    study("量能", "MFI", "hlcv", (14,), "MFI", "结合典型价格和成交量的动量指标。"),
    study("量能", "AD", "hlcv", (), "AD", "结合收盘在价格区间的位置累计成交量。", 0),
    study("量能", "ADOSC", "hlcv", (3,10), "ADOSC", "累积派发线的快慢均线差。", 0),
)


INDICATORS = {s.name: s for s in STUDIES}

# Zero-based positions. Every output is computed, even for price-only rules.
# Only these periods support a single bar. MA type codes are not periods.
_ONE_BAR = {
    "MACD": (2,), "KDJ": (0, 1, 2), "STOCH": (0, 1, 3), "STOCHRSI": (1, 2),
    "ROC": (0,), "MOM": (0,), "ULTOSC": (0, 1, 2), "ATR": (0,), "NATR": (0,),
}
MA_TYPES = {"STOCH": (2, 4), "STOCHRSI": (3,), "BOLL": (3,), "PPO": (2,)}
ORDERED_PERIODS = {"MA": -1, "EMA": -1, "MACD": 1, "PPO": 1, "ADOSC": 1}


def _limits(name, index, default):
    if isinstance(default, float):
        return 0.0001, 100.0
    if index in MA_TYPES.get(name, ()):
        return 0, 8
    return (1 if index in _ONE_BAR.get(name, ()) else 2), 250


PARAM_LIMITS = {
    s.name: tuple(_limits(s.name, i, value) for i, value in enumerate(s.params))
    for s in STUDIES
}


def _param_kind(lo):
    if isinstance(lo, float):
        return "系数"
    return "平滑类型" if lo == 0 else "周期"


def parameter_hint(name):
    """Show the same ordered fields and constraints to the builder and the model."""
    limits = PARAM_LIMITS[name]
    if not limits:
        return "无参数"
    fields = [f"{_param_kind(lo)} {lo}–{hi}" for lo, hi in limits]
    if name in ORDERED_PERIODS:
        end = ORDERED_PERIODS[name] % len(limits)
        fields.append(f"第 1 项小于第 {end + 1} 项")
    return "，".join(fields)


def validate_params(name, params, *, from_text=False):
    """Parse tokens only for builder input. Structured plans require native numbers."""
    if params is None or (isinstance(params, (tuple, list)) and not params):
        params = INDICATORS[name].params
    limits = PARAM_LIMITS[name]
    if not isinstance(params, (tuple, list)) or len(params) != len(limits):
        raise ValueError(f"{name} 需要 {len(limits)} 个参数。")
    cleaned = []
    for i, (value, (lo, hi)) in enumerate(zip(params, limits, strict=True)):
        prefix = f"{name} 第 {i + 1} 个{_param_kind(lo)}"
        integer = isinstance(lo, int)
        types = (int,) if integer else (int, float)
        error = f"{prefix}参数需为 {lo}–{hi} 之间的{'整数' if integer else '数值'}。"
        if from_text and isinstance(value, str):
            try:
                value = type(lo)(value)
            except ValueError:
                raise ValueError(error) from None
        if type(value) not in types or not lo <= value <= hi:
            raise ValueError(error)
        cleaned.append(type(lo)(value))
    if name in ORDERED_PERIODS and cleaned[0] >= cleaned[ORDERED_PERIODS[name]]:
        if name in ("MA", "EMA"):
            raise ValueError(f"{name} 首尾周期需要满足递增。")
        raise ValueError(f"{name} 快线周期必须小于慢线周期。")
    return tuple(cleaned)


def momentum_outputs(ta, name, x, p):
    """Expose DIF/K as soon as it exists, independent of the downstream smoothing."""
    if name == "MACD":
        # Seed both EMAs at the slow lookback, as in MACD. A one-period
        # signal in MACDEXT is the identity, also for very short inputs.
        dif = ta.MACDEXT(*x, p[0], 1, p[1], 1, 1, 1)[0]
        _, signal, hist = ta.MACDEXT(*x, p[0], 1, p[1], 1, p[2], 1)
        return dif, signal, hist
    fn = getattr(ta, name)
    return fn(*x, *p[:-2], 1, 0)[0], fn(*x, *p)[1]


class Studies:
    def __init__(self, tape):
        import numpy as np
        self.scale = 100
        self.inputs = {"c": np.array([f.close for f in tape.frames], dtype=float) / self.scale}
        if tape.bars:
            for key, field in (("h", "high"), ("l", "low"), ("v", "volume")):
                if getattr(tape.bars[0], field) is not None:
                    values = np.array([getattr(b, field) for b in tape.bars], dtype=float)
                    self.inputs[key] = values if key == "v" else values / self.scale
        self.menu = [s for s in STUDIES if set(s.args) <= self.inputs.keys()]
        self.cache = {}

    def get(self, item):
        if item not in self.cache:
            self.cache[item] = self.compute(item)
        return self.cache[item]

    def compute(self, item):
        return compute_outputs(item.name, item.params, self.inputs)


def compute_outputs(name, params, inputs):
    import talib as ta
    import numpy as np
    p = validate_params(name, params)
    x = [inputs[k] for k in INDICATORS[name].args]
    if name in ("MACD", "STOCH", "STOCHRSI"):
        return momentum_outputs(ta, name, x, p)
    if name in ("MA", "EMA"):
        fn = ta.SMA if name == "MA" else ta.EMA
        return tuple(fn(x[0], n) for n in p)
    if name == "VOL":
        return x[0], ta.SMA(x[0], p[0]), ta.SMA(x[0], p[1])
    if name == "DMI":
        return tuple(fn(*x, *p) for fn in (ta.PLUS_DI, ta.MINUS_DI, ta.ADX))
    if name == "DONCHIAN":
        hi, lo = ta.MAX(x[0], *p), ta.MIN(x[1], *p)
        return hi, (hi + lo) / 2, lo
    if name == "KDJ":
        raw, _ = ta.STOCHF(*x, p[0], 1, 0)
        k, d = np.full_like(raw, np.nan), np.full_like(raw, np.nan)
        prev_k = prev_d = 50.0
        for i, v in enumerate(raw):
            if isfinite(v):
                prev_k += (v - prev_k) / p[1]
                prev_d += (prev_k - prev_d) / p[2]
                k[i], d[i] = prev_k, prev_d
        return k, d, 3 * k - 2 * d
    result = getattr(ta, "BBANDS" if name == "BOLL" else name)(*x, *p)
    return result if isinstance(result, tuple) else (result,)
