r"""Standalone CLI wrapper: incrementally sync all 95 HSI + US/ETF + custom HK/US stocks via yfinance.

Usage:
    .\.venv\Scripts\python.exe -B sync_global_daily.py
    .\.venv\Scripts\python.exe -B sync_global_daily.py --force
"""
from assayer.cli import sync_global


def main(argv=None) -> int:
    return sync_global(argv, prog="sync_global_daily.py")


if __name__ == "__main__":
    raise SystemExit(main())
