"""35 TA-Lib indicator strategy rules. Provider text is never executed as Python."""
from dataclasses import dataclass, replace
from datetime import datetime
from functools import lru_cache
import json
from math import isfinite
from pathlib import Path
from uuid import uuid4

import numpy as np
import pandas as pd

from . import APP_NAME
from .indicators import (INDICATORS, ORDERED_PERIODS, PARAM_LIMITS, STUDIES,
                         compute_outputs, output_labels, validate_params)

GROUPS = ("动量", "趋势", "波动", "量能")
BY_GROUP = {g: tuple(s.name for s in STUDIES if s.group == g) for g in GROUPS}

OPS = {
    "gt": "大于",
    "lt": "小于",
    "cross_up": "上穿",
    "cross_down": "下穿",
}
SELF_MA_TARGETS = {"ma5": 5, "ma10": 10, "ma20": 20, "ma60": 60}
PRICE_LINES = ("close", "open", "high", "low", "volume")
LINE_LABELS = {
    "close": "收盘价", "open": "开盘价", "high": "最高价", "low": "最低价", "volume": "成交量",
    "ma5": "自身5日均线", "ma10": "自身10日均线", "ma20": "自身20日均线", "ma60": "自身60日均线",
}


def indicator_lines(name: str) -> tuple[str, ...]:
    """Return the named output lines of one of the 35 TA-Lib studies."""
    return tuple(INDICATORS[name].labels.split())


def _is_num_target(target: str) -> bool:
    try:
        val = float(target)
    except (TypeError, ValueError):
        return False
    return isfinite(val) and -1e9 <= val <= 1e9


def compute_indicator(df: pd.DataFrame, name: str, params: tuple | None = None) -> dict[str, pd.Series]:
    """Compute one of the 35 TA-Lib studies causally on daily OHLCV DataFrame."""
    inputs = {
        "o": df["open"].to_numpy(dtype=float),
        "h": df["high"].to_numpy(dtype=float),
        "l": df["low"].to_numpy(dtype=float),
        "c": df["close"].to_numpy(dtype=float),
        "v": df["volume"].to_numpy(dtype=float),
    }
    arrays = compute_outputs(name, params, inputs)
    labels = indicator_lines(name)
    return {label: pd.Series(arr, index=df.index, dtype=float)
            for label, arr in zip(labels, arrays)}


@lru_cache(maxsize=4096)
def _line_bars(name, params, line):
    """History through the first defined value of the selected output, including that bar."""
    from talib import abstract

    if line in PRICE_LINES or _is_num_target(line):
        return 1
    index = indicator_lines(name).index(line)
    if name in ("MA", "EMA", "VOL"):
        if name == "VOL" and not index:
            return 1
        params = (params[index - (name == "VOL")],)
        name = "EMA" if name == "EMA" else "SMA"
    elif name == "DMI":
        name = ("PLUS_DI", "MINUS_DI", "ADX")[index]
    elif name == "MACD":
        name, params = "MACDEXT", (params[0], 1, params[1], 1, params[2] if index else 1, 1)
    elif name in ("STOCH", "STOCHRSI") and index == 0:
        params = (*params[:-2], 1, 0)
    elif name == "KDJ":
        name, params = "STOCHF", (params[0], 1, 0)
    elif name == "DONCHIAN":
        name = "MAX"
    elif name == "BOLL":
        name = "BBANDS"
    func = abstract.Function(name)
    func.set_parameters(dict(zip(func.parameters, params)))
    if func.lookback < 0:
        raise ValueError(f"{name} 参数无法计算有效预热长度")
    return func.lookback + 1


def _operands(df, line, target, series_map):
    left = df[line].astype(float) if line in PRICE_LINES else series_map[line]
    if target in PRICE_LINES:
        right = df[target].astype(float)
    elif target in series_map:
        right = series_map[target]
    elif target.startswith("prev_"):
        right = series_map[target[5:]].shift(1)
    elif target in SELF_MA_TARGETS:
        right = left.rolling(SELF_MA_TARGETS[target]).mean()
    else:
        right = pd.Series(float(target), index=df.index, dtype=float)
    return left, right


def _ready(op, left, right):
    valid = np.isfinite(left) & np.isfinite(right)
    if op.startswith("cross_"):
        valid &= valid.shift(1, fill_value=False)
    return valid


