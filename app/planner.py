"""Single-pass research planning with one deterministic repair attempt."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
import json
import secrets
from typing import Any

from openai import AsyncOpenAI

from app.config import Settings
from app.audit import record
from app.models import AgentError, ResearchPlan
from app.validator import PlanDecision, validate_plan


PlannerCompleter = Callable[[list[dict[str, str]]], Awaitable[str]]
REPAIRABLE_PLAN_ERRORS = frozenset(
    {
        "invalid_plan_json",
        "plan_schema_invalid",
        "plan_tool_not_allowed",
        "plan_arguments_invalid",
        "plan_too_many_steps",
        "plan_tool_limit_exceeded",
    }
)

TOOL_SCHEMAS = {
    "rag_search": {
        "query": "string, 1..1000",
        "top_k": "integer, 1..20, default 5",
    },
    "rag_answer": {
        "query": "string, 1..1000",
        "top_k": "integer, 1..20, default 5",
    },
    "calculator": {
        "operation": "points 百分点 | growth 相对增幅 | difference 同单位差",
        "base": {"step": "s1", "field": "number"},
        "current": {"step": "s2", "field": "number"},
    },
    "save_note": {
        "title": "string, 1..120",
        "source": {"step": "s3", "field": "calculation 或 citations"},
    },
}


class PlannerRequestError(RuntimeError):
    """The configured model could not produce a planner response."""


class ResearchPlanner:
    """Turn one research question into one validated, executable plan."""

    def __init__(
        self,
        settings: Settings,
        *,
        completer: PlannerCompleter | None = None,
        clock: Callable[[], datetime] | None = None,
        client: AsyncOpenAI | None = None,
    ) -> None:
        self.settings = settings
        self.completer = completer
        self.clock = clock or (lambda: datetime.now(UTC))
        self.client = client

    async def plan(
        self,
        question: str,
        *,
        max_steps: int | None = None,
    ) -> PlanDecision:
        cleaned_question = question.strip()
        if not cleaned_question:
            raise ValueError("question must not be empty")

        resolved_max_steps = self.settings.max_steps if max_steps is None else max_steps
        if not 1 <= resolved_max_steps <= 6:
            raise ValueError("max_steps must be between 1 and 6")

        messages = self._initial_messages(
            cleaned_question,
            max_steps=resolved_max_steps,
        )
        content = await self._complete(messages)
        decision = self._validate_content(
            content,
            max_steps=resolved_max_steps,
        )

        if decision.error is not None and decision.error.code in REPAIRABLE_PLAN_ERRORS:
            repair_messages = [
                *messages,
                {"role": "assistant", "content": content},
                {
                    "role": "user",
                    "content": (
                        "上一个计划未通过确定性校验。"
                        f"错误码：{decision.error.code}。"
                        f"错误信息：{decision.error.message}。"
                        "请仅返回修正后的 JSON object，不要解释，"
                        "不要 Markdown code fence。"
                    ),
                },
            ]
            repaired_content = await self._complete(repair_messages)
            decision = self._validate_content(
                repaired_content,
                max_steps=resolved_max_steps,
            )

        return decision

    def _validate_content(
        self,
        content: str,
        *,
        max_steps: int,
    ) -> PlanDecision:
        raw, error = _parse_plan_object(content)
        if error is not None:
            return PlanDecision(
                plan=_rejected_json_plan(
                    error=error,
                    created_at=self.clock(),
                ),
                error=_invalid_json_error(error),
                run_status="failed",
                raw_output=None,
            )

        return validate_plan(
            raw,
            max_steps=max_steps,
            now=self.clock(),
            allow_literals=False,
        )

    async def replan(self, question, *, prefix, context, max_steps):
        messages = self._initial_messages(question, max_steps=max_steps)
        messages.append(
            {
                "role": "user",
                "content": "REPLAN 只输出剩余步骤，不复用已用 ID。不得改变所问指标或实体，找不到时返回空步骤。"
                + json.dumps(context, ensure_ascii=False),
            }
        )
        raw, error = _parse_plan_object(await self._complete(messages))
        if error:
            raise PlannerRequestError(error)
        return validate_plan(
            raw,
            prefix=tuple(prefix),
            max_steps=max_steps,
            allow_literals=False,
            now=self.clock(),
        )

    async def _complete(self, messages: list[dict[str, str]]) -> str:
        if self.completer is not None:
            try:
                return await self.completer(messages)
            except PlannerRequestError:
                raise
            except Exception as exc:
                raise PlannerRequestError("planner completion failed") from exc

        if self.client is None:
            self.client = self._build_client()
        client = self.client
        try:
            response = await client.chat.completions.create(
                model=self.settings.model_name,
                messages=messages,
                temperature=self.settings.temperature,
                response_format={"type": "json_object"},
                timeout=self.settings.planner_timeout_seconds,
            )
        except Exception as exc:
            raise PlannerRequestError("planner completion failed") from exc

        record("planner", response)
        content = response.choices[0].message.content
        if not isinstance(content, str) or not content.strip():
            raise PlannerRequestError("planner returned empty content")
        return content

    def _build_client(self) -> AsyncOpenAI:
        if not self.settings.llm_api_key:
            raise PlannerRequestError("AGENT_LLM_API_KEY is not configured")
        return AsyncOpenAI(
            api_key=self.settings.llm_api_key,
            base_url=self.settings.llm_base_url,
            timeout=self.settings.planner_timeout_seconds,
            max_retries=0,
        )

    def _initial_messages(
        self,
        question: str,
        *,
        max_steps: int,
    ) -> list[dict[str, str]]:
        schemas = json.dumps(TOOL_SCHEMAS, ensure_ascii=False, indent=2)
        system = (
            "你是受控研究计划器。只输出一个 JSON object，"
            "不要输出解释或 Markdown。"
            f"计划最多 {max_steps} 步，至少包含一个 "
            "rag_answer。每一步只能选择下列固定工具。"
            "每步给唯一 step_id 如 s1，depends_on 是前序 ID 列表。比较时分别 rag_answer 查询基期和本期，"
            "再引用两个不同回答计算。禁止预填表达式和笔记正文。笔记引用 calculator 的 calculation 或 rag_answer 的 citations。"
            'rag_answer 的 query 可用前序检索引用 {"step":"s1","field":"query"}。'
            "只有用户要求保存时才 save_note。"
            "collection 由运行请求注入，计划中禁止出现。"
            "工具调用上限：rag_search<=3，rag_answer<=2，"
            "calculator<=2，save_note<=1。\n"
            "输出结构："
            '{"objective":"...","steps":['
            '{"step_id":"s1","purpose":"...","tool":"rag_answer",'
            '"arguments":{"query":"...","top_k":5}}]}\n'
            f"工具参数 schema：\n{schemas}"
        )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": question},
        ]


async def create_research_plan(
    question: str,
    *,
    settings: Settings,
    max_steps: int | None = None,
    completer: PlannerCompleter | None = None,
    clock: Callable[[], datetime] | None = None,
) -> PlanDecision:
    """Functional boundary used by the future orchestrator."""

    planner = ResearchPlanner(
        settings,
        completer=completer,
        clock=clock,
    )
    return await planner.plan(question, max_steps=max_steps)


def _parse_plan_object(content: str) -> tuple[dict[str, Any] | None, str | None]:
    try:
        parsed = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return None, "计划器没有返回合法 JSON。"
    if not isinstance(parsed, dict):
        return None, "计划器必须返回 JSON object。"
    return parsed, None


def _invalid_json_error(message: str) -> AgentError:
    return AgentError(
        code="invalid_plan_json",
        message=message,
        scope="plan",
        retryable=False,
    )


def _rejected_json_plan(*, error: str, created_at: datetime) -> ResearchPlan:
    return ResearchPlan(
        plan_id=f"plan_{secrets.token_hex(6)}",
        objective="未提供有效研究目标",
        steps=[],
        status="rejected",
        created_at=created_at,
        rejection_reason=f"invalid_plan_json: {error}",
    )
