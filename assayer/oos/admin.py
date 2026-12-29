"""Trusted operator commands and a loopback-only JSON interface for the research client."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from secrets import compare_digest
from threading import Event, Thread

from .client import port, research_token, seal_token
from . import (
    forward, forward_recovery, harness as oos_harness, policy as oos_policy, runtime as oos_runtime,
)
from ..market.history import History, MARKET
from .reproduce import export_closed
from .vault import Vault, _run


def dispatch(vault, action, task=None, *, role="seal", **arguments):
    if role not in ("seal", "research"):
        raise ValueError("不支持的权限角色")
    if role != "seal" and action in ("submit", "register"):
        raise ValueError("研究令牌无权冻结终测或登记影子账本，请由人工持终测令牌执行")
    if action == "list":
        return {"tasks": vault.tasks()}
    if not isinstance(task, str):
        raise ValueError("缺少任务编号")
    if action in ("status", "report"):
        state = vault.status(task, report=action == "report")
        state["capabilities"] = dict(validation_replay=role == "seal", submit=role == "seal",
                                     register=role == "seal")
        if "report" in state and role == "research":
            state["report"] = oos_policy.research_report(state, state["report"])
        return state
    if action == "history":
        return {"attempts": vault.history(task, restricted=role == "research")}
    if action == "register" and not arguments:
        return oos_runtime.execute(vault, task, "register", _run)
    if action == "forward" and not arguments:
        return forward.status(vault, task)
    if action == "replay" and type(arguments.get("attempt")) is int:
        return vault.replay(task, arguments["attempt"], allow_validation=(role == "seal"))
    if action == "verify" and not arguments.keys() - {"plan"}:
        return oos_harness.verify(vault, task, arguments.get("plan"))
    if action == "diff" and set(arguments) == {"left", "right"}:
        return oos_harness.diff(vault, task, arguments["left"], arguments["right"],
                                validation_replay=role == "seal")
    if action in ("research", "run") and not arguments.keys() - {"plan", "phase", "window", "origin"}:
        if "plan" not in arguments:
            raise ValueError("需要结构化策略")
        reply = vault.research(task, restricted=role == "research", **arguments)
        if action == "run":
            reply.pop("tape", None)
        return reply
    if action == "submit" and type(arguments.get("attempt")) is int:
        return vault.submit(task, arguments["attempt"])
    raise ValueError("不支持的操作或候选编号")


def server(vault, listen_port, *, require_dual_tokens=False):
    seal_raw = seal_token()
    res_raw = research_token(required=require_dual_tokens)
    if res_raw and compare_digest(seal_raw.encode(), res_raw.encode()):
        raise ValueError("研究令牌 ASSAYER_OOS_RESEARCH_TOKEN 不能与终测令牌 ASSAYER_OOS_TOKEN 相同")
    seal_auth = ("Bearer " + seal_raw).encode()
    res_auth = ("Bearer " + res_raw).encode() if res_raw else None

    class Endpoint(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # No request paths, credentials, rules or results in HTTP logs.

        def do_POST(self):
            hdr = self.headers.get("Authorization", "").encode()
            is_seal = compare_digest(hdr, seal_auth)
            is_research = bool(res_auth) and compare_digest(hdr, res_auth)
            if self.path != "/oos" or self.headers.get("Origin") or not (is_seal or is_research):
                self.send_error(403)
                return
            role = "seal" if is_seal else "research"
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 65536:
                    raise ValueError("无效请求大小")
                data = json.loads(self.rfile.read(size))
                if self.headers.get("X-Assayer-Expected-Role", role) != role:
                    raise ValueError("令牌权限不符合当前客户端的角色要求")
                if not isinstance(data, dict) or "role" in data:
                    raise ValueError("不支持的请求字段")
                reply = dispatch(vault, role=role, **data)
            except ValueError as exc:
                reply = {"error": str(exc)}
            except Exception:
                reply = {"error": "操作未完成，请查询任务状态"}
            payload = json.dumps(reply, ensure_ascii=False, allow_nan=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    class Evaluator(ThreadingHTTPServer):
        daemon_threads = False  # Shutdown waits for ongoing evaluations.

    return Evaluator(("127.0.0.1", listen_port), Endpoint)


def monitor(vault, stop):
    while not stop.is_set():
        try:
            oos_runtime.refresh(vault, _run)
        except Exception:
            print("前向账本暂不可用，稍后自动重试", flush=True)
        stop.wait(300)


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description="Assayer 独立评估端，仅限评估管理员")
    parser.add_argument("--vault", type=Path, help="管理端固定私有目录")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create")
    create.add_argument("--source", type=Path, required=True, help="评估端私有行情 workspace")
    for name in ("goal", "symbol", "peer", "start", "dev-end", "cutoff", "end"):
        create.add_argument("--" + name, required=True)
    create.add_argument("--adjust", choices=["none", "hfq"], default="hfq")
    create.add_argument("--universe-index", help="只从研究截止日已知的该指数成分中抽取")
    create.add_argument("--market-index", default=MARKET, help="市场基准代码")
    create.add_argument("--industry-index", help="主标的预先指定的行业基准，默认按历史归属切换")
    create.add_argument("--validation-window", dest="validation_windows", nargs=2, action="append",
                        metavar=("FROM", "TO"), help="研究端预设验证子窗口，可重复指定，不可重叠")
    universe = commands.add_parser("universe", help="管理员预览指定日期可知的历史股票池")
    universe.add_argument("--source", type=Path, required=True)
    universe.add_argument("--as-of", required=True)
    universe.add_argument("--index")
    group = create.add_mutually_exclusive_group()
    group.add_argument("--blind", nargs="+", help="独立盲测股票代码，仅评估端可见")
    group.add_argument("--blind-count", type=int, default=5, help="从整包随机抽取数量，默认 5")
    create.add_argument("--rehearsal", action="store_true", help="使用已公开行情演练，报告标注演练")
    for name in ("serve", "advance"):
        sub = commands.add_parser(name)
        sub.add_argument("--forward-source", type=Path, help="前向日线目录，默认本机工作台")
        if name == "serve":
            sub.add_argument("--require-dual-tokens", action="store_true",
                             help="强制同时配置终测令牌与只读研究令牌（隔离 Agent）")
    abandon = commands.add_parser("abandon")
    recover = commands.add_parser("recover-forward", help="用更正行情复算已损坏的前向日账，原记录保留")
    recover.add_argument("task")
    recover.add_argument("--forward-source", type=Path, required=True)
    recover.add_argument("--reason", required=True)
    export = commands.add_parser("export", help="仅供管理员导出已结案任务的独立复现包")
    export.add_argument("task")
    export.add_argument("--output", type=Path, required=True)
    abandon.add_argument("task", help="仅在崩溃后标记中断的研究尝试或永久关闭已冻结任务")
    preserve = commands.add_parser("preserve", help="为旧任务归档原评估源码，或验证匹配的 Python 环境")
    preserve.add_argument("task")
    preserve.add_argument("--project", type=Path, help="由管理员保管的原评估项目目录")
    preserve.add_argument("--python", type=Path, help="匹配冻结依赖的 Python 解释器路径")
    args = vars(parser.parse_args(argv))
    command = args.pop("command")
    try:
        directory = args.pop("vault")
        if command == "universe":
            snapshot = History(args["source"], prices=False).snapshot(args["as_of"], args["index"])
            print(json.dumps(snapshot, ensure_ascii=False))
            return
        if directory is None:
            parser.error("此命令需要 --vault")
        if command != "create" and not (directory / "oos.sqlite3").is_file():
            parser.error("评估库不存在，请确认目录或先用 create 登记任务")
        source = args.pop("forward_source", None)
        vault = Vault(directory, source) if source else Vault(directory)
        if command == "create":
            print(vault.create(**args))
        elif command == "export":
            print(json.dumps(export_closed(vault, args["task"], args["output"])))
        elif command == "abandon":
            vault.abandon(args["task"])
        elif command == "preserve":
            print(oos_runtime.preserve(vault, **args))
        elif command == "advance":
            oos_runtime.refresh(vault, _run)
        elif command == "recover-forward":
            print(json.dumps(forward_recovery.recover(vault, **args)))
        else:
            dual = args.get("require_dual_tokens", False)
            with server(vault, port(), require_dual_tokens=dual) as endpoint:
                mode = "dual-token" if research_token() else "single-token"
                print(f"Assayer OOS 127.0.0.1:{endpoint.server_port} ({mode})", flush=True)
                stop = Event()
                thread = Thread(target=monitor, args=(vault, stop), daemon=True)
                thread.start()
                try:
                    endpoint.serve_forever()
                finally:
                    stop.set()
                    thread.join()
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
