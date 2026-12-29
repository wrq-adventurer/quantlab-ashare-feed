"""Uvicorn local-first launcher for Assayer Web Workbench."""
from __future__ import annotations

import argparse
from pathlib import Path
import socket
import sys
import threading
import time
import webbrowser

from .. import APP_NAME, ROOT, __version__

_ALLOWED_BIND = frozenset({"127.0.0.1", "localhost", "::1"})


def _pick_port(host: str, preferred: int) -> int:
    for candidate in (preferred, *range(preferred + 1, preferred + 20)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, candidate))
                return candidate
            except OSError:
                continue
    raise OSError(f"端口 {preferred}..{preferred + 19} 均已被占用")


def _open_when_ready(host: str, port: int, url: str) -> None:
    for _ in range(40):
        try:
            with socket.create_connection((host, port), timeout=0.25):
                webbrowser.open(url)
                return
        except OSError:
            time.sleep(0.15)


def serve(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    workspace: Path = ROOT,
    auto_port: bool = True,
) -> int:
    if host not in _ALLOWED_BIND:
        raise ValueError("出于本地数据与策略安全考虑，Web 工作台仅支持绑定回环地址（127.0.0.1 / localhost）")
    try:
        import uvicorn
    except ImportError as exc:
        raise ValueError('缺少 Web 依赖，请执行 pip install -e ".[web]" 安装 FastAPI 与 Uvicorn。') from exc

    from .app import create_app

    bound_port = _pick_port(host, port) if auto_port else port
    url = f"http://{host}:{bound_port}"
    app = create_app(root=workspace, auto_sync=True)
    print(f"{APP_NAME} {__version__} Web 工作台已就绪：{url}", flush=True)
    print("  安全边界：仅限本机回环访问 · 启动后台自动增量同步（A股日线/复权/基准指数 + 港美股） · 严格 OOS 独立隔离", flush=True)
    print("  按 Ctrl+C 退出服务。", flush=True)

    if open_browser:
        threading.Thread(target=_open_when_ready, args=(host, bound_port, url), daemon=True).start()

    uvicorn.run(app, host=host, port=bound_port, log_level="warning", access_log=False)
    return 0


def main(argv=None, *, prog: str = "assayer web") -> int:
    parser = argparse.ArgumentParser(
        prog=prog,
        description=f"{APP_NAME} Local-First 网页工作台（默认仅绑定 127.0.0.1）",
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（仅限 127.0.0.1 / localhost）")
    parser.add_argument("--port", type=int, default=8765, help="首选端口（默认 8765，占用时自动顺延）")
    parser.add_argument("--workspace", default=str(ROOT), help="工作区目录（默认 workspace）")
    parser.add_argument("--no-browser", action="store_true", help="仅启动服务，不自动打开系统默认浏览器")
    parser.add_argument("--strict-port", action="store_true", help="端口被占用时报错而非顺延")
    args = parser.parse_args(argv)
    try:
        return serve(
            host=args.host,
            port=args.port,
            open_browser=not args.no_browser,
            workspace=Path(args.workspace),
            auto_port=not args.strict_port,
        )
    except (OSError, ValueError) as exc:
        print(f"启动 Web 工作台失败：{exc}", file=sys.stderr)
        return 1
