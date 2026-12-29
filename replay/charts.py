"""Terminal charts. Each column is tied to a bar, even while zoomed out."""
from rich.text import Text

WHITE = "#eef2f5"
BASE = "#bec5cd"
MUTED = "#8b959f"
LINE = "#343b43"
GRID = "#272c32"
GREEN = "#5cdbab"
RED = "#fc7d83"
GOLD = "#f1c478"
INK = "#090b0d"
PANEL = "#15191d"
TAG = "#232a31"
BOLD = "bold " + WHITE
ACTIVE = f"bold {INK} on {WHITE}"
BUTTON = f"bold {WHITE} on {TAG}"
AXIS = 11

# Shared research panels
C_ACCENT = "#9be9d2"
C_ICE = "#a6deff"
C_WHITE = "#e6eef6"
C_BASE = "#ccd7e4"
C_MUTED = "#889cb0"
C_RULE = "#2c3d50"
C_POS = "#8ee3be"
C_NEG = "#ffad92"
C_WARN = "#ffd29b"


def sign(n):
    return GREEN if n > 0 else RED if n < 0 else BASE


def price(value, scale=100_000):
    return f"{value / scale:.2f}" if scale == 100 else f"{value / scale:.5f}"


def txt(*parts):
    return Text.assemble(*parts, style=BASE, no_wrap=True, overflow="crop")


def fit(line, width):
    result = line.copy()
    result.truncate(width, pad=True)
    return result


def pad_cells(text, width, right=False):
    s = str(text)
    cells = Text(s).cell_len
    if cells > width:
        out = ""
        cur = 0
        for ch in s:
            w = Text(ch).cell_len
            if cur + w > max(1, width - 1):
                break
            out += ch
            cur += w
        s = out + "…"
        cells = Text(s).cell_len
    gap = " " * max(0, width - cells)
    return (gap + s) if right else (s + gap)


def pair(left, right, width):
    return txt(fit(left, max(0, width - right.cell_len)), right)


def indices(start, end, columns):
    if columns == 1:
        return [end]
    return [start + round(x * (end - start) / (columns - 1)) for x in range(columns)]


def samples(values, width):
    if not len(values):
        return []
    return [values[i] for i in indices(0, len(values) - 1, width)]