def _compare(op, left, right):
    if op == "gt":
        return left > right
    if op == "lt":
        return left < right
    if op == "cross_up":
        return (left.shift(1) <= right.shift(1)) & (left > right)
    if op == "cross_down":
        return (left.shift(1) >= right.shift(1)) & (left < right)
    raise ValueError(f"不支持的比较关系：{op}。")


def _condition_fields(data):
    if not isinstance(data, dict):
        raise ValueError("条件必须是对象。")
    allowed = {"indicator", "line", "op", "target", "params"}
    if set(data) - allowed:
        raise ValueError("条件包含不支持的字段。")
    if "params" in data and not isinstance(data["params"], (list, tuple)):
        raise ValueError("指标参数必须是数组。")
    target = data.get("target")
    if type(target) in (int, float):
        target = str(target)
    return data.get("indicator"), data.get("line"), data.get("op"), target, data.get("params", ())


def _condition_params(indicator, line, op, target, params):
    if type(indicator) is not str or indicator not in INDICATORS:
        raise ValueError(f"不支持的指标：{indicator}。请从 35 项内置指标中选择。")
    lines = indicator_lines(indicator)
    if type(line) is not str or (line not in lines and line not in PRICE_LINES):
        raise ValueError(f"{indicator} 不包含数据线：{line}。")
    if type(op) is not str or op not in OPS:
        raise ValueError(f"不支持的比较关系：{op}。")
    if type(target) is not str or not target.strip():
        raise ValueError("对比目标不能为空。")
    valid_prev = {f"prev_{lb}" for lb in lines}
    ok_target = (
        target in lines
        or target in PRICE_LINES
        or target in SELF_MA_TARGETS
        or target in valid_prev
        or _is_num_target(target)
    )
    if not ok_target:
        raise ValueError(f"{indicator} 不支持的对比目标：{target}。")
    return validate_params(indicator, params)


def _plan_fields(data):
    if not isinstance(data, dict):
        raise ValueError("策略配置必须是 JSON 对象。")
    if data.get("indicator") == "unsupported":
        raise ValueError("当前 35 项指标规则还不能表达这个需求，请改用更具体的指标条件。")
    allowed = {"indicator", "buy", "sell", "exposure"}
    if set(data) - allowed:
        raise ValueError("策略配置包含不支持的字段。")
    return data.get("indicator"), data.get("buy"), data.get("sell"), data.get("exposure")


def _validate_plan(indicator, exposure):
    if type(indicator) is not str or indicator not in INDICATORS:
        raise ValueError(f"不支持的主指标：{indicator}。")
    if type(exposure) is not int or not (1 <= exposure <= 100):
        raise ValueError("仓位必须是 1–100 之间的整数百分比。")


