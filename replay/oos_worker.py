"""Private single-evaluation process. The parent submits JSON data, never source code."""
import sys
import json

from .oos_engine import encode, evaluate, runtime


def main():
    job = json.load(sys.stdin.buffer)
    if job["runtime"] != runtime():
        raise ValueError("评估环境与冻结清单不一致")
    if job.get("forward"):
        from .forward import simulate
        from .oos_evidence import wallet_reply
        result = wallet_reply(job, simulate)
    else:
        del job["runtime"]
        result = evaluate(**job)
    sys.stdout.buffer.write(encode(result).encode())


if __name__ == "__main__":
    main()