def _path(values, scale):
    """A continuous, 2 x 4 subcell line plotted with Unicode braille dots."""
    dots = ((1, 2, 4, 64), (8, 16, 32, 128))
    pixels = {}
    last = None
    for x, value in enumerate(values):
        if value is None:
            last = None
            continue
        y = scale(value)
        prev = y if last is None else last
        middle = (prev + y) // 2
        for column, a, b in ((0, prev, middle), (1, middle, y)):
            for row in range(min(a, b), max(a, b) + 1):
                key = (x, row // 4)
                pixels[key] = pixels.get(key, 0) | dots[column][row % 4]
        last = y
    return pixels


def _chart_scale(low, high, height, prices):
    pad = 4 if prices and height >= 6 else 1
    top = 4 * height - 1 - pad

    def scale(v):
        if high == low:
            return height * 2
        return round(pad + (high - v) / (high - low) * (top - pad))

    return scale


def _axis_rows(low, high, current, scale):
    labels = {}
    for value in (high, low):
        row = scale(value) // 4
        if row != current:
            labels[row] = value
    zero = scale(0) // 4 if low < 0 < high else -1
    if zero >= 0 and zero != current:
        labels.setdefault(zero, 0)
    return labels, zero


def _plot(curves, scale):
    """Paint background series first so the primary line stays visible."""
    points = {}
    for values, style in curves:
        if values is not None:
            for key, dots in _path(values, scale).items():
                points[key] = chr(0x2800 + dots), style or sign(values[key[0]])
    return points


def _trade_markers(series, marks, scale, height):
    for x, side in (marks or {}).items():
        if not 0 <= x < len(series) or series[x] is None:
            continue
        row = scale(series[x]) // 4
        offset = 1 if side == 1 else -1
        if not 0 <= row + offset < height:
            offset *= -1
        if 0 <= row + offset < height:
            yield (x, row + offset), (("▲", GREEN) if side == 1 else ("▼", RED))


def _plot_row(points, y, columns, current, zero, labeled):
    step = max(1, (columns - 1) // 4)
    cells = []
    for x in range(columns):
        key = x, y
        if key in points:
            char, style = points[key]
        elif y == zero:
            char, style = "─", LINE
        elif y == current:
            char, style = "┄", LINE
        else:
            char, style = ("·" if x % step == 0 or labeled else " "), GRID
        if cells and style == cells[-1][1]:
            cells[-1][0] += char
        else:
            cells.append([char, style])
    line = txt()
    for chars, style in cells:
        line.append(chars, style)
    return line


def _axis_label(value, prices, fractional, scale_by, study_digits):
    if study_digits is not None:
        return compact(value, study_digits)
    if fractional:
        return f"{value:+.2f}" if value else "0.00"
    if prices:
        return price(value, scale_by)
    return f"{value:+,.0f}" if value else "0"


def chart(series, height, *, secondary=None, marks=None, prices=False, fractional=False,
          scale_by=100_000, third=None, study_digits=None, value_range=None):
    """Return full-width lines, including a right axis and the latest value."""
    if height <= 0:
        return []
    columns = len(series)
    bounds = [v for line in (series, secondary, third) if line is not None for v in line if v is not None]
    if not columns or not bounds:
        return [txt(("指标预热中", MUTED))] + [txt() for _ in range(height - 1)]
    low, high = value_range if value_range is not None else (min(bounds), max(bounds))
    scale = _chart_scale(low, high, height, prices)
    last = series[-1]
    current = scale(last) // 4 if last is not None else -1
    main_color = WHITE if prices or study_digits is not None else None
    color = main_color or sign(last or 0)
    labels, zero = _axis_rows(low, high, current, scale)
    shadow = "#6eb8ef" if study_digits is not None else "#778390"
    points = _plot(((third, GOLD), (secondary, shadow), (series, main_color)), scale)
    if current >= 0:
        points[columns - 1, current] = "●", color
    points.update(_trade_markers(series, marks, scale, height))
    lines = []
    for y in range(height):
        line = _plot_row(points, y, columns, current, zero, y in labels)
        value = last if y == current else labels.get(y)
        if value is not None:
            label = _axis_label(value, prices, fractional, scale_by, study_digits)
            if y == current:
                line.append("  ").append(f"{label:>8} ", f"bold {INK} on {color}")
            else:
                line.append(f"{label:>10} ", MUTED)
        else:
            line.append(" " * AXIS)
        lines.append(line)
    return lines


def compact(n, digits):
    for divisor, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
        if abs(n) >= divisor:
            return f"{n / divisor:.2f}{suffix}"
    value = f"{n:.{digits}f}"
    return value if len(value) <= 8 else f"{n:.5g}"


def timescale(frames, xs, full_day=False, *, closing=False):
    def when(i):
        return frames[i].end if closing else frames[i].time
    width = len(xs)
    fmt = "%m-%d %H:%M" if full_day else "%H:%M"
    if (when(xs[-1]) - when(xs[0])).days > 5:
        fmt = "%Y-%m-%d"
        full_day = True
    count = 5 if width >= 70 and not full_day else 3
    line = txt()
    points = indices(0, width - 1, count)
    for x in points:
        if x < width - 1 and xs[x] == xs[-1]:
            continue
        stamp = when(xs[x]).strftime(fmt)
        if stamp in line.plain:
            continue
        start = max(0, min(width - len(stamp), x - len(stamp) // 2))
        line.append(" " * max(0, start - line.cell_len))
        line.append(stamp, MUTED)
    return fit(line, width + AXIS)
