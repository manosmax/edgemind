"""REST API of the gateway (FastAPI).

POST /ask       synchronous operator question: waits for the answer, or returns
                HTTP 429 + Retry-After immediately if the high queue is full.
GET  /status    scheduler snapshot (queues, in-flight, workers)
GET  /metrics   latency per class (p50 / p95 / max) and rejected counts
GET  /latest    newest result per task and room (summaries, exports, gap fills)
POST /reports   ask the cloud for a building report {"date": "2004-03-01"}
GET  /reports   pending report jobs and the latest reports
POST /periodic/{task}?repeat=N  run a periodic task now: summary | gap_fill | export
                (used by scripts/demo_burst.py to create a load burst)
GET  /building  rooms and floors (for the dashboard)
GET  /config    how the dashboard reaches the broker over WebSocket
GET  /healthz   liveness check (no token needed)
GET  /          the dashboard (static files in gateway/static/, no token needed;
                the page asks for the token and sends it with every API call)

Every API route except /healthz requires the header
    Authorization: Bearer <EDGEMIND_API_TOKEN>
"""

from __future__ import annotations

import asyncio
import hmac
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from common.schemas import AskRequest, AskResponse, ResultStatus

STATIC_DIR = Path(__file__).parent / "static"
BEARER = HTTPBearer(auto_error=False)  # reads "Authorization: Bearer <token>"


class ReportRequest(BaseModel):
    date: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")  # default: current day


def create_app(
    scheduler,
    ask_timeout_s: float = 30.0,
    dashboard: dict | None = None,
    reports=None,
    api_token: str | None = None,
    periodic=None,
) -> FastAPI:
    """`dashboard` = {mqtt_url, mqtt_username, mqtt_password} handed to the browser.
    `api_token` = required bearer token (None only in unit tests)."""
    dashboard = dashboard or {}
    app = FastAPI(title="EdgeMind gateway", version="0.1.0")

    def check_token(cred: Annotated[HTTPAuthorizationCredentials | None, Depends(BEARER)]):
        if api_token is None:
            return
        # compare_digest takes the same time for any wrong token (no timing leak)
        if cred is None or not hmac.compare_digest(cred.credentials.encode(), api_token.encode()):
            raise HTTPException(401, "missing or wrong API token",
                                headers={"WWW-Authenticate": "Bearer"})  # fmt: skip

    api = APIRouter(dependencies=[Depends(check_token)])  # all routes below need the token

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @api.post("/ask", response_model=AskResponse)
    async def ask(req: AskRequest):
        t0 = time.time()
        decision, job, future = scheduler.ask(req.question, req.room)
        if not decision.admitted:
            return JSONResponse(
                status_code=429,
                content={"detail": "rejected: busy", "reason": decision.reason,
                         "retry_after_s": decision.retry_after_s},
                headers={"Retry-After": str(decision.retry_after_s)},
            )  # fmt: skip
        try:
            result = await asyncio.wait_for(asyncio.wrap_future(future), ask_timeout_s)
        except TimeoutError:
            scheduler.forget(job.job_id)
            raise HTTPException(504, f"no answer within {ask_timeout_s:g} s") from None
        if result.status != ResultStatus.DONE:
            raise HTTPException(503, f"job {result.status.value}: {result.reason}")
        return AskResponse(
            job_id=job.job_id,
            answer=result.output or "",
            worker_id=result.worker_id,
            latency_s=round(time.time() - t0, 3),
        )

    @api.get("/status")
    def status():
        return scheduler.status().model_dump()

    @api.get("/metrics")
    def metrics():
        snap = scheduler.adm.snapshot()
        return {
            "latency": scheduler.metrics.summary(),
            "rejected": snap["rejected"],
            "requeued": snap["requeued"],
        }

    @api.get("/latest")
    def latest(task: str | None = None):
        results = list(scheduler.latest.values())
        if task:
            results = [r for r in results if r.task.value == task]
        return [r.model_dump() for r in sorted(results, key=lambda r: -r.finished_at)]

    @api.post("/reports", status_code=202)
    def request_report(req: ReportRequest):
        if reports is None:
            raise HTTPException(404, "no cloud tier configured")
        latest = scheduler.telemetry.latest_ts
        date = req.date or datetime.fromtimestamp(latest, UTC).strftime("%Y-%m-%d")
        job, reason = reports.request(date)
        if job is None:
            return JSONResponse(
                status_code=429,
                content={"detail": "rejected: busy", "reason": reason},
                headers={"Retry-After": "60"},
            )
        return {"job_id": job.job_id, "date": date}

    @api.get("/reports")
    def list_reports():
        if reports is None:
            return {"pending": [], "latest": []}
        return {
            "pending": [j.model_dump() for j, _ in reports.pending.values()],
            "latest": [r.model_dump() for r in reports.latest.values()],
        }

    @api.post("/periodic/{task}", status_code=202)
    def run_periodic(task: Literal["summary", "gap_fill", "export"], repeat: int = 1):
        if periodic is None:
            raise HTTPException(404, "periodic jobs are not enabled")
        if not 1 <= repeat <= 10:
            raise HTTPException(422, "repeat must be 1..10")
        before = scheduler.adm.snapshot()["queued"]
        for _ in range(repeat):
            getattr(periodic, f"run_{task}")()
        return {"task": task, "repeat": repeat, "queued_before": before,
                "queued_after": scheduler.adm.snapshot()["queued"]}  # fmt: skip

    @api.get("/building")
    def building():
        b = scheduler.building
        return {"name": b.name, "floors": b.floors, "rooms": [asdict(r) for r in b.rooms.values()]}

    @api.get("/config")
    def config():
        return {k: dashboard.get(k) for k in ("mqtt_url", "mqtt_username", "mqtt_password")}

    app.include_router(api)
    # Mounted last so the API routes above take precedence.
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="dashboard")
    return app
