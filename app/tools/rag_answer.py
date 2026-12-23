"""EvidenceLab answer adapter."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx
from pydantic import ValidationError

from app.models import (
    EvidenceAnswerResponse,
    RagAnswerArguments,
    ToolResult,
)
from app.tools.evidence import EvidenceLabToolError, post_evidence_json


RAG_ANSWER_TIMEOUT_SECONDS = 90.0
INSUFFICIENT_EVIDENCE_ANSWER = "现有资料不足以回答该问题。"


async def rag_answer(
    arguments: RagAnswerArguments | Mapping[str, Any],
    *,
    collection: str,
    base_url: str,
    client: httpx.AsyncClient | None = None,
    timeout_seconds: float = RAG_ANSWER_TIMEOUT_SECONDS,
) -> ToolResult:
    """Request a cited EvidenceLab answer for one query."""

    try:
        request = RagAnswerArguments.model_validate(arguments)
    except ValidationError:
        return ToolResult(
            outcome="error",
            summary="rag_answer 参数不合法。",
            data={
                "error": {
                    "code": "tool_rejected",
                    "message": "rag_answer 参数不合法。",
                    "retryable": False,
                    "details": {},
                }
            },
        )

    if not collection.strip():
        return ToolResult(
            outcome="error",
            summary="collection 不能为空。",
            data={
                "error": {
                    "code": "tool_rejected",
                    "message": "collection 不能为空。",
                    "retryable": False,
                    "details": {},
                }
            },
        )

    try:
        response = await post_evidence_json(
            "/api/v1/answer",
            {
                "query": request.query,
                "collection": collection,
                "top_k": request.top_k,
            },
            EvidenceAnswerResponse,
            base_url=base_url,
            timeout_seconds=timeout_seconds,
            client=client,
        )
    except EvidenceLabToolError as exc:
        return exc.to_tool_result()

    data = response.model_dump(mode="json", exclude_unset=True)
    if (
        response.answer == INSUFFICIENT_EVIDENCE_ANSWER
        or not response.citations
    ):
        return ToolResult(
            outcome="insufficient_evidence",
            summary="EvidenceLab 没有返回可引用的证据。",
            data=data,
        )

    return ToolResult(
        outcome="ok",
        summary=f"EvidenceLab 返回回答和 {len(response.citations)} 条引用。",
        data=data,
        evidence_trace_ids=[response.trace_id],
    )
