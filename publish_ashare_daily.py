r"""Developer CLI wrapper: build daily A-share incremental patches (.qlpatch + latest.json).

Run daily after 16:30 CST (manually, via Windows Task Scheduler, or GitHub Actions):
    .\.venv\Scripts\python.exe -B publish_ashare_daily.py --out dist\feed
"""
from assayer.cli import publish_ashare


def main(argv=None) -> int:
    return publish_ashare(argv, prog="publish_ashare_daily.py")


if __name__ == "__main__":
    raise SystemExit(main())
