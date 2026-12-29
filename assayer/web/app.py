"""FastAPI local-first application for Assayer Web Workbench.

Security boundaries:
  - Strictly loopback (127.0.0.1 / localhost) with Host header validation against DNS rebinding.
  - CSRF/Origin + custom header guard on all state-changing /api/* mutations.
  - Never returns HiThink / DeepSeek / OOS credentials to the browser.
  - Strict OOS isolation: Web OOS endpoints exclusively call assayer.oos.client over loopback HTTP
    and never import Vault/admin or touch oos.sqlite3.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .. import ROOT
from ..oos import client as oos_client
from ..strategy.ledger_tape import AssistantTape
from .state import WorkbenchService, sanitize_json, serialize_tape

STATIC_DIR = Path(__file__).resolve().parent / "static"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _extract_host(raw: str) -> str:
    raw = (raw or "").strip().lower()
    if raw.startswith("["):
        return raw[1:].split("]", 1)[0]
    return raw.split(":", 1)[0]


def _is_loopback_origin(origin: str) -> bool:
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and (parsed.hostname or "").lower() in _LOOPBACK_HOSTS


# --- Pydantic Request Schemas ---

class SettingsPayload(BaseModel):
    market: str | None = None
    period: str | None = None
    start: str | None = None
    end: str | None = None
    adjust: str | None = None


class PlanPayload(BaseModel):
    config: dict[str, Any]


class GeneratePlanPayload(BaseModel):
    provider: str = Field(..., pattern="^(deepseek|codex)$")
    prompt: str = Field(..., min_length=1, max_length=1000)
    model: str = Field(default="", max_length=80)
    key: str = Field(default="", max_length=512)


class BacktestPlanPayload(BaseModel):
    config: dict[str, Any]
    market: str | None = None
    start: str = ""
    end: str = ""
    adjust: str | None = None
    save: bool = True


class BacktestEmaPayload(BaseModel):
    name: str = Field(default="双均线基准", min_length=1, max_length=24)
    fast: int = Field(default=10, ge=2, le=249)
    slow: int = Field(default=20, ge=3, le=250)
    market: str | None = None
    period: str = "1d"
    start: str = ""
    end: str = ""
    adjust: str | None = None
    save: bool = True


class ComparePayload(BaseModel):
    left_key: str = Field(..., min_length=1, max_length=128)
    right_key: str = Field(..., min_length=1, max_length=128)


class SyncGlobalPayload(BaseModel):
    force: bool = False


class OOSResearchPayload(BaseModel):
    plan: dict[str, Any]
    phase: str = Field(default="validation", pattern="^(dev|validation)$")
    window: list[str] | None = None


class OOSSubmitPayload(BaseModel):
    attempt: int = Field(..., ge=1)
    confirm: bool = False


class OOSRegisterPayload(BaseModel):
    confirm: bool = False


def create_app(root: Path = ROOT, *, auto_sync: bool = False) -> FastAPI:
    service = WorkbenchService(root, auto_sync=auto_sync)

    app = FastAPI(
        title="Assayer Web Workbench",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.service = service

    @app.middleware("http")
    async def loopback_security_guard(request: Request, call_next):
        host = _extract_host(request.headers.get("host", ""))
        if host and host not in _LOOPBACK_HOSTS:
            return JSONResponse({"detail": "仅允许本机回环访问（127.0.0.1 / localhost）"}, status_code=403)
        if request.url.path.startswith("/api/") and request.method in _MUTATING_METHODS:
            origin = request.headers.get("origin")
            if origin and not _is_loopback_origin(origin):
                return JSONResponse({"detail": "拒绝跨站请求来源"}, status_code=403)
            if request.headers.get("x-assayer-client") != "web":
                return JSONResponse({"detail": "缺少受信任客户端标识头 X-Assayer-Client"}, status_code=403)
        response = await call_next(request)
        if request.url.path.startswith("/assets/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        return response

    @app.exception_handler(ValueError)
    async def _value_error_handler(_request: Request, exc: ValueError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(FileNotFoundError)
    async def _not_found_handler(_request: Request, exc: FileNotFoundError):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    # --- Core & Market Routes ---

    @app.get("/api/health")
    async def api_health():
        return service.health()

    @app.get("/api/bootstrap")
    async def api_bootstrap():
        return await asyncio.to_thread(service.bootstrap)

    @app.get("/api/markets")
    async def api_markets(
        q: str = Query(default="", max_length=64),
        region: str = Query(default="all", pattern="^(all|fav|cn|hk|us)$"),
        limit: int = Query(default=80, ge=1, le=300),
        offset: int = Query(default=0, ge=0),
    ):
        return await asyncio.to_thread(service.list_markets, q=q, region=region, limit=limit, offset=offset)

    @app.get("/api/markets/{code}/candles")
    async def api_candles(
        code: str,
        period: str = Query(default="1d", max_length=8),
        start: str = Query(default="", max_length=16),
        end: str = Query(default="", max_length=16),
        adjust: str | None = Query(default=None, max_length=8),
        tail: int = Query(default=600, ge=20, le=3000),
        indicator: str = Query(default="", max_length=24),
    ):
        return await asyncio.to_thread(
            service.get_candles, code, period=period, start=start, end=end,
            adjust=adjust, tail=tail, indicator=indicator,
        )

    @app.post("/api/workspace/settings")
    async def api_settings(payload: SettingsPayload):
        return await asyncio.to_thread(
            service.update_settings,
            market=payload.market,
            period=payload.period,
            start=payload.start,
            end=payload.end,
            adjust=payload.adjust,
        )

    @app.post("/api/markets/{code}/favorite")
    async def api_favorite(code: str):
        return await asyncio.to_thread(service.toggle_favorite, code)

    @app.get("/api/sync/status")
    async def api_sync_status():
        return await asyncio.to_thread(service.sync_status)

    @app.post("/api/sync/ashare")
    async def api_sync_ashare():
        return await asyncio.to_thread(service.sync_ashare)

    @app.post("/api/sync/global")
    async def api_sync_global(payload: SyncGlobalPayload):
        return await asyncio.to_thread(service.sync_global, payload.force)

    # --- Strategy Builder & AI Routes ---

    @app.get("/api/strategies/catalog")
    async def api_catalog():
        return await asyncio.to_thread(service.strategy_catalog)

    @app.post("/api/strategies/preview-plan")
    async def api_preview_plan(payload: PlanPayload):
        return await asyncio.to_thread(service.preview_plan, payload.config)

    @app.post("/api/strategies/save-plan")
    async def api_save_plan(payload: PlanPayload):
        return await asyncio.to_thread(service.save_plan, payload.config)

    @app.delete("/api/strategies/saved/{stem}")
    async def api_delete_saved_plan(stem: str):
        return await asyncio.to_thread(service.delete_saved_plan, stem)

    @app.post("/api/strategies/generate")
    async def api_generate_plan(payload: GeneratePlanPayload):
        return await asyncio.to_thread(
            service.generate_plan, payload.provider, payload.prompt, payload.model, payload.key,
        )

    # --- Backtest, Runs & A/B Compare Routes ---

    @app.post("/api/backtest/plan")
    async def api_backtest_plan(payload: BacktestPlanPayload):
        return await asyncio.to_thread(
            service.run_plan_backtest,
            payload.config,
            market=payload.market,
            start=payload.start,
            end=payload.end,
            adjust=payload.adjust,
            save=payload.save,
        )

    @app.post("/api/backtest/ema")
    async def api_backtest_ema(payload: BacktestEmaPayload):
        return await asyncio.to_thread(
            service.run_ema_backtest,
            payload.name,
            payload.fast,
            payload.slow,
            market=payload.market,
            period=payload.period,
            start=payload.start,
            end=payload.end,
            adjust=payload.adjust,
            save=payload.save,
        )

    @app.get("/api/runs")
    async def api_runs(market: str | None = Query(default=None, max_length=24)):
        return await asyncio.to_thread(service.list_runs, market=market)

    @app.get("/api/runs/{key}")
    async def api_run_detail(key: str):
        return await asyncio.to_thread(service.get_run, key)

    @app.post("/api/compare")
    async def api_compare(payload: ComparePayload):
        return await asyncio.to_thread(service.compare_runs, payload.left_key, payload.right_key)

    # --- Strict OOS Isolation Proxy (Strictly via assayer.oos.client over loopback HTTP) ---

    def _oos_env_status() -> dict[str, Any]:
        has_seal = bool(os.environ.get(oos_client.ENV_SEAL_TOKEN, "").strip())
        has_research = bool(os.environ.get(oos_client.ENV_RESEARCH_TOKEN, "").strip())
        role = "operator" if has_seal else ("research" if has_research else "none")
        return {
            "port": oos_client.port(),
            "role": role,
            "has_seal_token": has_seal,
            "has_research_token": has_research,
        }

    @app.get("/api/oos/status")
    async def api_oos_status():
        env = _oos_env_status()
        if env["role"] == "none":
            return sanitize_json({
                **env,
                "connected": False,
                "tasks": [],
                "error": "未配置环境变量 ASSAYER_OOS_TOKEN 或 ASSAYER_OOS_RESEARCH_TOKEN。",
            })
        try:
            listing = await asyncio.to_thread(oos_client.call, "list")
        except ValueError as exc:
            return sanitize_json({**env, "connected": False, "tasks": [], "error": str(exc)})
        return sanitize_json({**env, "connected": True, "tasks": listing.get("tasks", []), "error": ""})

    @app.get("/api/oos/tasks/{task}")
    async def api_oos_task(task: str):
        def _load():
            state = oos_client.call("report", task=task)
            history = []
            forward = None
            if state.get("phase") == "open":
                history = oos_client.call("history", task=task).get("attempts", [])
            elif state.get("phase") == "closed":
                forward = oos_client.call("forward", task=task)
            return {"state": state, "history": history, "forward": forward}

        return sanitize_json(await asyncio.to_thread(_load))

    @app.post("/api/oos/tasks/{task}/research")
    async def api_oos_research(task: str, payload: OOSResearchPayload):
        kwargs: dict[str, Any] = {
            "task": task,
            "plan": payload.plan,
            "phase": payload.phase,
            "origin": "web",
        }
        if payload.window and len(payload.window) == 2:
            kwargs["window"] = payload.window
        res = await asyncio.to_thread(oos_client.call, "research", **kwargs)
        return sanitize_json(res)

    @app.post("/api/oos/tasks/{task}/submit")
    async def api_oos_submit(task: str, payload: OOSSubmitPayload):
        if not payload.confirm:
            raise HTTPException(status_code=400, detail="终测机会唯一且不可逆，必须显式确认 confirm=true。")
        res = await asyncio.to_thread(oos_client.call, "submit", task=task, attempt=payload.attempt)
        return sanitize_json(res)

    @app.post("/api/oos/tasks/{task}/register")
    async def api_oos_register(task: str, payload: OOSRegisterPayload):
        if not payload.confirm:
            raise HTTPException(status_code=400, detail="登记前向影子账本必须显式确认 confirm=true。")
        res = await asyncio.to_thread(oos_client.call, "register", task=task)
        return sanitize_json(res)

    @app.get("/api/oos/tasks/{task}/replay/{attempt}")
    async def api_oos_replay(task: str, attempt: int):
        def _load():
            raw = oos_client.call("replay", task=task, attempt=attempt)
            tape = AssistantTape.from_snapshot(raw["tape"])
            return serialize_tape(tape, root, service.store)

        return sanitize_json(await asyncio.to_thread(_load))

    # --- Pre-built Static Bundle & SPA Fallback ---

    assets_dir = STATIC_DIR / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}")
    async def spa_fallback(full_path: str):
        if full_path.startswith("api/") or full_path == "api":
            raise HTTPException(status_code=404, detail="API 路径不存在")
        index_html = STATIC_DIR / "index.html"
        if not index_html.is_file():
            return JSONResponse(
                {"detail": "前端静态包尚未构建，请在 web/ 目录执行 npm run build。"},
                status_code=503,
            )
        candidate = (STATIC_DIR / full_path).resolve()
        if full_path and candidate.is_file() and candidate.is_relative_to(STATIC_DIR.resolve()):
            return FileResponse(candidate)
        return FileResponse(index_html, headers={"Cache-Control": "no-cache"})

    return app
