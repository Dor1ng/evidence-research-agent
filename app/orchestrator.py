"""End-to-end orchestration for one Evidence Research Agent run."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import secrets

from collections import Counter
from app.audit import current, totals
from app.flow import resolve
from app.config import Settings
from app.executor import ToolExecutor
from app.models import (
    AgentError,
    AgentRunRequest,
    AgentRunResponse,
    AgentRunTrace,
    AgentStep,
    ResearchPlan,
    ResearchReport,
    RunStatus,
)
from app.planner import ResearchPlanner
from app.reporter import CitationConflict, ResearchReporter, extract_answer_citations
from app.storage import TraceStore, build_runtime_config
from app.validator import EVIDENCE_TOOLS, TOOL_LIMITS


class AgentOrchestrator:
    """Plan, execute, report, persist, and return one Agent v0 run."""

    def __init__(
        self,
        settings: Settings,
        *,
        planner: ResearchPlanner | None = None,
        reporter: ResearchReporter | None = None,
        trace_store: TraceStore | None = None,
        executor_factory: Callable[[str], ToolExecutor] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.settings = settings
        self.planner = planner or ResearchPlanner(settings)
        self.reporter = reporter or ResearchReporter(settings)
        self.trace_store = trace_store or TraceStore(settings.runtime_dir)
        self.executor_factory = executor_factory
        self.clock = clock or (lambda: datetime.now(UTC))

    async def run(
        self,
        request: AgentRunRequest,
        *,
        executor: ToolExecutor | None = None,
        run_id: str | None = None,
        on_event=None,
    ) -> AgentRunResponse:
        state = dict(
            decisions=[],
            tokens={"planner": [], "reporter": []},
            emit=on_event,
            prices=(
                self.settings.input_cost_per_million,
                self.settings.output_cost_per_million,
            ),
            costs={"planner": [], "reporter": []},
        )
        token = current.set(state)
        try:
            return await self._run(
                request, executor, run_id or f"run_{secrets.token_hex(6)}"
            )
        finally:
            current.reset(token)

    async def _run(self, request, executor, run_id):
        started_at = self.clock()
        budget = min(request.max_steps, self.settings.max_steps)

        try:
            plan_decision = await self.planner.plan(
                request.question,
                max_steps=budget,
            )
        except Exception as exc:
            error = AgentError(
                code="invalid_plan_json",
                message=f"计划器调用失败：{type(exc).__name__}。",
                scope="plan",
                retryable=False,
            )
            return self._finish(
                request=request,
                run_id=run_id,
                status="failed",
                started_at=started_at,
                plan=None,
                steps=[],
                report=None,
                errors=[error],
            )

        if plan_decision.plan.status == "rejected":
            _event("plan", plan=plan_decision.plan.model_dump(mode="json"))
            error = plan_decision.error or AgentError(
                code="plan_schema_invalid",
                message="计划校验失败。",
                scope="plan",
            )
            return self._finish(
                request=request,
                run_id=run_id,
                status=(
                    "refused" if plan_decision.run_status == "refused" else "failed"
                ),
                started_at=started_at,
                plan=plan_decision.plan,
                steps=[],
                report=None,
                errors=[error],
            )

        resolved_executor = executor
        if resolved_executor is None and self.executor_factory is not None:
            resolved_executor = self.executor_factory(request.collection)
        if resolved_executor is None:
            resolved_executor = ToolExecutor(
                self.settings,
                collection=request.collection,
            )
        steps: list[AgentStep] = []
        errors: list[AgentError] = []

        queue = list(plan_decision.plan.steps)
        spent = []
        replanned = False
        _event("plan", plan=plan_decision.plan.model_dump(mode="json"))
        while queue and len(spent) < budget:
            draft = queue.pop(0)
            reason = None
            try:
                arguments, sources = resolve(draft, steps)
                if draft.tool == "save_note":
                    if (
                        "source" in draft.arguments
                        and draft.arguments["source"]["field"] != "calculation"
                        and any(
                            s.tool == "calculator" for s in plan_decision.plan.steps
                        )
                    ):
                        raise ValueError("需先完成计算并引用计算结果")
                    if not extract_answer_citations(steps):
                        raise ValueError("没有有效引用，不保存笔记")
            except (KeyError, ValueError, TypeError) as exc:
                reason = str(exc)
                _event("blocked", step_id=draft.step_id, reason=reason)
            if reason is None:
                try:
                    step = await resolved_executor.execute(
                        step_index=len(steps) + 1,
                        purpose=draft.purpose,
                        tool=draft.tool,
                        arguments=arguments,
                    )
                except Exception as exc:
                    errors.append(
                        AgentError(
                            code="tool_execution_error",
                            scope="tool",
                            message=f"工具执行异常 {type(exc).__name__}",
                            tool=draft.tool,
                        )
                    )
                    break
                spent.append(draft)
                call = step.tool_call
                if (
                    "operands" in sources
                    and call.result
                    and call.result.outcome == "ok"
                ):
                    result = call.result.model_copy(
                        update={"data": {**call.result.data, "unit": sources["unit"]}}
                    )
                    call = call.model_copy(update={"result": result})
                step = step.model_copy(
                    update={
                        "step_id": draft.step_id,
                        "sources": sources,
                        "tool_call": call,
                    }
                )
                steps.append(step)
                _event("step", step=step.model_dump(mode="json"))
                if call.error:
                    errors.append(call.error)
                    if call.error.retryable:
                        reason = call.error.message
                    else:
                        break
                elif call.result and call.result.outcome == "insufficient_evidence":
                    reason = call.result.summary
                    if (
                        queue
                        and queue[0].tool == "rag_answer"
                        and not queue[0].depends_on
                    ):
                        continue
                else:
                    continue

            counts = Counter(s.tool for s in spent)
            remaining = budget - len(spent)
            if (
                not replanned
                and remaining
                and not counts["save_note"]
                and counts["rag_answer"] < TOOL_LIMITS["rag_answer"]
                and hasattr(self.planner, "replan")
            ):
                replanned = True
                context = dict(
                    missing=reason,
                    remaining=remaining,
                    tools={k: v - counts[k] for k, v in TOOL_LIMITS.items()},
                    completed=[
                        dict(
                            id=s.step_id,
                            tool=s.tool_call.tool,
                            status=s.status,
                            arguments=s.tool_call.argument_summary,
                            observation=s.observation,
                        )
                        for s in steps
                    ],
                    outstanding=[s.tool for s in [draft, *queue]],
                )
                _event("replan", **context)
                try:
                    decision = await self.planner.replan(
                        request.question,
                        prefix=spent,
                        context=context,
                        max_steps=budget,
                    )
                    if decision.plan.status == "accepted":
                        if any(
                            s.tool == "save_note" for s in decision.plan.steps
                        ) and not any(
                            s.tool == "save_note" for s in plan_decision.plan.steps
                        ):
                            raise ValueError("replan cannot introduce a write")
                        queue = list(decision.plan.steps)
                        _event(
                            "replacement", plan=decision.plan.model_dump(mode="json")
                        )
                        continue
                    reason = decision.plan.rejection_reason
                except Exception as exc:
                    reason = f"重规划失败 {type(exc).__name__}"
            _event("stop", reason=reason)
            errors.append(
                AgentError(
                    code="evidence_unavailable",
                    message=reason,
                    scope="tool",
                    tool=draft.tool,
                )
            )
            break

        try:
            report_decision = await self.reporter.report(
                run_id=run_id,
                question=request.question,
                steps=steps,
            )
        except Exception as exc:
            report_decision = None
            errors.append(
                AgentError(
                    code=(
                        "citation_conflict"
                        if isinstance(exc, CitationConflict)
                        else "report_generation_failed"
                    ),
                    message=(
                        "引用来源冲突"
                        if isinstance(exc, CitationConflict)
                        else f"Reporter 边界异常：{type(exc).__name__}。"
                    ),
                    scope="report",
                    retryable=False,
                )
            )

        report = report_decision.report if report_decision else None
        if report_decision and report_decision.error is not None:
            errors.append(report_decision.error)

        status = _resolve_run_status(
            steps=steps,
            report=report,
            report_used_fallback=(
                report_decision.used_fallback if report_decision is not None else False
            ),
        )
        required = Counter(
            s.tool for s in plan_decision.plan.steps if s.tool != "rag_search"
        )
        successful = Counter(
            s.tool_call.tool
            for s in steps
            if s.tool_call.result and s.tool_call.result.outcome == "ok"
        )
        if status == "completed" and (
            required - successful
            or any(
                e.code in ("evidence_unavailable", "tool_execution_error")
                for e in errors
            )
        ):
            status = "partial"
        if status == "partial" and report is not None:
            if report.status == "completed":
                report = report.model_copy(update={"status": "partial"})

        return self._finish(
            request=request,
            run_id=run_id,
            status=status,
            started_at=started_at,
            plan=plan_decision.plan,
            steps=steps,
            report=report,
            errors=errors,
        )

    def _finish(
        self,
        *,
        request: AgentRunRequest,
        run_id: str,
        status: RunStatus,
        started_at: datetime,
        plan: ResearchPlan | None,
        steps: list[AgentStep],
        report: ResearchReport | None,
        errors: list[AgentError],
    ) -> AgentRunResponse:
        completed_at = self.clock()
        if completed_at < started_at:
            completed_at = started_at
        duration_ms = (completed_at - started_at).total_seconds() * 1000

        audit = dict(
            decisions=current.get()["decisions"],
            **totals(steps),
            tools_succeeded=bool(steps) and all(s.status == "succeeded" for s in steps),
            task_completed=status == "completed",
        )
        trace = AgentRunTrace(
            **audit,
            run_id=run_id,
            request=request,
            runtime_config=build_runtime_config(
                self.settings,
                collection=request.collection,
            ),
            status=status,
            plan=plan,
            steps=steps,
            report=report,
            errors=errors,
            started_at=started_at,
            completed_at=completed_at,
        )
        self.trace_store.save(trace)

        return AgentRunResponse(
            **audit,
            run_id=run_id,
            status=status,
            question=request.question,
            collection=request.collection,
            plan=plan,
            steps=steps,
            report=report,
            errors=errors,
            started_at=started_at,
            completed_at=completed_at,
            duration_ms=duration_ms,
        )


def _event(kind, **payload):
    context = current.get()
    event = dict(seq=len(context["decisions"]) + 1, kind=kind, **payload)
    context["decisions"].append(event)
    if context["emit"]:
        context["emit"](event)


def _resolve_run_status(
    *,
    steps: list[AgentStep],
    report: ResearchReport | None,
    report_used_fallback: bool,
) -> RunStatus:
    if report is None:
        return "failed"

    evidence_steps = [step for step in steps if step.tool_call.tool in EVIDENCE_TOOLS]
    failed_evidence_steps = [
        step
        for step in evidence_steps
        if step.status != "succeeded"
        or (
            step.tool_call.result is not None
            and step.tool_call.result.outcome == "error"
        )
    ]

    if report.status == "refused":
        if evidence_steps and len(failed_evidence_steps) == len(evidence_steps):
            return "failed"
        return "refused"

    for index, step in enumerate(steps):
        if step.status == "succeeded":
            continue
        error = step.tool_call.error
        # Keep failed attempts in the trace. A later successful replacement
        # can satisfy the task even when not all tool calls succeeded.
        if (
            not error
            or not error.retryable
            or not any(
                later.tool_call.tool == step.tool_call.tool
                and later.status == "succeeded"
                and later.tool_call.result
                and later.tool_call.result.outcome == "ok"
                for later in steps[index + 1 :]
            )
        ):
            return "partial"
    if report_used_fallback or report.status == "partial":
        return "partial"
    return "completed"
