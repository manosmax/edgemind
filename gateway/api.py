"""REST API of the gateway (FastAPI).

POST /ask       synchronous operator question: waits for the answer, or returns
                HTTP 429 + Retry-After immediately if the high queue is full.
GET  /status    scheduler snapshot (queues, in-flight, workers)
GET  /metrics   latency per class (p50 / p95 / max) and rejected counts
GET  /latest    newest result per task and room (summaries, exports, gap fills)
GET  /healthz   liveness check (no token needed)
"""

from __future__ import annotations

import asyncio
import time

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse

from common.schemas import AskRequest, AskResponse, ResultStatus


def create_app(scheduler, ask_timeout_s: float = 30.0) -> FastAPI:
    app = FastAPI(title="EdgeMind gateway", version="0.1.0")

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.post("/ask", response_model=AskResponse)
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

    @app.get("/status")
    def status():
        return scheduler.status().model_dump()

    @app.get("/metrics")
    def metrics():
        snap = scheduler.adm.snapshot()
        return {
            "latency": scheduler.metrics.summary(),
            "rejected": snap["rejected"],
            "requeued": snap["requeued"],
        }

    @app.get("/latest")
    def latest(task: str | None = None):
        results = list(scheduler.latest.values())
        if task:
            results = [r for r in results if r.task.value == task]
        return [r.model_dump() for r in sorted(results, key=lambda r: -r.finished_at)]

    return app
