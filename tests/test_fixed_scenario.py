import asyncio
from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings
from app.executor import ToolExecutor
from app.fixed_scenario import (
    FIXED_SCENARIO_QUESTION,
    FIXED_SCENARIO_TOOLS,
    FixedScenarioPlanner,
    build_fixed_scenario_plan,
    fixed_scenario_problems,
)
from app.models import AgentRunRequest
from app.orchestrator import AgentOrchestrator
from app.reporter import ResearchReporter
from app.storage import TraceStore


NOW = datetime(2026, 10, 29, 2, 0, tzinfo=UTC)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        evidence_base_url="http://evidence.test",
        runtime_dir=tmp_path / "runtime",
        notes_dir=tmp_path / "notes",
        llm_api_key="test-key",
    )


def _search_response() -> dict[str, Any]:
    text = "每条回答必须返回真实 Chunk 引用。"
    return {
        "query": "EvidenceLab 如何保证每条回答可以追溯？",
        "trace_id": "trace_search_fixed",
        "hits": [
            {
                "chunk": {
                    "chunk_id": "chunk_fixed",
                    "document_id": "doc_demo",
                    "ordinal": 0,
                    "text": text,
                    "heading_path": ["可追溯性"],
                    "start_char": 0,
                    "end_char": len(text),
                    "sha256": "a" * 64,
                    "character_count": len(text),
                },
                "score": 0.95,
                "rank": 1,
                "retriever": "vector",
                "metadata": {},
            }
        ],
    }


def _answer_response() -> dict[str, Any]:
    quote = "每条回答必须返回真实 Chunk 引用。"
    return {
        "answer_id": "answer_fixed",
        "query": "EvidenceLab 如何保证每条回答可以追溯？",
        "answer": "回答必须返回真实 Chunk 引用。[C1]",
        "citations": [
            {
                "citation_id": "C1",
                "chunk_id": "chunk_fixed",
                "source": "demo.md",
                "heading_path": ["可追溯性"],
                "quote": quote,
                "start_char": 0,
                "end_char": len(quote),
            }
        ],
        "claims": [],
        "trace_id": "trace_answer_fixed",
        "model": "deepseek-chat",
        "latency_ms": 10.0,
        "token_usage": {},
    }


def test_fixed_plan_is_valid_and_covers_four_tools() -> None:
    decision = build_fixed_scenario_plan(now=NOW)

    assert decision.run_status == "plan_validated"
    assert decision.plan.status == "accepted"
    assert tuple(step.tool for step in decision.plan.steps) == FIXED_SCENARIO_TOOLS


def test_fixed_chain_runs_all_tools_and_persists_trace(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        if request.url.path == "/api/v1/retrieve":
            return httpx.Response(200, json=_search_response())
        return httpx.Response(200, json=_answer_response())

    async def reporter_complete(messages: list[dict[str, str]]) -> str:
        del messages
        return json.dumps(
            {
                "summary": "EvidenceLab 返回真实 Chunk 引用。",
                "findings": [
                    {
                        "text": "每条回答必须返回真实 Chunk 引用。",
                        "citation_ids": ["C1"],
                    }
                ],
            },
            ensure_ascii=False,
        )

    async def run() -> Any:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            executor = ToolExecutor(
                settings,
                collection="scenario",
                client=client,
            )
            orchestrator = AgentOrchestrator(
                settings,
                planner=FixedScenarioPlanner(clock=lambda: NOW),
                reporter=ResearchReporter(
                    settings,
                    completer=reporter_complete,
                    clock=lambda: NOW,
                ),
                trace_store=TraceStore(settings.runtime_dir),
                clock=lambda: NOW,
            )
            return await orchestrator.run(
                AgentRunRequest(
                    question=FIXED_SCENARIO_QUESTION,
                    collection="scenario",
                    max_steps=4,
                ),
                executor=executor,
            )

    response = asyncio.run(run())

    assert fixed_scenario_problems(response) == []
    assert tuple(step.tool_call.tool for step in response.steps) == (
        FIXED_SCENARIO_TOOLS
    )
    assert requests == ["/api/v1/retrieve", "/api/v1/answer"]
    assert response.report is not None
    assert len(response.report.saved_note_ids) == 1
    trace = TraceStore(settings.runtime_dir).load(response.run_id)
    assert trace is not None
    assert trace.steps == response.steps
    assert trace.report == response.report
