"""FastAPI entry point for Evidence Research Agent."""

import asyncio
import secrets

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.config import Settings, get_settings
from app.models import (
    AgentRunRequest,
    AgentRunResponse,
    AgentRunTrace,
    HealthResponse,
)
from app.orchestrator import AgentOrchestrator
from app.storage import TracePersistenceError, TraceStore


def create_app(
    settings: Settings | None = None,
    *,
    orchestrator: AgentOrchestrator | None = None,
    trace_store: TraceStore | None = None,
) -> FastAPI:
    """Create the application with injectable run dependencies."""

    resolved = settings or get_settings()
    resolved.ensure_directories()
    resolved_store = trace_store or TraceStore(resolved.runtime_dir)
    resolved_orchestrator = orchestrator or AgentOrchestrator(
        resolved,
        trace_store=resolved_store,
    )

    application = FastAPI(
        title=resolved.app_name,
        version=__version__,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=resolved.web_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )
    jobs = {}

    @application.post("/api/v1/agent/jobs", status_code=202, tags=["agent"])
    async def start(request: AgentRunRequest):
        if len(jobs) >= 8:
            raise HTTPException(429, "Agent 忙，请稍后再试")
        run_id = f"run_{secrets.token_hex(6)}"
        events = []

        async def background():
            try:
                await resolved_orchestrator.run(
                    request, run_id=run_id, on_event=events.append
                )
            except Exception as exc:
                events.append(
                    dict(seq=len(events) + 1, kind="error", message=type(exc).__name__)
                )
                asyncio.get_running_loop().call_later(60, jobs.pop, run_id, None)
            else:
                jobs.pop(run_id, None)

        jobs[run_id] = (events, asyncio.create_task(background()))
        return {"run_id": run_id}

    @application.get("/api/v1/agent/jobs/{run_id}", tags=["agent"])
    async def poll(run_id: str, after: int = Query(0, ge=0)):
        if run_id in jobs:
            events, task = jobs[run_id]
            return dict(run_id=run_id, events=events[after:], done=task.done())
        trace = await get_agent_run(run_id)
        return dict(run_id=run_id, events=trace.decisions[after:], done=True)

    @application.get(
        "/api/v1/health",
        response_model=HealthResponse,
        tags=["system"],
    )
    async def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            app=resolved.app_name,
            version=__version__,
            evidence_base_url=resolved.evidence_base_url,
        )

    @application.post(
        "/api/v1/agent/run",
        response_model=AgentRunResponse,
        tags=["agent"],
    )
    async def run_agent(request: AgentRunRequest) -> AgentRunResponse:
        try:
            return await resolved_orchestrator.run(request)
        except TracePersistenceError as exc:
            raise HTTPException(
                status_code=503,
                detail=exc.message,
            ) from exc

    @application.get(
        "/api/v1/agent/runs/{run_id}",
        response_model=AgentRunTrace,
        tags=["agent"],
    )
    async def get_agent_run(run_id: str) -> AgentRunTrace:
        try:
            trace = resolved_store.load(run_id)
        except TracePersistenceError as exc:
            raise HTTPException(
                status_code=404,
                detail="Agent Trace 不存在或无法读取。",
            ) from exc
        if trace is None:
            raise HTTPException(
                status_code=404,
                detail="Agent Trace 不存在。",
            )
        return trace

    return application


app = create_app()
