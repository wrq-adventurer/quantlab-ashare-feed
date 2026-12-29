"""Unified CLI entrypoint for Assayer. Lazy-loads subcommands to keep lightweight commands fast."""
import argparse
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from . import APP_NAME, ROOT, __version__

_HELP = f"""{APP_NAME} {__version__} — A 股 / 港美股量化策略工作台与严格样本外评估

用法:
  assayer                           启动主终端工作台（等价于 assayer ui）
  assayer web [args...]             启动本地网页工作台（127.0.0.1，需可选依赖 web）
  assayer assistant                 直接进入 35 指标策略搭建器
  assayer oos                       直接进入严格样本外（OOS）隔离研究界面
  assayer client <args...>          严格 OOS 公共客户端 CLI（list / verify / run / diff / submit / ...）
  assayer admin <args...>           严格 OOS 管理员服务与维护 CLI（create / serve / preserve / export / ...）
  assayer mcp                       启动严格 OOS MCP stdio 桥接（需可选依赖 mcp）
  assayer reproduce <args...>       离线核验并复跑已结案复现包（.assayer）
  assayer import-cn                 从本地新浪原始文件重建固定样例快照
  assayer sync-global [args...]     港美股（恒指95+美股/ETF）每日增量同步
  assayer sync-references [args...] 生成并核验 A 股交易日历、基准指数、上市日与停牌参考表
  assayer publish-ashare [args...]  开发者 A 股每日增量行情与复权因子发布

兼容参数:
  assayer --assistant               同 assayer assistant
  assayer --oos                     同 assayer oos
  assayer -V / --version            显示版本号
  assayer -h / --help               显示此帮助
"""


def _print_progress(stage: str, done: int, total: int):
    if total:
        print(f"\r[{stage}] {done}/{total}", end="", flush=True)
        if done >= total:
            print()
    else:
        print(f"[{stage}]", flush=True)


def sync_global(argv=None, *, prog: str = "assayer sync-global") -> int:
    from .market import global_market as gm

    parser = argparse.ArgumentParser(
        prog=prog, description=f"{APP_NAME} 港美股（恒指95+美股/ETF）每日自动增量同步",
    )
    parser.add_argument("--workspace", default=str(ROOT), help="工作区目录（默认 workspace）")
    parser.add_argument("--period", default="5y", help="首次全量下载窗口（默认 5y）")
    parser.add_argument("--force", action="store_true", help="忽略当日检查缓存，强制检查最新收盘")
    args = parser.parse_args(argv)

    root = Path(args.workspace)
    try:
        result = gm.sync_all_global(root, period=args.period, force=args.force, progress=_print_progress)
    except (OSError, ValueError) as exc:
        print(f"\n港美股同步失败，{exc}", file=sys.stderr)
        return 1
    if not result.complete:
        print("\n" + result.message, file=sys.stderr)
        return 1
    print("\n" + (result.message or "港美股日线和盘中行情已覆盖最近完整交易时段，无需下载。"))
    return 0


