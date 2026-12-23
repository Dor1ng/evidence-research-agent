"""Deterministic research-plan validation."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
import secrets
from typing import Any, Literal, get_args

from pydantic import ValidationError

from app.models import (
    AgentError,
    CalculatorArguments,
    AnswerFrom,
    Comparison,
    NoteFrom,
    PlanStepDraft,
    RagAnswerArguments,
    RagSearchArguments,
    ResearchPlan,
    SaveNoteArguments,
    ToolName,
)


MAX_PLAN_STEPS = 6
EVIDENCE_TOOLS = frozenset({"rag_search", "rag_answer"})
TOOL_NAMES = frozenset(get_args(ToolName))
TOOL_LIMITS = {
    "rag_search": 3,
    "rag_answer": 2,
    "calculator": 2,
    "save_note": 1,
}
TOOL_ARGUMENT_MODELS = {
    "rag_search": RagSearchArguments,
    "rag_answer": RagAnswerArguments,
    "calculator": CalculatorArguments,
    "save_note": SaveNoteArguments,
}
PLAN_KEYS = frozenset({"objective", "steps"})
STEP_KEYS = frozenset({"step_id", "depends_on", "purpose", "tool", "arguments"})


@dataclass(frozen=True)
class PlanDecision:
    """Validated plan plus the run-state transition it implies."""

    plan: ResearchPlan
    error: AgentError | None
    run_status: Literal["plan_validated", "refused", "failed"]
    raw_output: dict[str, Any] | None = None


def _utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _objective_from(raw: Mapping[str, Any]) -> str:
    objective = raw.get("objective")
    if isinstance(objective, str) and objective.strip():
        return objective.strip()[:1000]
    return "未提供有效研究目标"


def _reject(
    *,
    raw: Mapping[str, Any],
    code: str,
    message: str,
    run_status: Literal["refused", "failed"],
    details: dict[str, Any] | None = None,
    steps: list[PlanStepDraft] | None = None,
    created_at: datetime | None = None,
) -> PlanDecision:
    rejection_reason = f"{code}: {message}"
    plan = ResearchPlan(
        plan_id=f"plan_{secrets.token_hex(6)}",
        objective=_objective_from(raw),
        steps=steps or [],
        status="rejected",
        created_at=_utc(created_at),
        rejection_reason=rejection_reason,
    )
    error = AgentError(
        code=code,
        message=message,
        scope="plan",
        retryable=False,
        details=details or {},
    )
    return PlanDecision(
        plan=plan,
        error=error,
        run_status=run_status,
        raw_output=dict(raw),
    )


def validate_plan(
    raw_plan: ResearchPlan | Mapping[str, Any],
    *,
    max_steps: int = MAX_PLAN_STEPS,
    now: datetime | None = None,
    prefix: tuple[PlanStepDraft, ...] = (),
    allow_literals: bool = True,
) -> PlanDecision:
    """Validate one planner output without executing any tool."""

    raw = (
        {
            "objective": raw_plan.objective,
            "steps": [step.model_dump(mode="python") for step in raw_plan.steps],
        }
        if isinstance(raw_plan, ResearchPlan)
        else dict(raw_plan)
    )
    created_at = _utc(now)

    if not 1 <= max_steps <= MAX_PLAN_STEPS:
        return _reject(
            raw=raw,
            code="plan_schema_invalid",
            message="max_steps 必须在 1 到 6 之间。",
            run_status="failed",
            details={"max_steps": max_steps},
            created_at=created_at,
        )

    unknown_plan_fields = sorted(set(raw) - PLAN_KEYS)
    if unknown_plan_fields:
        return _reject(
            raw=raw,
            code="plan_schema_invalid",
            message="研究计划包含未知字段。",
            run_status="failed",
            details={"unknown_fields": unknown_plan_fields},
            created_at=created_at,
        )

    objective = raw.get("objective")
    if (
        not isinstance(objective, str)
        or not objective.strip()
        or len(objective.strip()) > 1000
    ):
        return _reject(
            raw=raw,
            code="plan_schema_invalid",
            message="研究目标必须为非空字符串且不超过 1000 个字符。",
            run_status="failed",
            created_at=created_at,
        )

    raw_steps = raw.get("steps")
    if not isinstance(raw_steps, list):
        return _reject(
            raw=raw,
            code="plan_schema_invalid",
            message="steps 必须是数组。",
            run_status="failed",
            created_at=created_at,
        )

    if not raw_steps:
        return _reject(
            raw=raw,
            code="plan_empty",
            message="研究计划至少需要一个步骤。",
            run_status="refused",
            created_at=created_at,
        )

    if len(raw_steps) > MAX_PLAN_STEPS:
        return _reject(
            raw=raw,
            code="plan_too_many_steps",
            message="研究计划不能超过 6 步。",
            run_status="failed",
            details={"step_count": len(raw_steps), "max_steps": 6},
            created_at=created_at,
        )

    if len(raw_steps) + len(prefix) > max_steps:
        return _reject(
            raw=raw,
            code="plan_too_many_steps",
            message=f"研究计划超过本次运行上限 {max_steps} 步。",
            run_status="failed",
            details={"step_count": len(raw_steps), "max_steps": max_steps},
            created_at=created_at,
        )

    steps: list[PlanStepDraft] = []
    prior = {s.step_id: s.tool for s in prefix}
    for index, raw_step in enumerate(raw_steps):
        if not isinstance(raw_step, Mapping):
            return _reject(
                raw=raw,
                code="plan_schema_invalid",
                message=f"第 {index + 1} 步必须是对象。",
                run_status="failed",
                details={"step_index": index + 1},
                steps=steps,
                created_at=created_at,
            )

        unknown_step_fields = sorted(set(raw_step) - STEP_KEYS)
        if unknown_step_fields:
            return _reject(
                raw=raw,
                code="plan_schema_invalid",
                message=f"第 {index + 1} 步包含未知字段。",
                run_status="failed",
                details={
                    "step_index": index + 1,
                    "unknown_fields": unknown_step_fields,
                },
                steps=steps,
                created_at=created_at,
            )

        purpose = raw_step.get("purpose")
        if (
            not isinstance(purpose, str)
            or not purpose.strip()
            or len(purpose.strip()) > 300
        ):
            return _reject(
                raw=raw,
                code="plan_schema_invalid",
                message=f"第 {index + 1} 步的 purpose 无效。",
                run_status="failed",
                details={"step_index": index + 1},
                steps=steps,
                created_at=created_at,
            )

        tool = raw_step.get("tool")
        if not isinstance(tool, str) or tool not in TOOL_NAMES:
            return _reject(
                raw=raw,
                code="plan_tool_not_allowed",
                message=f"第 {index + 1} 步使用了不允许的工具。",
                run_status="failed",
                details={"step_index": index + 1, "tool": tool},
                steps=steps,
                created_at=created_at,
            )

        arguments = raw_step.get("arguments")
        if not isinstance(arguments, Mapping) or not arguments:
            return _reject(
                raw=raw,
                code="plan_arguments_invalid",
                message=f"第 {index + 1} 步参数必须是非空对象。",
                run_status="failed",
                details={"step_index": index + 1, "tool": tool},
                steps=steps,
                created_at=created_at,
            )

        if "collection" in arguments:
            return _reject(
                raw=raw,
                code="plan_arguments_invalid",
                message="collection 只能由运行请求注入。",
                run_status="failed",
                details={"step_index": index + 1, "tool": tool},
                steps=steps,
                created_at=created_at,
            )

        try:
            draft = PlanStepDraft.model_validate(dict(raw_step))
            sid = draft.step_id or f"s{len(prefix)+index+1}"
            if sid in prior or any(d not in prior for d in draft.depends_on):
                raise ValueError("duplicate step or forward dependency")
            refs = []
            if tool == "calculator" and (
                "operation" in arguments or not allow_literals
            ):
                validated_arguments = Comparison.model_validate(arguments)
                refs = [validated_arguments.base, validated_arguments.current]
                if refs[0].step == refs[1].step or any(
                    r.field != "number" for r in refs
                ):
                    raise ValueError("two distinct number references required")
            elif tool == "save_note" and ("source" in arguments or not allow_literals):
                validated_arguments = NoteFrom.model_validate(arguments)
                refs = [validated_arguments.source]
                if refs[0].field not in ("citations", "calculation"):
                    raise ValueError("unsupported note source")
            elif tool == "rag_answer" and isinstance(arguments.get("query"), dict):
                validated_arguments = AnswerFrom.model_validate(arguments)
                refs = [validated_arguments.query]
                if refs[0].field != "query":
                    raise ValueError("answer requires a search query")
            else:
                validated_arguments = TOOL_ARGUMENT_MODELS[tool].model_validate(
                    dict(arguments)
                )
            fields = {
                "query": "rag_search",
                "number": "rag_answer",
                "citations": "rag_answer",
                "calculation": "calculator",
            }
            if any(prior.get(r.step) != fields[r.field] for r in refs):
                raise ValueError("invalid producer or forward reference")
            dependencies = list(
                dict.fromkeys([*draft.depends_on, *(r.step for r in refs)])
            )
            prior[sid] = tool
        except ValueError as exc:
            return _reject(
                raw=raw,
                code="plan_arguments_invalid",
                message=f"第 {index + 1} 步参数不符合工具契约。",
                run_status="failed",
                details={
                    "step_index": index + 1,
                    "tool": tool,
                    "validation_errors": (
                        exc.errors(
                            include_url=False,
                            include_context=False,
                        )
                        if isinstance(exc, ValidationError)
                        else [str(exc)]
                    ),
                },
                steps=steps,
                created_at=created_at,
            )

        steps.append(
            PlanStepDraft(
                step_id=sid,
                depends_on=dependencies,
                purpose=purpose.strip(),
                tool=tool,
                arguments=validated_arguments.model_dump(
                    mode="python",
                    exclude_unset=True,
                ),
            )
        )

    tool_counts = Counter(step.tool for step in (*prefix, *steps))
    exceeded = {
        tool: count for tool, count in tool_counts.items() if count > TOOL_LIMITS[tool]
    }
    if exceeded:
        return _reject(
            raw=raw,
            code="plan_tool_limit_exceeded",
            message="研究计划超过了单项工具调用次数上限。",
            run_status="failed",
            details={"tool_counts": exceeded},
            steps=steps,
            created_at=created_at,
        )

    if not any(step.tool == "rag_answer" for step in (*prefix, *steps)):
        return _reject(
            raw=raw,
            code="plan_missing_evidence_tool",
            message="研究报告至少需要一次 rag_answer。",
            run_status="refused",
            steps=steps,
            created_at=created_at,
        )

    plan = ResearchPlan(
        plan_id=f"plan_{secrets.token_hex(6)}",
        objective=objective.strip(),
        steps=steps,
        status="accepted",
        created_at=created_at,
    )
    return PlanDecision(
        plan=plan,
        error=None,
        run_status="plan_validated",
        raw_output=raw,
    )
