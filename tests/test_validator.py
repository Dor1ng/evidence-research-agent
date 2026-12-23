from datetime import UTC, datetime

from app.validator import validate_plan


NOW = datetime(2026, 10, 23, 1, 0, tzinfo=UTC)


def _step(
    tool: str,
    *,
    purpose: str = "执行研究步骤",
    arguments: dict[str, object] | None = None,
) -> dict[str, object]:
    defaults: dict[str, dict[str, object]] = {
        "rag_search": {"query": "默认检索策略", "top_k": 5},
        "rag_answer": {"query": "默认检索策略", "top_k": 5},
        "calculator": {"expression": "1 + 1"},
        "save_note": {"title": "结论", "content": "证据摘要"},
    }
    return {
        "purpose": purpose,
        "tool": tool,
        "arguments": arguments or defaults.get(tool, {}),
    }


def _six_step_plan() -> dict[str, object]:
    return {
        "objective": "比较检索策略并记录结论",
        "steps": [
            _step("rag_search"),
            _step("rag_search"),
            _step("rag_search"),
            _step("rag_answer"),
            _step("rag_answer"),
            _step("save_note"),
        ],
    }


def test_empty_plan_is_refused_without_calling_any_tool() -> None:
    decision = validate_plan(
        {"objective": "没有可执行步骤", "steps": []},
        now=NOW,
    )

    assert decision.run_status == "refused"
    assert decision.plan.status == "rejected"
    assert decision.error is not None
    assert decision.error.code == "plan_empty"


def test_plan_without_evidence_tool_is_refused() -> None:
    decision = validate_plan(
        {
            "objective": "只做计算和记录",
            "steps": [_step("calculator"), _step("save_note")],
        },
        now=NOW,
    )

    assert decision.run_status == "refused"
    assert decision.plan.status == "rejected"
    assert decision.error is not None
    assert decision.error.code == "plan_missing_evidence_tool"


def test_six_step_plan_is_accepted_at_the_limit() -> None:
    decision = validate_plan(_six_step_plan(), now=NOW)

    assert decision.run_status == "plan_validated"
    assert decision.plan.status == "accepted"
    assert len(decision.plan.steps) == 6
    assert decision.error is None


def test_seven_step_plan_is_rejected() -> None:
    plan = _six_step_plan()
    plan["steps"] = [*plan["steps"], _step("save_note")]

    decision = validate_plan(plan, now=NOW)

    assert decision.run_status == "failed"
    assert decision.plan.status == "rejected"
    assert decision.error is not None
    assert decision.error.code == "plan_too_many_steps"
    assert decision.error.details["step_count"] == 7


def test_plan_respects_request_max_steps() -> None:
    decision = validate_plan(
        {
            "objective": "三步计划",
            "steps": [
                _step("rag_search"),
                _step("rag_answer"),
                _step("calculator"),
            ],
        },
        max_steps=2,
        now=NOW,
    )

    assert decision.run_status == "failed"
    assert decision.error is not None
    assert decision.error.code == "plan_too_many_steps"
    assert decision.error.details["max_steps"] == 2


def test_unknown_tool_and_injected_collection_are_rejected() -> None:
    unknown = validate_plan(
        {
            "objective": "使用未知工具",
            "steps": [_step("web_search")],
        },
        now=NOW,
    )
    injected = validate_plan(
        {
            "objective": "自行指定 collection",
            "steps": [
                _step(
                    "rag_search",
                    arguments={"query": "q", "collection": "private"},
                )
            ],
        },
        now=NOW,
    )

    assert unknown.error is not None
    assert unknown.error.code == "plan_tool_not_allowed"
    assert injected.error is not None
    assert injected.error.code == "plan_arguments_invalid"