def publish_ashare(argv=None, *, prog: str = "assayer publish-ashare") -> int:
    from .market import adjust, bulk, daily_patch, hithink, references

    parser = argparse.ArgumentParser(
        prog=prog, description=f"{APP_NAME} 开发者 A 股每日增量发布工具",
    )
    parser.add_argument("--out", default="dist/feed", help="静态分发目录输出路径（默认 dist/feed）")
    parser.add_argument("--workspace", default=str(ROOT), help="工作区目录（默认 workspace）")
    parser.add_argument("--baseline", default="", help="首次发布时指定的基线 .qlpack（默认使用当前本地包）")
    parser.add_argument("--baseline-date", default="", help="云端无基线包时指定起始日期（如 2026-12-15）")
    parser.add_argument("--flat", action="store_true", help="扁平输出到同一目录（适配 GitHub Releases 下载地址）")
    parser.add_argument("--from-pack", default="", help="直接从已有新 .qlpack 提取增量（不联网请求同花顺）")
    parser.add_argument("--adjustments", help="与 --from-pack 配套的本批次复权因子 .json.gz")
    parser.add_argument("--benchmarks", help="与 --from-pack 配套的本批次基准指数 .csv.gz")
    parser.add_argument("--sync-local", action="store_true", help="发布完成后顺便把本机工作区也增量更新到最新")
    args = parser.parse_args(argv)
    if (args.adjustments or args.benchmarks) and not args.from_pack:
        parser.error("--adjustments / --benchmarks 仅与 --from-pack 一起使用")

    root = Path(args.workspace)
    out_dir = Path(args.out)
    baseline = Path(args.baseline) if args.baseline else (root / bulk.PACK)
    if not (out_dir / "latest.json").is_file() and not baseline.is_file() and not args.baseline_date:
        print("错误：首次发布需要本地已有基线包，或通过 --baseline / --baseline-date 指定起点。", file=sys.stderr)
        return 1

    with TemporaryDirectory(prefix="assayer-publish-") as tmp:
        options = dict(baseline_pack=baseline if baseline.is_file() else None,
                       baseline_date=args.baseline_date, flat=args.flat,
                       reference_root=root, progress=_print_progress)
        if args.from_pack:
            new_pack = Path(args.from_pack)
            if not new_pack.is_file():
                print(f"错误：找不到新日线包 {new_pack}", file=sys.stderr)
                return 1
            doc = daily_patch.publish_feed(out_dir, new_pack, adjustments=args.adjustments,
                                           benchmarks=args.benchmarks, **options)
        else:
            key, source_label, _ = hithink.credentials()
            if not key:
                print(f"错误：未找到同花顺 API Key。请先在 {APP_NAME} 按 H 保存密钥，或设置 HITHINK_FINANCE_API_KEY。",
                      file=sys.stderr)
                return 1
            print(f"已读取同花顺凭据（来源：{source_label}）")
            parquet = Path(tmp) / "daily.parquet"
            hithink._download(parquet, key, _print_progress, None, retries=3, retry_network=True)
            _print_progress("核对巨潮 A 股名录", 0, 0)
            directory, dir_date = hithink._directory(root)
            adj_parquet = Path(tmp) / "adjustment_factors.parquet"
            hithink.download_adjustments(adj_parquet, key, _print_progress, None, retries=3, retry_network=True)
            archive = Path(tmp) / daily_patch.ADJ_FEED_NAME
            adjust.build_from_parquet(adj_parquet, archive)

            def _build_benchmarks(latest_day: str, dest: Path, prev: Path | None):
                local_seed = root / references.BENCH_FILE
                seed = prev if (prev and prev.is_file()) else (local_seed if local_seed.is_file() else None)
                return references.build_benchmarks_archive(
                    latest_day, dest, key=key, previous=seed, progress=_print_progress,
                )

            doc = daily_patch.publish_from_parquet(out_dir, parquet, directory, dir_date,
                                                   adjustments=archive, benchmarks=_build_benchmarks, **options)
            adj_info = doc["adjustments"]
            print(f"  复权因子：{out_dir / adj_info['file']}（{adj_info['size'] / 1024:.1f} KB，"
                  f"{adj_info['stock_count']:,} 股 · {adj_info['event_count']:,} 条除权除息）")
            if bench_info := doc.get("benchmarks"):
                print(f"  基准指数：{out_dir / bench_info['file']}（{bench_info['size'] / 1024:.1f} KB，"
                      f"{len(bench_info['indices'])} 条指数 · {bench_info['rows']:,} 行）")
        if doc.get("status") == "up_to_date":
            print(f"分发目录已是最新（截至 {doc['latest']}），无需生成新补丁。")
        else:
            last = doc["patches"][-1]
            print(f"发布成功！最新交易日：{doc['latest']}")
            print(f"  增量文件：{out_dir / last['file']}（{last['size'] / 1024:.1f} KB，{last['row_count']:,} 条日线）")
            print(f"  分发清单：{out_dir / 'latest.json'}")
            print("  提示：将整个分发目录上传到 OSS / COS / R2 / GitHub Releases 即可供初学者客户端自动更新。")

        if args.sync_local:
            _, msg = daily_patch.sync_from_feed(root, str(out_dir), progress=_print_progress)
            print("本机同步：" + msg)
    return 0


