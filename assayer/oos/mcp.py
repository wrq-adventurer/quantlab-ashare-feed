"""Optional stdio bridge for an Agent. Only the HTTP client runs in this environment.

By default, MCP operates in research-only mode:
  - Requires `ASSAYER_OOS_RESEARCH_TOKEN`, without any privileged fallback.
  - Hides irreversible `eval_hidden` and `register_forward` tools unless the
    operator explicitly sets `ASSAYER_MCP_ALLOW_SEAL=1` (and provides the
    human/seal `ASSAYER_OOS_TOKEN`).
"""
import os
from typing import Literal

from mcp.server.fastmcp import FastMCP
from .client import call, research_token, seal_token

app = FastMCP("Assayer OOS")


def _call(action: str, **args) -> dict:
    return call(action, prefer_research=True, **args)


@app.tool()
def list_tasks() -> dict:
    """List provisioned research tasks, their date limits and status."""
    return _call("list")


@app.tool()
def verify(task: str, plan: dict | None = None) -> dict:
    """Check snapshot integrity and optionally a Plan on development data, without scoring."""
    return _call("verify", task=task, plan=plan)


@app.tool()
def run(task: str, plan: dict, phase: Literal["dev", "validation"] = "validation",
        window: list[str] | None = None, origin: dict | None = None) -> dict:
    """Run dev or validation. Omit window for full validation or use a task's frozen validation_windows pair."""
    return _call("run", task=task, plan=plan, phase=phase, window=window, origin=origin)


@app.tool()
def diff(task: str, left: int, right: int) -> dict:
    """Compare two successful research attempts on the same window, right minus left."""
    return _call("diff", task=task, left=left, right=right)


@app.tool()
def research(task: str, plan: dict, phase: Literal["dev", "validation"] = "validation",
             window: list[str] | None = None) -> dict:
    """Evaluate an Assayer Plan. Optional [start, end] must be one of the task's validation_windows."""
    result = _call("research", task=task, plan=plan, phase=phase, window=window)
    result.pop("tape", None)
    return result


@app.tool()
def history(task: str) -> dict:
    """List research trials including failed attempts, without any final results."""
    return _call("history", task=task)


@app.tool()
def replay(task: str, attempt: int) -> dict:
    """Read a research replay (restricted to `dev` phase when using a research token)."""
    return _call("replay", task=task, attempt=attempt)


@app.tool()
def report(task: str) -> dict:
    """Get task status. Results become available only after closure."""
    return _call("report", task=task)


@app.tool()
def forward(task: str) -> dict:
    """Read timestamped paper marks and any pending feed or consistency warnings."""
    return _call("forward", task=task)


def _allow_seal():
    if os.environ.get("ASSAYER_MCP_ALLOW_SEAL") != "1":
        return False
    try:
        return seal_token() != research_token(required=True)
    except ValueError:
        return False


if _allow_seal():
    @app.tool()
    def eval_hidden(task: str, attempt: int, confirm: bool) -> dict:
        """Irreversible. Requires seal token and confirm=true to close the task."""
        if not confirm:
            raise ValueError("终测仅一次，请先确认冻结候选")
        return call("submit", auth_token=seal_token(), task=task, attempt=attempt)

    @app.tool()
    def register_forward(task: str, confirm: bool) -> dict:
        """Register the closed candidate once for forward paper tracking."""
        if not confirm:
            raise ValueError("请确认登记前向观察")
        return call("register", auth_token=seal_token(), task=task)


def main():
    try:
        research_token(required=True)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    app.run(transport="stdio")


if __name__ == "__main__":
    main()
