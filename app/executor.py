"""Ordered tool execution with auditable AgentStep records."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
import secrets
import time
from typing import Any

import httpx

from app.config import Settings
from app.models import (
    AgentError,
    AgentStep,
    ToolCall,
    ToolCallStatus,
    ToolName,
    ToolResult,
)
from app.tools.calculator import calculator
from app.tools.rag_answer import rag_answer
from app.tools.rag_search import rag_search
from app.tools.save_note import save_note


HTTP_TOOLS = frozenset({"rag_search", "rag_answer"})
MAX_HTTP_ATTEMPTS = 2


def _shorten(value: Any, limit: int = 80) -> str:
    text = " ".join(str(value).split())
    if len(text) <= limit:
        return text
    return f"{text[: limit - 3]}..."


def summarize_arguments(
    tool: ToolName,
    arguments: Mapping[str, Any],
) -> str:
    """Build a bounded summary without copying note content into logs."""

    if tool in {"rag_search", "rag_answer"}:
        return (
            f'query="{_shorten(arguments.get("query", ""))}"; '
            f'top_k={arguments.get("top_k", 5)}'
        )
    if tool == "calculator":
        return f'expression="{_shorten(arguments.get("expression", ""))}"'
    return (
        f'title="{_shorten(arguments.get("title", ""))}"; '
        f'content_chars={len(str(arguments.get("content", "")))}'
    )


def _status_from_result(result: ToolResult) -> ToolCallStatus:
    if result.outcome != "error":
        return "succeeded"

    error_data = result.data.get("error")
    code = error_data.get("code") if isinstance(error_data, dict) else None
    if code == "tool_timeout":
        return "timed_out"
    if code == "tool_rejected":
        return "rejected"
    return "failed"


def _error_from_result(tool: ToolName, result: ToolResult) -> AgentError:
    error_data = result.data.get("error")
    if not isinstance(error_data, dict):
        error_data = {}

    details = error_data.get("details")
    return AgentError(
        code=str(error_data.get("code", "tool_execution_error")),
        message=str(error_data.get("message", result.summary)),
        scope="tool",
        tool=tool,
        retryable=bool(error_data.get("retryable", False)),
        details=details if isinstance(details, dict) else {},
    )


def _should_retry(result: ToolResult) -> bool:
    if result.outcome != "error":
        return False
    error_data = result.data.get("error")
    return bool(
        isinstance(error_data, dict) and error_data.get("retryable")
    )


class ToolExecutor:
    """Execute one validated tool call and return its auditable step."""

    def __init__(
        self,
        settings: Settings,
        *,
        collection: str = "default",
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], datetime] | None = None,
        timer: Callable[[], float] | None = None,
    ) -> None:
        self.settings = settings
        self.collection = collection
        self.client = client
        self.clock = clock or (lambda: datetime.now(UTC))
        self.timer = timer or time.perf_counter

    async def execute(
        self,
        *,
        step_index: int,
        purpose: str,
        tool: ToolName,
        arguments: Mapping[str, Any],
    ) -> AgentStep:
        # Each adapter validates resolved arguments and returns a rejected
        # ToolResult for malformed standalone calls.
        argument_dict = dict(arguments)
        call_id = f"call_{secrets.token_hex(6)}"
        started_at = self.clock()
        started_perf = self.timer()
        max_attempts = MAX_HTTP_ATTEMPTS if tool in HTTP_TOOLS else 1
        attempts_used = 0

        try:
            result: ToolResult | None = None
            for attempt in range(1, max_attempts + 1):
                attempts_used = attempt
                result = await self._dispatch(tool, argument_dict)
                if not _should_retry(result) or attempt == max_attempts:
                    break
        except Exception as exc:
            result = ToolResult(
                outcome="error",
                summary="工具执行异常。",
                data={
                    "error": {
                        "code": "tool_execution_error",
                        "message": "工具执行异常。",
                        "retryable": False,
                        "details": {"exception_type": type(exc).__name__},
                    }
                },
            )
        if result is None:
            result = ToolResult(
                outcome="error",
                summary="工具没有返回结果。",
                data={
                    "error": {
                        "code": "tool_execution_error",
                        "message": "工具没有返回结果。",
                        "retryable": False,
                        "details": {},
                    }
                },
            )

        completed_at = self.clock()
        latency_ms = max(0.0, (self.timer() - started_perf) * 1000)
        status = _status_from_result(result)
        error = (
            _error_from_result(tool, result)
            if status in {"failed", "timed_out", "rejected"}
            else None
        )
        tool_call = ToolCall(
            call_id=call_id,
            tool=tool,
            arguments=argument_dict,
            argument_summary=summarize_arguments(tool, argument_dict),
            status=status,
            attempt=max(attempts_used, 1),
            started_at=started_at,
            completed_at=completed_at,
            latency_ms=latency_ms,
            result=result,
            error=error,
        )
        return AgentStep(
            step_index=step_index,
            purpose=purpose,
            status=status,
            tool_call=tool_call,
            observation=result.summary,
        )

    async def _dispatch(
        self,
        tool: ToolName,
        arguments: dict[str, Any],
    ) -> ToolResult:
        if tool == "rag_search":
            return await rag_search(
                arguments,
                collection=self.collection,
                base_url=self.settings.evidence_base_url,
                client=self.client,
            )
        if tool == "rag_answer":
            return await rag_answer(
                arguments,
                collection=self.collection,
                base_url=self.settings.evidence_base_url,
                client=self.client,
            )
        if tool == "calculator":
            return calculator(arguments)
        if tool == "save_note":
            return save_note(
                arguments,
                notes_dir=self.settings.notes_dir,
            )
        raise ValueError(f"unsupported tool: {tool}")
