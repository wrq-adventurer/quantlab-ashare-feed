"""Public client for the local Assayer evaluator. No vault or source directory required."""
import argparse
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import sys


ENV_SEAL_TOKEN = "ASSAYER_OOS_TOKEN"
ENV_RESEARCH_TOKEN = "ASSAYER_OOS_RESEARCH_TOKEN"


def port():
    return int(os.environ.get("ASSAYER_OOS_PORT", "18746"))


def validate_token(key, name=ENV_SEAL_TOKEN):
    if len(key) < 24 or not key.isascii() or not key.isalnum():
        raise ValueError(f"请设置 {name}（至少 24 位随机英文字母或数字）")
    return key


def seal_token():
    """Operator/human full-privilege token required by the evaluator server."""
    return validate_token(os.environ.get(ENV_SEAL_TOKEN, ""), ENV_SEAL_TOKEN)


def research_token(*, required=False):
    """Optional restricted researcher/Agent token (cannot submit or register forward)."""
    raw = os.environ.get(ENV_RESEARCH_TOKEN, "")
    if not raw and not required:
        return ""
    return validate_token(raw, ENV_RESEARCH_TOKEN)


def token(*, prefer_research=False):
    """Research clients must never inherit an operator credential."""
    if prefer_research or not os.environ.get(ENV_SEAL_TOKEN):
        return research_token(required=True)
    return seal_token()


def call(action, *, auth_token=None, prefer_research=False, **args):
    bearer = validate_token(auth_token) if auth_token is not None else token(prefer_research=prefer_research)
    conn = HTTPConnection("127.0.0.1", port(), timeout=330)
    try:
        body = json.dumps(dict(action=action, **args), allow_nan=False).encode()
        headers = {"Authorization": "Bearer " + bearer, "Content-Type": "application/json"}
        if prefer_research or (auth_token is None and not os.environ.get(ENV_SEAL_TOKEN)):
            headers["X-Assayer-Expected-Role"] = "research"
        conn.request("POST", "/oos", body, headers)
        response = conn.getresponse()
        if response.status == 403:
            raise ValueError("评估端访问令牌不匹配")
        data = json.loads(response.read())
    except (OSError, HTTPException, json.JSONDecodeError):
        raise ValueError("未连接评估端，请检查端口及服务。已提交的任务请刷新状态。") from None
    finally:
        conn.close()
    if "error" in data:
        raise ValueError(data["error"])
    return data


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description="Assayer 严格样本外评估客户端")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list")
    for name in ("status", "report", "history", "replay", "research", "submit", "register", "forward",
                 "verify", "run", "diff"):
        command = actions.add_parser(name)
        command.add_argument("task")
        if name == "verify":
            command.add_argument("plan", type=Path, nargs="?", help="可选策略文件，仅在开发期检查规则")
        if name == "diff":
            command.add_argument("left", type=int)
            command.add_argument("right", type=int)
        if name in ("research", "run"):
            command.add_argument("plan", type=Path, help="策略搭建器保存的 JSON 规则")
            command.add_argument("--phase", choices=["dev", "validation"], default="validation")
            command.add_argument("--window", nargs=2, metavar=("FROM", "TO"),
                                 help="研究令牌仅限任务预设的验证子窗口，省略即完整验证期")
        if name in ("replay", "submit"):
            command.add_argument("attempt", type=int)
        if name == "submit":
            command.add_argument("--confirm", action="store_true", required=True,
                                 help="确认冻结该候选并消耗任务唯一一次终测机会")
        if name == "register":
            command.add_argument("--confirm", action="store_true", required=True,
                                 help="确认登记已冻结候选，仅做前向模拟")
    args = vars(parser.parse_args(argv))
    args.pop("confirm", None)
    try:
        if args.get("plan") is not None:
            args["plan"] = json.loads(args["plan"].read_text(encoding="utf-8-sig"))
        result = call(**args)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False) + "\n").encode())


if __name__ == "__main__":
    main()