@dataclass(frozen=True)
class Condition:
    indicator: str
    line: str
    op: str
    target: str
    params: tuple = ()

    def __post_init__(self):
        cleaned = _condition_params(self.indicator, self.line, self.op, self.target, self.params)
        object.__setattr__(self, "params", cleaned)

    def display_name(self, token: str) -> str:
        if token in LINE_LABELS:
            return LINE_LABELS[token]
        if token.startswith("prev_"):
            return "昨日" + self.display_name(token[5:])
        lines = indicator_lines(self.indicator)
        if token in lines:
            return output_labels(self.indicator, self.params)[lines.index(token)]
        return token

    def describe(self) -> str:
        left = self.display_name(self.line)
        right = self.display_name(self.target)
        if self.line not in PRICE_LINES and self.indicator not in ("MA", "EMA", "VOL") and left != self.indicator:
            left = f"{self.indicator}.{left}"
        return f"{left} {OPS[self.op]} {right}"

    def min_bars(self) -> int:
        left = _line_bars(self.indicator, self.params, self.line)
        if self.target in SELF_MA_TARGETS:
            right = left + SELF_MA_TARGETS[self.target] - 1
        else:
            right = _line_bars(self.indicator, self.params, self.target.removeprefix("prev_"))
            right += self.target.startswith("prev_")
        return max(left, right) + self.op.startswith("cross_")

    def operands(self, df: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
        series_map = compute_indicator(df, self.indicator, self.params)
        return _operands(df, self.line, self.target, series_map)

    def evaluate(self, df: pd.DataFrame) -> pd.Series:
        return self.matches(*self.operands(df))

    def ready(self, left: pd.Series, right: pd.Series) -> pd.Series:
        return _ready(self.op, left, right)

    def matches(self, left: pd.Series, right: pd.Series) -> pd.Series:
        return self.ready(left, right) & self._compare(left, right)

    def _compare(self, left, right):
        return _compare(self.op, left, right)

    def to_dict(self) -> dict:
        return {
            "indicator": self.indicator,
            "line": self.line,
            "op": self.op,
            "target": self.target,
            "params": list(self.params),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Condition":
        return cls(*_condition_fields(data))


def _hold(buy: pd.Series, sell: pd.Series) -> pd.Series:
    state = pd.Series(float("nan"), index=buy.index)
    state[buy] = 1.0
    state[sell] = 0.0
    return state.ffill().fillna(0.0)


@dataclass(frozen=True)
class Plan:
    indicator: str
    buy: Condition
    sell: Condition
    exposure: int = 100

    def __post_init__(self):
        _validate_plan(self.indicator, self.exposure)
        if not isinstance(self.buy, Condition) or not isinstance(self.sell, Condition):
            raise ValueError("买入和卖出条件格式不正确。")

    @property
    def group(self) -> str:
        return INDICATORS[self.indicator].group

    @property
    def study(self):
        study = INDICATORS[self.indicator]
        for condition in (self.buy, self.sell):
            if condition.indicator == study.name:
                return replace(study, params=condition.params)
        return study

    @property
    def min_bars(self) -> int:
        """Completed bars needed BEFORE the first scored open."""
        return max(self.buy.min_bars(), self.sell.min_bars())

    def _inputs(self, frame):
        buy, sell = self.buy.operands(frame), self.sell.operands(frame)
        ready = self.buy.ready(*buy) & self.sell.ready(*sell)
        return ready, buy, sell

    def signals(self, frame):
        """Gate both decisions before carrying state, including throughout warm-up."""
        ready, buy, sell = self._inputs(frame)
        return ((*buy, ready & self.buy._compare(*buy)),
                (*sell, ready & self.sell._compare(*sell)))

    def require_ready(self, frame, start=0, *, unit="日线"):
        available = start if start else len(frame) - 1
        if available < self.min_bars or start >= len(frame):
            raise ValueError(f"样本过短，首次交易前至少需要 {self.min_bars} 根有效{unit}。")
        ready, _, _ = self._inputs(frame)
        usable = ready.shift(1, fill_value=False).iloc[start:]
        if not usable.any() or (start and not usable.iloc[0]):
            raise ValueError("指标预热不足，计分开盘前缺少有效买卖条件")
        return int(usable.sum())

    @property
    def ema_periods(self) -> tuple[int, int] | None:
        """If this plan is a pure 100% EMA crossover, return (fast, slow) for workbench transfer."""
        if (self.indicator == "EMA" and self.exposure == 100
                and self.buy.indicator == "EMA" and self.sell.indicator == "EMA"
                and self.buy.op == "gt" and self.sell.op == "lt"
                and self.buy.line == self.sell.line and self.buy.target == self.sell.target
                and self.buy.params == self.sell.params):
            lines = indicator_lines("EMA")
            if self.buy.line in lines and self.buy.target in lines:
                f = self.buy.params[lines.index(self.buy.line)]
                s = self.buy.params[lines.index(self.buy.target)]
                if 2 <= f < s <= 250:
                    return (f, s)
        return None

    @property
    def name(self) -> str:
        def label(rule):
            text = ",".join(map(str, rule.params))
            return f"{rule.indicator}({text})" if text else rule.indicator

        head = label(self.buy)
        if head != label(self.sell):
            head = f"买 {head} / 卖 {label(self.sell)}"
        return f"{head} · {self.exposure}%"

    @property
    def label(self) -> str:
        return self.name

    @property
    def description(self) -> str:
        return f"买入：{self.buy.describe()}；卖出：{self.sell.describe()}。"

    def function(self, df: pd.DataFrame) -> pd.Series:
        buy, sell = self.signals(df)
        signal = _hold(buy[2], sell[2])
        return signal.shift(1).fillna(0.0) * (self.exposure / 100.0)

    def to_dict(self) -> dict:
        return {
            "indicator": self.indicator,
            "buy": self.buy.to_dict(),
            "sell": self.sell.to_dict(),
            "exposure": self.exposure,
        }

    def source(self) -> str:
        """Build a standalone strategy from the same functions used for evaluation."""
        cfg = json.dumps(self.to_dict(), ensure_ascii=False, indent=2)
        return f'''# {APP_NAME} · 35 项 TA-Lib 指标策略（收盘信号于下一交易日开盘生效）
from math import isfinite
from types import SimpleNamespace

import numpy as np
import pandas as pd

NAME = {self.name!r}
DESCRIPTION = {self.description!r}
CONFIG = {cfg}

{_export_runtime()}
'''

    def save(self, root) -> Path:
        from .file_io import write_json, write_text

        folder = Path(root) / "agent_strategies"
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        slug = self.indicator.lower()
        stem = f"{stamp}-{slug}-{self.exposure}p-{uuid4().hex[:6]}"
        path = folder / f"{stem}.py"
        write_text(path, self.source())
        try:
            write_json(path.with_suffix(".json"), self.to_dict())
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return path


@lru_cache(maxsize=1)
def _export_runtime():
    """Embed only project-owned calculations. Exported scripts need no Assayer installation."""
    from inspect import getsource
    from .indicators import _param_kind, momentum_outputs

    specs = "\n".join(
        f"    {s.name!r}: SimpleNamespace(args={s.args!r}, labels={s.labels!r}, params={s.params!r}),"
        for s in STUDIES
    )
    functions = (_param_kind, validate_params, momentum_outputs, compute_outputs, indicator_lines,
                 _is_num_target, _condition_fields, _condition_params, _plan_fields, _validate_plan,
                 compute_indicator, _operands, _ready, _compare, _hold)
    try:
        calculations = "\n\n\n".join(getsource(fn).rstrip() for fn in functions)
    except (OSError, TypeError) as exc:
        raise ValueError("无法读取本地指标计算源码，未生成策略。") from exc
    return f'''INDICATORS = {{
{specs}
}}
PARAM_LIMITS = {PARAM_LIMITS!r}
ORDERED_PERIODS = {ORDERED_PERIODS!r}
SELF_MA_TARGETS = {SELF_MA_TARGETS!r}
PRICE_LINES = {PRICE_LINES!r}
OPS = {tuple(OPS)!r}


{calculations}


def _eval_cond(df, fields, params):
    name, line, op, target, _ = fields
    values = compute_indicator(df, name, params)
    left, right = _operands(df, line, target, values)
    return _ready(op, left, right), _compare(op, left, right)


def generate_positions(df: pd.DataFrame) -> pd.Series:
    indicator, buy, sell, exposure = _plan_fields(CONFIG)
    _validate_plan(indicator, exposure)
    buy, sell = _condition_fields(buy), _condition_fields(sell)
    buy_params, sell_params = _condition_params(*buy), _condition_params(*sell)
    buy_ready, buy_signal = _eval_cond(df, buy, buy_params)
    sell_ready, sell_signal = _eval_cond(df, sell, sell_params)
    ready = buy_ready & sell_ready
    signal = _hold(ready & buy_signal, ready & sell_signal)
    return signal.shift(1).fillna(0.0) * (exposure / 100.0)'''


def _p(ind: str, b_line: str, b_op: str, b_tgt: str,
       s_line: str, s_op: str, s_tgt: str,
       params: tuple = (), exposure: int = 50) -> Plan:
    return Plan(
        indicator=ind,
        buy=Condition(ind, b_line, b_op, b_tgt, params),
        sell=Condition(ind, s_line, s_op, s_tgt, params),
        exposure=exposure,
    )


# Default runnable strategy for every one of the 35 TA-Lib studies
PRESETS: dict[str, Plan] = {
    # 动量 (13)
    "RSI": _p("RSI", "RSI", "cross_up", "30", "RSI", "cross_up", "70"),
    "MACD": _p("MACD", "DIF", "cross_up", "DEA", "DIF", "cross_down", "DEA"),
    "KDJ": _p("KDJ", "K", "cross_up", "D", "K", "cross_down", "D"),
    "STOCH": _p("STOCH", "K", "cross_up", "D", "K", "cross_down", "D"),
    "STOCHRSI": _p("STOCHRSI", "K", "cross_up", "D", "K", "cross_down", "D"),
    "CCI": _p("CCI", "CCI", "cross_up", "-100", "CCI", "cross_down", "100"),
    "WILLR": _p("WILLR", "W%R", "cross_up", "-80", "W%R", "cross_down", "-20"),
    "ROC": _p("ROC", "ROC%", "cross_up", "0", "ROC%", "cross_down", "0"),
    "MOM": _p("MOM", "MOM", "cross_up", "0", "MOM", "cross_down", "0"),
    "CMO": _p("CMO", "CMO", "cross_up", "-50", "CMO", "cross_down", "50"),
    "PPO": _p("PPO", "PPO%", "cross_up", "0", "PPO%", "cross_down", "0"),
    "TRIX": _p("TRIX", "TRIX%", "cross_up", "0", "TRIX%", "cross_down", "0"),
    "ULTOSC": _p("ULTOSC", "UO", "cross_up", "30", "UO", "cross_up", "70"),
    # 趋势 (11)
    "MA": _p("MA", "MA5", "gt", "MA20", "MA5", "lt", "MA20", (5, 10, 20), 80),
    "EMA": _p("EMA", "E5", "gt", "E20", "E5", "lt", "E20", (8, 15, 30), 100),
    "WMA": _p("WMA", "close", "cross_up", "WMA", "close", "cross_down", "WMA"),
    "DEMA": _p("DEMA", "close", "cross_up", "DEMA", "close", "cross_down", "DEMA"),
    "TEMA": _p("TEMA", "close", "cross_up", "TEMA", "close", "cross_down", "TEMA"),
    "KAMA": _p("KAMA", "close", "cross_up", "KAMA", "close", "cross_down", "KAMA"),
    "SAR": _p("SAR", "close", "gt", "SAR", "close", "lt", "SAR"),
    "DMI": _p("DMI", "+DI", "cross_up", "−DI", "+DI", "cross_down", "−DI"),
    "ADX": _p("ADX", "ADX", "cross_up", "25", "ADX", "cross_down", "20"),
    "AROON": _p("AROON", "上行", "cross_up", "下行", "上行", "cross_down", "下行"),
    "LINEARREG": _p("LINEARREG", "close", "gt", "回归", "close", "lt", "回归"),
    # 波动 (6)
    "BOLL": _p("BOLL", "close", "lt", "下轨", "close", "gt", "中轨"),
    "ATR": _p("ATR", "ATR", "cross_up", "ma20", "ATR", "cross_down", "ma20"),
    "NATR": _p("NATR", "NATR%", "cross_up", "ma20", "NATR%", "cross_down", "ma20"),
    "TRANGE": _p("TRANGE", "TR", "cross_up", "ma20", "TR", "cross_down", "ma20"),
    "STDDEV": _p("STDDEV", "标准差", "cross_up", "ma20", "标准差", "cross_down", "ma20"),
    "DONCHIAN": _p("DONCHIAN", "close", "gt", "prev_上轨", "close", "lt", "prev_下轨"),
    # 量能 (5)
    "VOL": _p("VOL", "MA5", "cross_up", "MA10", "MA5", "cross_down", "MA10"),
    "OBV": _p("OBV", "OBV", "cross_up", "ma20", "OBV", "cross_down", "ma20"),
    "MFI": _p("MFI", "MFI", "cross_up", "20", "MFI", "cross_down", "80"),
    "AD": _p("AD", "AD", "cross_up", "ma20", "AD", "cross_down", "ma20"),
    "ADOSC": _p("ADOSC", "ADOSC", "cross_up", "0", "ADOSC", "cross_down", "0"),
}


def parse_plan(content: str) -> Plan:
    if not isinstance(content, str) or len(content) > 8192:
        raise ValueError("策略配置为空或过长。")
    try:
        data = json.loads(content)
    except ValueError:
        raise ValueError("策略配置不是有效的 JSON 对象。") from None
    indicator, buy, sell, exposure = _plan_fields(data)
    return Plan(indicator, Condition.from_dict(buy), Condition.from_dict(sell), exposure)


def saved_plans(root):
    folder = Path(root) / "agent_strategies"
    if not folder.is_dir():
        return
    for path in sorted(folder.glob("*.json"), reverse=True):
        if path.stat().st_size <= 8192:
            try:
                yield parse_plan(path.read_text(encoding="utf8"))
            except (OSError, ValueError):
                continue
