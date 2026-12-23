import asyncio
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.models import AgentRunRequest, AgentStep, ToolCall, ToolResult
from app.orchestrator import AgentOrchestrator
from app.reporter import ResearchReporter
from app.storage import TraceStore
from app.validator import validate_plan


NOW = datetime(2026, 10, 23, 3, 0, tzinfo=UTC)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        evidence_base_url="http://evidence.test",
        runtime_dir=tmp_path / "runtime",
        notes_dir=tmp_path / "notes",
    )


def _answer_step() -> AgentStep:
    quote = "context_k=5"
    result = ToolResult(
        outcome="ok",
        summary="EvidenceLab 返回回答和 1 条引用。",
        data={
            "answer_id": "answer_1",
            "query": "默认检索策略",
            "answer": "默认上下文数量是 5。[C1]",
            "citations": [
                {
                    "citation_id": "C1",
                    "chunk_id": "chunk_1",
                    "source": "evals.md",
                    "heading_path": ["评测"],
                    "quote": quote,
                    "start_char": 0,
                    "end_char": len(quote),
                    "evidence_trace_id": None,
                }
            ],
            "claims": [],
            "trace_id": "trace_answer",
            "model": "deepseek-chat",
            "latency_ms": 10.0,
            "token_usage": {},
        },
        evidence_trace_ids=["trace_answer"],
    )
    return AgentStep(
        step_index=1,
        purpose="回答问题",
        status="succeeded",
        tool_call=ToolCall(
            call_id="call_0123456789ab",
            tool="rag_answer",
            arguments={"query": "默认检索策略", "top_k": 5},
            argument_summary='query="默认检索策略"; top_k=5',
            status="succeeded",
            started_at=NOW,
            completed_at=NOW + timedelta(milliseconds=10),
            latency_ms=10.0,
            result=result,
        ),
        observation=result.summary,
    )


def _report_json() -> str:
    return json.dumps(
        {
            "summary": "默认上下文数量为 5。",
            "findings": [
                {
                    "text": "默认上下文数量为 5。",
                    "citation_ids": ["C1"],
                }
            ],
        },
        ensure_ascii=False,
    )


class _FixedPlanner:
    def __init__(self) -> None:
        self.decision = validate_plan(
            {
                "objective": "确认默认检索策略",
                "steps": [
                    {
                        "purpose": "回答问题",
                        "tool": "rag_answer",
                        "arguments": {
                            "query": "默认检索策略",
                            "top_k": 5,
                        },
                    }
                ],
            },
            now=NOW,
        )

    async def plan(
        self,
        question: str,
        *,
        max_steps: int | None = None,
    ):
        return self.decision


class _FixedExecutor:
    async def execute(self, **kwargs) -> AgentStep:
        return _answer_step()


def _orchestrator(tmp_path: Path) -> AgentOrchestrator:
    settings = _settings(tmp_path)

    async def reporter_complete(messages: list[dict[str, str]]) -> str:
        return _report_json()

    timestamps = iter([NOW, NOW + timedelta(seconds=1)])
    return AgentOrchestrator(
        settings,
        planner=_FixedPlanner(),
        reporter=ResearchReporter(
            settings,
            completer=reporter_complete,
            clock=lambda: NOW,
        ),
        executor_factory=lambda collection: _FixedExecutor(),
        clock=lambda: next(timestamps),
    )


def test_orchestrator_runs_and_persists_complete_chain(
    tmp_path: Path,
) -> None:
    orchestrator = _orchestrator(tmp_path)
    request = AgentRunRequest(
        question="默认检索策略是什么？",
        collection="research",
    )

    response = asyncio.run(
        orchestrator.run(request, executor=_FixedExecutor())
    )

    assert response.status == "completed"
    assert response.report is not None
    assert response.report.status == "completed"
    assert response.steps[0].status == "succeeded"
    assert response.errors == []
    assert response.duration_ms == 1000.0

    trace = TraceStore(
        orchestrator.settings.runtime_dir
    ).load(response.run_id)
    assert trace is not None
    assert trace.report == response.report
    assert trace.runtime_config["collection"] == "research"


def test_reporter_falls_back_to_deterministic_evidence(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)

    async def failing_complete(messages: list[dict[str, str]]) -> str:
        raise RuntimeError("model unavailable")

    reporter = ResearchReporter(
        settings,
        completer=failing_complete,
        clock=lambda: NOW,
    )
    decision = asyncio.run(
        reporter.report(
            run_id="run_0123456789ab",
            question="默认检索策略是什么？",
            steps=[_answer_step()],
        )
    )

    assert decision.used_fallback is True
    assert decision.report.status == "partial"
    assert decision.report.findings[0].citation_ids == ["C1"]
    assert decision.error is not None
    assert decision.error.code == "report_generation_failed"


def test_run_and_trace_endpoints_share_the_same_record(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    store = TraceStore(settings.runtime_dir)
    orchestrator = _orchestrator(tmp_path)
    app = create_app(
        settings,
        orchestrator=orchestrator,
        trace_store=store,
    )

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/agent/run",
            json={
                "question": "默认检索策略是什么？",
                "collection": "research",
            },
        )
        run_id = response.json()["run_id"]
        trace_response = client.get(f"/api/v1/agent/runs/{run_id}")

    assert response.status_code == 200
    assert response.json()["status"] == "completed"
    assert trace_response.status_code == 200
    assert trace_response.json()["run_id"] == run_id
    assert trace_response.json()["report"] == response.json()["report"]


def test_missing_trace_endpoint_returns_404(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/agent/runs/run_0123456789ab"
        )

    assert response.status_code == 404
