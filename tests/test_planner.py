import asyncio
from datetime import UTC, datetime
import json
from pathlib import Path

from app.config import Settings
from app.planner import ResearchPlanner


NOW = datetime(2026, 10, 23, 2, 0, tzinfo=UTC)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        llm_api_key="test-key",
        runtime_dir=tmp_path / "runtime",
        notes_dir=tmp_path / "notes",
    )


def _valid_plan() -> dict[str, object]:
    return {
        "objective": "比较默认检索策略",
        "steps": [
            {
                "purpose": "检索评测证据",
                "tool": "rag_search",
                "arguments": {"query": "context_k 对比", "top_k": 5},
            },
            {
                "purpose": "总结证据",
                "tool": "rag_answer",
                "arguments": {"query": "默认策略", "top_k": 5},
            },
        ],
    }


def test_planner_creates_one_validated_plan_in_one_call(
    tmp_path: Path,
) -> None:
    calls: list[list[dict[str, str]]] = []

    async def complete(messages: list[dict[str, str]]) -> str:
        calls.append(messages)
        return json.dumps(_valid_plan(), ensure_ascii=False)

    planner = ResearchPlanner(
        _settings(tmp_path),
        completer=complete,
        clock=lambda: NOW,
    )
    decision = asyncio.run(
        planner.plan("比较默认检索策略", max_steps=6)
    )

    assert decision.run_status == "plan_validated"
    assert decision.plan.status == "accepted"
    assert len(decision.plan.steps) == 2
    assert len(calls) == 1
    assert "collection 由运行请求注入" in calls[0][0]["content"]


def test_planner_does_not_repair_an_empty_plan(
    tmp_path: Path,
) -> None:
    calls = 0

    async def complete(messages: list[dict[str, str]]) -> str:
        nonlocal calls
        calls += 1
        return json.dumps(
            {"objective": "不在证据范围内", "steps": []},
            ensure_ascii=False,
        )

    planner = ResearchPlanner(
        _settings(tmp_path),
        completer=complete,
        clock=lambda: NOW,
    )
    decision = asyncio.run(planner.plan("闲聊"))

    assert calls == 1
    assert decision.run_status == "refused"
    assert decision.error is not None
    assert decision.error.code == "plan_empty"


def test_planner_repairs_invalid_json_once(tmp_path: Path) -> None:
    responses = iter(
        [
            "not-json",
            json.dumps(_valid_plan(), ensure_ascii=False),
        ]
    )
    calls = 0

    async def complete(messages: list[dict[str, str]]) -> str:
        nonlocal calls
        calls += 1
        return next(responses)

    planner = ResearchPlanner(
        _settings(tmp_path),
        completer=complete,
        clock=lambda: NOW,
    )
    decision = asyncio.run(planner.plan("比较默认检索策略"))

    assert calls == 2
    assert decision.run_status == "plan_validated"
    assert decision.plan.status == "accepted"
