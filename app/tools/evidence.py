"""Shared HTTP boundary for EvidenceLab-backed tools."""

from __future__ import annotations

from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.models import ToolResult


ResponseModel = TypeVar("ResponseModel", bound=BaseModel)


class EvidenceLabToolError(Exception):
    """A validated failure that can be returned without crashing a run."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details or {}

    def to_tool_result(self) -> ToolResult:
        return ToolResult(
            outcome="error",
            summary=self.message,
            data={
                "error": {
                    "code": self.code,
                    "message": self.message,
                    "retryable": self.retryable,
                    "details": self.details,
                }
            },
        )


async def post_evidence_json(
    endpoint: str,
    payload: dict[str, Any],
    response_model: type[ResponseModel],
    *,
    base_url: str,
    timeout_seconds: float,
    client: httpx.AsyncClient | None = None,
) -> ResponseModel:
    """POST JSON, validate the response, and normalize transport failures."""

    owns_client = client is None
    resolved_client = client or httpx.AsyncClient()
    url = f"{base_url.rstrip('/')}/{endpoint.lstrip('/')}"

    try:
        try:
            response = await resolved_client.post(
                url,
                json=payload,
                timeout=timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise EvidenceLabToolError(
                "tool_timeout",
                "EvidenceLab 请求超时。",
                retryable=True,
                details={
                    "endpoint": endpoint,
                    "timeout_seconds": timeout_seconds,
                },
            ) from exc
        except httpx.RequestError as exc:
            raise EvidenceLabToolError(
                "tool_http_error",
                "无法连接 EvidenceLab。",
                retryable=True,
                details={"endpoint": endpoint, "error_type": type(exc).__name__},
            ) from exc

        if response.is_error:
            raise EvidenceLabToolError(
                "tool_http_error",
                f"EvidenceLab 返回 HTTP {response.status_code}。",
                retryable=response.status_code >= 500,
                details={"endpoint": endpoint, "status_code": response.status_code},
            )

        try:
            payload_data = response.json()
        except ValueError as exc:
            raise EvidenceLabToolError(
                "tool_invalid_response",
                "EvidenceLab 返回了非法 JSON。",
                retryable=False,
                details={"endpoint": endpoint},
            ) from exc

        try:
            return response_model.model_validate(payload_data)
        except ValidationError as exc:
            raise EvidenceLabToolError(
                "tool_invalid_response",
                "EvidenceLab 响应结构不符合约定。",
                retryable=False,
                details={
                    "endpoint": endpoint,
                    "validation_errors": exc.errors(
                        include_url=False,
                        include_context=False,
                    ),
                },
            ) from exc
    finally:
        if owns_client:
            await resolved_client.aclose()
