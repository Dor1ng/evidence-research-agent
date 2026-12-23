import asyncio
import json
from typing import Any

import httpx

from app.tools.rag_answer import rag_answer
from app.tools.rag_search import rag_search


BASE_URL = "http://evidence.test"


def _search_response() -> dict[str, Any]:
    text = "context_k=5"
    return {
        "query": "默认策略",
        "trace_id": "trace_search",
        "hits": [
            {
                "chunk": {
                    "chunk_id": "chunk_1",
                    "document_id": "doc_1",
                    "ordinal": 0,
                    "text": text,
                    "heading_path": ["评测"],
                    "start_char": 0,
                    "end_char": len(text),
                    "sha256": "a" * 64,
                    "character_count": len(text),
                },
                "score": 0.9,
                "rank": 1,
                "retriever": "vector",
                "metadata": {},
            }
        ],
    }


def _answer_response() -> dict[str, Any]:
    quote = "context_k=5"
    return {
        "answer_id": "answer_1",
        "query": "默认策略",
        "answer": "默认上下文数量是 5。[C1]",
        "citations": [
            {
                "citation_id": "C1",
                "chunk_id": "chunk_1",
                "source": "evals.md",
                "heading_path": ["评测"],
                "quote": quote,
                "start_char": 0,
                "end_char": len(quote),
            }
        ],
        "claims": [
            {
                "claim_id": "claim_1",
                "text": "默认上下文数量是 5。",
                "support_status": "supported",
                "evidence": [
                    {
                        "citation_id": "C1",
                        "chunk_id": "chunk_1",
                        "quote": quote,
                        "start_char": 0,
                        "end_char": len(quote),
                        "support_type": "direct",
                    }
                ],
            }
        ],
        "trace_id": "trace_answer",
        "model": "deepseek-chat",
        "latency_ms": 120.0,
        "token_usage": {
            "prompt_tokens": 20,
            "completion_tokens": 10,
            "total_tokens": 30,
            "estimated_cost": 0.0,
        },
    }


async def _run_search(handler: httpx.MockTransport) -> Any:
    async with httpx.AsyncClient(transport=handler) as client:
        return await rag_search(
            {"query": "默认策略", "top_k": 5},
            collection="default",
            base_url=BASE_URL,
            client=client,
        )


async def _run_answer(handler: httpx.MockTransport) -> Any:
    async with httpx.AsyncClient(transport=handler) as client:
        return await rag_answer(
            {"query": "默认策略", "top_k": 5},
            collection="default",
            base_url=BASE_URL,
            client=client,
        )


def test_rag_tools_accept_valid_responses() -> None:
    requests: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requests.append((request.url.path, payload))
        if request.url.path == "/api/v1/retrieve":
            return httpx.Response(200, json=_search_response())
        return httpx.Response(200, json=_answer_response())

    transport = httpx.MockTransport(handler)
    search_result = asyncio.run(_run_search(transport))
    answer_result = asyncio.run(_run_answer(transport))

    assert search_result.outcome == "ok"
    assert search_result.data["hits"][0]["chunk"]["chunk_id"] == "chunk_1"
    assert search_result.evidence_trace_ids == ["trace_search"]
    assert answer_result.outcome == "ok"
    assert answer_result.data["citations"][0]["citation_id"] == "C1"
    assert answer_result.evidence_trace_ids == ["trace_answer"]
    assert requests == [
        (
            "/api/v1/retrieve",
            {"query": "默认策略", "collection": "default", "top_k": 5},
        ),
        (
            "/api/v1/answer",
            {"query": "默认策略", "collection": "default", "top_k": 5},
        ),
    ]


def test_rag_tools_return_structured_timeout_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    transport = httpx.MockTransport(handler)
    search_result = asyncio.run(_run_search(transport))
    answer_result = asyncio.run(_run_answer(transport))

    for result in (search_result, answer_result):
        assert result.outcome == "error"
        assert result.data["error"]["code"] == "tool_timeout"
        assert result.data["error"]["retryable"] is True
        assert result.evidence_trace_ids == []


def test_rag_tools_reject_invalid_responses() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/retrieve":
            return httpx.Response(
                200,
                json={"query": "默认策略", "hits": "not-a-list", "trace_id": "x"},
            )
        return httpx.Response(200, json={"answer_id": "incomplete"})

    transport = httpx.MockTransport(handler)
    search_result = asyncio.run(_run_search(transport))
    answer_result = asyncio.run(_run_answer(transport))

    for result in (search_result, answer_result):
        assert result.outcome == "error"
        assert result.data["error"]["code"] == "tool_invalid_response"
        assert result.data["error"]["retryable"] is False
        assert result.data["error"]["details"]["endpoint"] in {
            "/api/v1/retrieve",
            "/api/v1/answer",
        }
