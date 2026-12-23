import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.config import Settings
from app.executor import ToolExecutor
from app.models import (
    AgentRunRequest,
    AgentRunTrace,
    EvidenceCitation,
    ReportFinding,
    ResearchReport,
)
from app.storage import (
    TracePersistenceError,
    TraceStore,
    build_runtime_config,
)


RUN_ID = "run_0123456789ab"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        evidence_base_url="http://evidence.test",
        runtime_dir=tmp_path / "runtime",
        notes_dir=tmp_path / "notes",
    )


def test_trace_persists_report_and_failed_tool_step(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    started_at = datetime(2026, 10, 23, 2, 0, tzinfo=UTC)
    timestamps = iter(
        [
            started_at,
            started_at + timedelta(milliseconds=10),
            started_at + timedelta(milliseconds=20),
            started_at + timedelta(milliseconds=30),
        ]
    )
    perf_values = iter([1.0, 1.01, 2.0, 2.01])
    executor = ToolExecutor(
        settings,
        clock=lambda: next(timestamps),
        timer=lambda: next(perf_values),
    )

    successful = asyncio.run(
        executor.execute(
            step_index=1,
            purpose="计算比例",
            tool="calculator",
            arguments={"expression": "(5 - 3) / 3 * 100"},
        )
    )
    failed = asyncio.run(
        executor.execute(
            step_index=2,
            purpose="执行失败计算",
            tool="calculator",
            arguments={"expression": "1 / 0"},
        )
    )

    citation = EvidenceCitation(
        citation_id="C1",
        chunk_id="chunk_1",
        source="evals.md",
        quote="context_k=5",
        start_char=0,
        end_char=11,
        evidence_trace_id="trace_answer",
    )
    report = ResearchReport(
        report_id="report_0123456789ab",
        run_id=RUN_ID,
        question="比较默认检索策略",
        status="partial",
        summary="检索证据可用，但计算步骤失败。",
        findings=[
            ReportFinding(
                finding_id="finding_1",
                text="默认上下文数量为 5。",
                citation_ids=["C1"],
            )
        ],
        citations=[citation],
        generated_at=started_at + timedelta(seconds=1),
        model="deepseek-chat",
    )
    trace = AgentRunTrace(
        run_id=RUN_ID,
        request=AgentRunRequest(question="比较默认检索策略"),
        runtime_config=build_runtime_config(
            settings,
            collection="default",
        ),
        status="partial",
        steps=[successful, failed],
        report=report,
        errors=[failed.tool_call.error],
        started_at=started_at,
        completed_at=started_at + timedelta(seconds=2),
    )

    store = TraceStore(settings.runtime_dir)
    path = store.save(trace)
    payload = json.loads(path.read_text(encoding="utf-8"))
    loaded = store.load(RUN_ID)

    assert path == settings.runtime_dir / "runs" / f"{RUN_ID}.json"
    assert path.read_text(encoding="utf-8").endswith("\n")
    assert payload["steps"][1]["status"] == "failed"
    assert payload["steps"][1]["tool_call"]["error"]["code"] == (
        "calculator_invalid_expression"
    )
    assert payload["report"]["findings"][0]["citation_ids"] == ["C1"]
    assert payload["report"]["citations"][0]["chunk_id"] == "chunk_1"
    assert "llm_api_key" not in path.read_text(encoding="utf-8")
    assert loaded == trace


def test_store_returns_none_for_missing_trace(tmp_path: Path) -> None:
    assert TraceStore(tmp_path / "runtime").load(RUN_ID) is None


def test_store_rejects_path_traversal(tmp_path: Path) -> None:
    store = TraceStore(tmp_path / "runtime")

    try:
        store.load("../escape")
    except TracePersistenceError as exc:
        assert exc.code == "trace_write_failed"
    else:
        raise AssertionError("path traversal must be rejected")
