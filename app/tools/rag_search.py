"""EvidenceLab retrieval adapter."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx
from pydantic import ValidationError

from app.models import (
    EvidenceRetrieveResponse,
    RagSearchArguments,
    ToolResult,
)
from app.tools.evidence import EvidenceLabToolError, post_evidence_json


RAG_SEARCH_TIMEOUT_SECONDS = 20.0


async def rag_search(
    arguments: RagSearchArguments | Mapping[str, Any],
    *,
    collection: str,
    base_url: str,
    client: httpx.AsyncClient | None = None,
    timeout_seconds: float = RAG_SEARCH_TIMEOUT_SECONDS,
) -> ToolResult:
    """Retrieve ranked EvidenceLab hits for one query."""

    try:
        request = RagSearchArguments.model_validate(arguments)
    except ValidationError:
        return ToolResult(
            outcome="error",
            summary="rag_search 参数不合法。",
            data={
                "error": {
                    "code": "tool_rejected",
                    "message": "rag_search 参数不合法。",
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
            "/api/v1/retrieve",
            {
                "query": request.query,
                "collection": collection,
                "top_k": request.top_k,
            },
            EvidenceRetrieveResponse,
            base_url=base_url,
            timeout_seconds=timeout_seconds,
            client=client,
        )
    except EvidenceLabToolError as exc:
        return exc.to_tool_result()

    data = response.model_dump(mode="json")
    if not response.hits:
        return ToolResult(
            outcome="insufficient_evidence",
            summary="检索未找到可用证据。",
            data=data,
        )

    return ToolResult(
        outcome="ok",
        summary=f"检索到 {len(response.hits)} 条候选证据。",
        data=data,
        evidence_trace_ids=[response.trace_id],
    )
