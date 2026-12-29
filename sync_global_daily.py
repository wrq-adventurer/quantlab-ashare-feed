r"""Standalone CLI: incrementally sync all 95 HSI + US/ETF + custom HK/US stocks via yfinance.

Usage:
    .\.venv\Scripts\python.exe -B sync_global_daily.py
    .\.venv\Scripts\python.exe -B sync_global_daily.py --force

Can also be scheduled in Windows Task Scheduler (e.g. daily at 17:30 CST) so HK/US
data stays fresh even when Assayer is closed.
"""
import argparse
from pathlib import Path
import sys

from replay import APP_NAME, ROOT
from replay import global_market as gm


def _progress(label: str, done: int, total: int):
    if total:
        print(f"\r[{label}] {done}/{total}", end="", flush=True)
        if done >= total:
            print()
    else:
        print(f"[{label}]", flush=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=f"{APP_NAME} 港美股（恒指95+美股/ETF）每日自动增量同步")
    parser.add_argument("--workspace", default=str(ROOT), help="工作区目录（默认 workspace）")
    parser.add_argument("--period", default="5y", help="首次全量下载窗口（默认 5y）")
    parser.add_argument("--force", action="store_true", help="忽略当日检查缓存，强制检查最新收盘")
    args = parser.parse_args(argv)

    root = Path(args.workspace)
    try:
        result = gm.sync_all_global(root, period=args.period, force=args.force, progress=_progress)
    except (OSError, ValueError) as exc:
        print(f"\n港美股同步失败，{exc}", file=sys.stderr)
        return 1
    if not result.complete:
        print("\n" + result.message, file=sys.stderr)
        return 1
    print("\n" + (result.message or "港美股日线和盘中行情已覆盖最近完整交易时段，无需下载。"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