def _dispatch(command: str, rest: list[str]) -> int:
    if command == "ui":
        from .ui.app import main as ui_main
        ui_main(rest)
        return 0
    if command == "web":
        from .web.server import main as web_main
        return web_main(rest, prog="assayer web")
    if command == "assistant":
        from .ui.app import main as ui_main
        ui_main(["--assistant", *rest])
        return 0
    if command == "oos":
        from .ui.app import main as ui_main
        ui_main(["--oos", *rest])
        return 0
    if command == "client":
        from .oos.client import main as client_main
        client_main(rest, prog="assayer client")
        return 0
    if command == "admin":
        from .oos.admin import main as admin_main
        admin_main(rest, prog="assayer admin")
        return 0
    if command == "mcp":
        from .oos.mcp import main as mcp_main
        mcp_main()
        return 0
    if command == "reproduce":
        from .oos.reproduce import main as reproduce_main
        reproduce_main(rest, prog="assayer reproduce")
        return 0
    if command == "import-cn":
        from .market.import_cn import main as import_main
        import_main()
        return 0
    if command == "sync-global":
        return sync_global(rest)
    if command == "sync-references":
        from .market.references import sync_references

        parser = argparse.ArgumentParser(
            prog="assayer sync-references",
            description=f"{APP_NAME} A 股参考表（交易日历 / 基准指数 / 上市日期 / 停牌日）生成与核验",
        )
        parser.add_argument("--workspace", default=str(ROOT), help="工作区目录（默认 workspace）")
        parser.add_argument("--no-benchmarks", action="store_true", help="跳过 benchmarks.csv 同步")
        parser.add_argument("--no-universe", action="store_true", help="跳过 universe.csv 与 suspensions.csv 同步")
        args = parser.parse_args(rest)
        try:
            info = sync_references(
                Path(args.workspace),
                include_benchmarks=not args.no_benchmarks,
                include_universe=not args.no_universe,
                progress=_print_progress,
            )
        except (OSError, ValueError) as exc:
            print(f"\n参考表生成失败：{exc}", file=sys.stderr)
            return 1
        cal = info["calendar"]
        print(f"交易日历：{cal['start']}..{cal['end']}（{cal['open_days']:,} 个开市日 / 共 {cal['days']:,} 自然日）")
        if "benchmarks" in info:
            bm = info["benchmarks"]
            print(f"基准指数：{len(bm['indices'])} 条指数 · {bm['rows']:,} 行（{bm['start']}..{bm['end']}）")
        if "universe" in info:
            print(f"上市名录：{info['universe']['stocks']:,} 只在市 A 股（真实 list_date）")
            print(f"停牌记录：{info['suspensions']['stock_days']:,} 条停牌股日")
        return 0
    if command == "publish-ashare":
        return publish_ashare(rest)
    print(f"未知子命令：{command}\n\n{_HELP}", file=sys.stderr)
    return 2


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    if not args:
        return _dispatch("ui", [])
    head = args[0]
    if head in ("-h", "--help"):
        print(_HELP, end="")
        return 0
    if head in ("-V", "--version"):
        print(f"{APP_NAME} {__version__}")
        return 0
    if head == "--assistant":
        return _dispatch("assistant", args[1:])
    if head == "--oos":
        return _dispatch("oos", args[1:])
    return _dispatch(head, args[1:])


if __name__ == "__main__":
    raise SystemExit(main())
