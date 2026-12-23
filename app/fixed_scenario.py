"""Deterministic all-tool acceptance scenario for Agent v0."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from app.models import AgentRunResponse
from app.validator import PlanDecision, validate_plan


FIXED_SCENARIO_QUESTION = (
    "复验 EvidenceLab 如何保证回答可追溯，计算 (5 - 3) / 3 * 100，"
    "并保存一条研究笔记。"
)
FIXED_SCENARIO_TOOLS = (
    "rag_search",
    "rag_answer",
    "calculator",
    "save_note",
)


def build_fixed_scenario_plan(
    *,
    now: datetime | None = None,
) -> PlanDecision:
    """Return the plan used by the Agent v0 all-tool acceptance run."""

    return validate_plan(
        {
            "objective": "验证 Agent v0 四个固定工具的完整研究闭环",
            "steps": [
                {
                    "purpose": "检索 EvidenceLab 可追溯性证据",
                    "tool": "rag_search",
                    "arguments": {
                        "query": "EvidenceLab 如何保证每条回答可以追溯？",
                        "top_k": 5,
                    },
                },
                {
                    "purpose": "生成带真实引用的回答",
                    "tool": "rag_answer",
                    "arguments": {
                        "query": "EvidenceLab 如何保证每条回答可以追溯？",
                        "top_k": 5,
                    },
                },
                {
                    "purpose": "验证受限计算工具",
                    "tool": "calculator",
                    "arguments": {
                        "expression": "(5 - 3) / 3 * 100",
                    },
                },
                {
                    "purpose": "保存固定场景研究笔记",
                    "tool": "save_note",
                    "arguments": {
                        "title": "EvidenceLab 可追溯性复验",
                        "content": (
                            "Agent v0 固定场景已执行检索、引用回答、"
                            "计算和笔记保存；引用以 Trace 为准。"
                        ),
                    },
                },
            ],
        },
        max_steps=4,
        now=now,
    )


class FixedScenarioPlanner:
    """Planner adapter that emits the deterministic acceptance plan."""

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.clock = clock or (lambda: datetime.now(UTC))

    async def plan(
        self,
        question: str,
        *,
        max_steps: int | None = None,
    ) -> PlanDecision:
        del question
        if max_steps is not None and max_steps < len(FIXED_SCENARIO_TOOLS):
            return validate_plan(
                {"objective": "固定场景步数不足", "steps": []},
                max_steps=max_steps,
                now=self.clock(),
            )
        return build_fixed_scenario_plan(now=self.clock())


def fixed_scenario_problems(response: AgentRunResponse) -> list[str]:
    """Return acceptance failures for one fixed-scenario run."""

    problems: list[str] = []
    if response.status != "completed":
        problems.append(f"run status is {response.status}, expected completed")

    tool_names = [step.tool_call.tool for step in response.steps]
    if tuple(tool_names) != FIXED_SCENARIO_TOOLS:
        problems.append(
            f"tool sequence is {tool_names}, expected {list(FIXED_SCENARIO_TOOLS)}"
        )
    for step in response.steps:
        if step.status != "succeeded":
            problems.append(
                f"step {step.step_index} ({step.tool_call.tool}) is {step.status}"
            )

    report = response.report
    if report is None:
        problems.append("report is missing")
    else:
        if report.status != "completed":
            problems.append(
                f"report status is {report.status}, expected completed"
            )
        if not report.findings:
            problems.append("report has no findings")
        if not report.citations:
            problems.append("report has no citations")
        if not report.saved_note_ids:
            problems.append("report has no saved note ids")

    if response.errors:
        problems.append(f"run contains {len(response.errors)} errors")

    for step in response.steps:
        if step.tool_call.tool != "save_note":
            continue
        result = step.tool_call.result
        path = result.data.get("path") if result is not None else None
        if not isinstance(path, str) or not Path(path).is_file():
            problems.append("saved note file does not exist")

    return problems
