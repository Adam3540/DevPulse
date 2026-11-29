import asyncio
import json
import logging
import math
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Annotated

import httpx
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from openai import AsyncOpenAI
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import db, github, insight
from .codex_cli import CodexCLI
from .config import Settings
from .domain import Coverage, Health, Insight, InsightRequest, Period, Problem, Snapshot
from .fixture import demo
from .metrics import measure, midnight


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings()

    cache: OrderedDict[tuple[str, str, str], dict] = OrderedDict()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = await run_in_threadpool(db.connect, cfg.database_path)
        app.state.engine = engine
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if cfg.github_token:
            headers["Authorization"] = "Bearer " + cfg.github_token.get_secret_value()
        async with httpx.AsyncClient(
            base_url="https://api.github.com", headers=headers, timeout=12, follow_redirects=False
        ) as gh:
            app.state.gh = gh
            ai = (
                AsyncOpenAI(
                    api_key=cfg.openai_api_key.get_secret_value(),
                    timeout=15,
                    max_retries=0,
                    base_url="https://api.openai.com/v1",
                )
                if cfg.ai_provider == "api" and cfg.openai_api_key
                else None
            )
            app.state.ai = CodexCLI(cfg.codex_executable) if cfg.ai_provider == "codex" else ai
            app.state.lock = asyncio.Lock()
            app.state.github_resume = 0.0
            app.state.ai_lock = asyncio.Lock()
            try:
                await run_in_threadpool(db.replace, engine, *demo(), only_if_empty=True)
                yield
            finally:
                if ai:
                    await ai.close()
                await run_in_threadpool(engine.dispose)

    app = FastAPI(title="DevPulse", version="0.1.0", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.middleware("http")
    async def local_writes(request: Request, call_next):
        if request.method == "POST" and request.headers.get("origin") not in {
            None,
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:8000",
            "http://127.0.0.1:8000",
        }:
            return JSONResponse(
                {"code": "invalid_origin", "message": "Use the local dashboard."}, 403
            )
        return await call_next(request)

    @app.exception_handler(Problem)
    async def problem(request: Request, exc: Problem):
        return JSONResponse(
            {"code": exc.code, "message": exc.message},
            status_code=exc.status,
            headers={"Retry-After": str(exc.retry_after)} if exc.retry_after else None,
        )

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        return JSONResponse(
            {"code": "invalid_request", "message": "Check dates, range length and snapshot ID."},
            422,
        )

    def snapshot(period: Period) -> Snapshot:
        info, pulls = db.read(app.state.engine, period)
        return measure(period, info, pulls)

    @app.get("/health", response_model=Health)
    def health():
        info, _ = db.read(app.state.engine)
        return {
            "status": "ok",
            "coverage": info,
            "sync_repo": cfg.github_repo,
            "ai_configured": (
                app.state.ai.executable is not None
                if isinstance(app.state.ai, CodexCLI)
                else app.state.ai is not None
            ),
        }

    @app.get("/api/metrics")
    def metrics(period: Annotated[Period, Query()]) -> Snapshot:
        return snapshot(period)

    @app.post("/api/insights", response_model=Insight)
    async def insights(body: InsightRequest):
        snap = await run_in_threadpool(snapshot, Period(start=body.start, end=body.end))
        if body.snapshot_id != snap.snapshot_id:
            raise Problem(409, "snapshot_changed", "Reload metrics before requesting an insight.")
        model = "codex" if cfg.ai_provider == "codex" else cfg.openai_model
        key = (snap.snapshot_id, model, insight.VERSION)
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
        if app.state.ai_lock.locked():
            raise Problem(409, "insight_busy", "An analysis is running. Retry when it finishes.")
        try:
            async with app.state.ai_lock, asyncio.timeout(90 if cfg.ai_provider == "codex" else 32):
                result = await insight.generate(app.state.ai, model, snap)
                cache[key] = result
                if len(cache) > 32:
                    cache.popitem(last=False)
                return result
        except TimeoutError:
            code = "codex_timeout" if cfg.ai_provider == "codex" else "openai_timeout"
            raise Problem(504, code, "Analysis exceeded its time budget.") from None

    @app.post("/api/sync")
    async def sync() -> Coverage:
        if app.state.lock.locked():
            raise Problem(409, "sync_busy", "A synchronization is already running.")
        async with app.state.lock:
            delay = math.ceil(app.state.github_resume - monotonic())
            if delay > 0:
                raise Problem(
                    503,
                    "github_rate_limit",
                    f"GitHub rate limit reached. Retry in {delay}s.",
                    delay,
                )
            end = datetime.now(UTC).date()
            start = end - timedelta(days=cfg.sync_days)
            try:
                async with asyncio.timeout(120):
                    data = await github.fetch(
                        app.state.gh, cfg.github_repo, midnight(start), midnight(end)
                    )
            except Problem as exc:
                if exc.retry_after:
                    app.state.github_resume = monotonic() + exc.retry_after
                raise
            except TimeoutError:
                raise Problem(
                    504, "sync_timeout", "Sync timed out. Existing data is intact."
                ) from None
            info = Coverage(
                repo=cfg.github_repo,
                source="github",
                start=start,
                end=end,
                synced_at=datetime.now(UTC),
            )
            await run_in_threadpool(db.replace, app.state.engine, info, data)
            logging.getLogger("uvicorn.error").info(
                json.dumps(dict(event="sync", repo=info.repo, count=len(data)))
            )
            return info

    return app


app = create_app()
