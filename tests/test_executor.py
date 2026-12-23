import asyncio
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path

import httpx

from app.config import Settings
from app.executor import ToolExecutor


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        evidence_base_url="http://evidence.test",
        notes_dir=tmp_path / "notes",
        runtime_dir=tmp_path / "runtime",
    )


def test_executor_records_successful_tool_step(tmp_path: Path) -> None:
    started_at = datetime(2026, 10, 21, 10, 0, tzinfo=UTC)
    timestamps = iter([started_at, started_at + timedelta(milliseconds=125)])
    perf_values = iter([10.0, 10.125])
    executor = ToolExecutor(
        _settings(tmp_path),
        clock=lambda: next(timestamps),
        timer=lambda: next(perf_values),
    )

    step = asyncio.run(
        executor.execute(
            step_index=1,
            purpose="计算比例",
            tool="calculator",
            arguments={"expression": "(5 - 3) / 3 * 100"},
        )
    )

    assert step.status == "succeeded"
    assert step.observation == "计算结果为 66.666666666667。"
    assert step.tool_call.tool == "calculator"
    assert step.tool_call.arguments == {"expression": "(5 - 3) / 3 * 100"}
    assert step.tool_call.argument_summary == (
        'expression="(5 - 3) / 3 * 100"'
    )
    assert step.tool_call.latency_ms == 125.0
    assert step.tool_call.result is not None
    assert step.tool_call.result.outcome == "ok"
    assert step.tool_call.error is None


def test_executor_records_rejected_or_failed_steps(tmp_path: Path) -> None:
    executor = ToolExecutor(_settings(tmp_path))

    failed = asyncio.run(
        executor.execute(
            step_index=1,
            purpose="计算非法表达式",
            tool="calculator",
            arguments={"expression": "1 / 0"},
        )
    )
    rejected = asyncio.run(
        executor.execute(
            step_index=2,
            purpose="执行非法工具参数",
            tool="calculator",
            arguments={"expression": ""},
        )
    )

    assert failed.status == "failed"
    assert failed.tool_call.error is not None
    assert failed.tool_call.error.code == "calculator_invalid_expression"
    assert rejected.status == "rejected"
    assert rejected.tool_call.error is not None
    assert rejected.tool_call.error.code == "tool_rejected"
    for step in (failed, rejected):
        assert step.tool_call.latency_ms >= 0
        assert step.tool_call.completed_at is not None


def test_executor_records_timeout_with_retryable_error(
    tmp_path: Path,
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timed out", request=request)

    transport = httpx.MockTransport(handler)
    async def run() -> object:
        async with httpx.AsyncClient(transport=transport) as client:
            executor = ToolExecutor(_settings(tmp_path), client=client)
            return await executor.execute(
                step_index=1,
                purpose="检索证据",
                tool="rag_search",
                arguments={"query": "默认检索策略", "top_k": 5},
            )

    step = asyncio.run(run())

    assert step.status == "timed_out"
    assert step.tool_call.status == "timed_out"
    assert step.tool_call.error is not None
    assert step.tool_call.error.code == "tool_timeout"
    assert step.tool_call.error.retryable is True
    assert step.tool_call.attempt == 2
    assert calls == 2
    assert step.tool_call.error.details["endpoint"] == "/api/v1/retrieve"


def test_executor_does_not_copy_note_content_into_summary(
    tmp_path: Path,
) -> None:
    content = "secret body " * 20
    executor = ToolExecutor(_settings(tmp_path))

    step = asyncio.run(
        executor.execute(
            step_index=1,
            purpose="保存研究笔记",
            tool="save_note",
            arguments={"title": "结果", "content": content},
        )
    )

    assert step.status == "succeeded"
    assert "secret body" not in step.tool_call.argument_summary
    assert f"content_chars={len(content)}" in step.tool_call.argument_summary


def test_executor_injects_request_collection(tmp_path: Path) -> None:
    requests: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "query": "默认检索策略",
                "hits": [],
                "trace_id": "trace_search",
            },
        )

    async def run() -> object:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            executor = ToolExecutor(
                _settings(tmp_path),
                collection="research",
                client=client,
            )
            return await executor.execute(
                step_index=1,
                purpose="检索证据",
                tool="rag_search",
                arguments={"query": "默认检索策略", "top_k": 5},
            )

    step = asyncio.run(run())

    assert step.tool_call.tool == "rag_search"
    assert requests == [
        {
            "query": "默认检索策略",
            "collection": "research",
            "top_k": 5,
        }
    ]


def test_executor_retries_http_5xx_once(tmp_path: Path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, json={"detail": "temporary"})
        return httpx.Response(
            200,
            json={
                "query": "默认检索策略",
                "hits": [],
                "trace_id": "trace_search_retry",
            },
        )

    async def run() -> object:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            executor = ToolExecutor(_settings(tmp_path), client=client)
            return await executor.execute(
                step_index=1,
                purpose="重试检索",
                tool="rag_search",
                arguments={"query": "默认检索策略", "top_k": 5},
            )

    step = asyncio.run(run())

    assert calls == 2
    assert step.status == "succeeded"
    assert step.tool_call.attempt == 2
    assert step.tool_call.result is not None
    assert step.tool_call.result.outcome == "insufficient_evidence"


def test_executor_does_not_retry_http_4xx(tmp_path: Path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, json={"detail": "bad request"})

    async def run() -> object:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            executor = ToolExecutor(_settings(tmp_path), client=client)
            return await executor.execute(
                step_index=1,
                purpose="执行非法请求",
                tool="rag_answer",
                arguments={"query": "默认检索策略", "top_k": 5},
            )

    step = asyncio.run(run())

    assert calls == 1
    assert step.status == "failed"
    assert step.tool_call.attempt == 1
    assert step.tool_call.error is not None
    assert step.tool_call.error.code == "tool_http_error"
