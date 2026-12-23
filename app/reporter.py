"""Evidence-bound research report generation with a deterministic fallback."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
import json
import secrets
import re
from typing import Any

from openai import AsyncOpenAI
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config import Settings
from app.audit import record
from app.models import (
    AgentError,
    AgentStep,
    EvidenceCitation,
    ReportFinding,
    ResearchReport,
)


ReporterCompleter = Callable[[list[dict[str, str]]], Awaitable[str]]


class _DraftFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str = Field(min_length=1, max_length=2000)
    citation_ids: list[str] = Field(min_length=1)


class _DraftReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    summary: str = Field(min_length=1)
    findings: list[_DraftFinding] = Field(min_length=1, max_length=10)


class CitationConflict(ValueError):
    """One trace-local citation key must describe exactly one source."""


class ReporterGenerationError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ReportDecision:
    """A validated report and whether deterministic fallback was used."""

    def __init__(
        self,
        *,
        report: ResearchReport,
        error: AgentError | None,
        used_fallback: bool,
    ) -> None:
        self.report = report
        self.error = error
        self.used_fallback = used_fallback


def extract_answer_citations(steps: list[AgentStep]) -> list[EvidenceCitation]:
    """Mirror only citations returned by successful rag_answer calls."""

    citations: list[EvidenceCitation] = []
    seen: dict[tuple[str, str], EvidenceCitation] = {}

    for step in steps:
        tool_call = step.tool_call
        if (
            step.status != "succeeded"
            or tool_call.tool != "rag_answer"
            or tool_call.result is None
        ):
            continue

        result = tool_call.result
        raw_citations = result.data.get("citations")
        trace_id = result.data.get("trace_id")
        if (
            result.outcome != "ok"
            or not trace_id
            or not isinstance(raw_citations, list)
        ):
            continue

        for raw in raw_citations:
            if not isinstance(raw, dict):
                continue
            payload = dict(raw)
            if not payload.get("evidence_trace_id"):
                payload["evidence_trace_id"] = trace_id
            try:
                citation = EvidenceCitation.model_validate(payload)
            except ValidationError:
                continue
            if citation.evidence_trace_id != trace_id:
                raise CitationConflict("citation trace conflict")
            original = citation.citation_id
            if not all(
                x.strip()
                for x in (original, citation.chunk_id, citation.quote, citation.source)
            ):
                continue
            key = (trace_id, original)
            if key in seen:
                if seen[key] != citation:
                    raise CitationConflict(f"conflicting evidence for {key}")
                continue
            seen[key] = citation
            citations.append(
                citation.model_copy(
                    update={
                        "original_citation_id": original,
                        "citation_id": f"C{len(citations) + 1}",
                    }
                )
            )

    return citations


def extract_saved_note_ids(steps: list[AgentStep]) -> list[str]:
    note_ids: list[str] = []
    for step in steps:
        tool_call = step.tool_call
        if (
            step.status == "succeeded"
            and tool_call.tool == "save_note"
            and tool_call.result is not None
        ):
            note_id = tool_call.result.data.get("note_id")
            if isinstance(note_id, str) and note_id:
                note_ids.append(note_id)
    return note_ids


class ResearchReporter:
    """Generate a report from citations, falling back to evidence quotes."""

    def __init__(
        self,
        settings: Settings,
        *,
        completer: ReporterCompleter | None = None,
        clock: Callable[[], datetime] | None = None,
        client: AsyncOpenAI | None = None,
    ) -> None:
        self.settings = settings
        self.completer = completer
        self.clock = clock or (lambda: datetime.now(UTC))
        self.client = client

    async def report(self, *, run_id, question, steps) -> ReportDecision:
        decision = await self._generate(run_id=run_id, question=question, steps=steps)
        report = decision.report
        by_key = {
            (c.evidence_trace_id, c.original_citation_id): c.citation_id
            for c in report.citations
        }
        derived = []
        for step in steps:
            call = step.tool_call
            if (
                not step.sources.get("operands")
                or not call.result
                or call.result.outcome != "ok"
            ):
                continue
            ids = []
            for value in step.sources["operands"]:
                c = value["citation"]
                ids.append(by_key[c["evidence_trace_id"], c["original_citation_id"]])
            data = call.result.data
            text = f"{data['expression']} = {data['value']}{data['unit']}"
            derived.append(
                ReportFinding(
                    finding_id=f"calc_{step.step_index}", text=text, citation_ids=ids
                )
            )
        if derived:
            report = report.model_copy(
                update={
                    "findings": report.findings + derived,
                    "summary": report.summary
                    + "\n"
                    + "\n".join(d.text for d in derived),
                }
            )
            return ReportDecision(
                report=report,
                error=decision.error,
                used_fallback=decision.used_fallback,
            )
        return decision

    async def _generate(
        self,
        *,
        run_id: str,
        question: str,
        steps: list[AgentStep],
    ) -> ReportDecision:
        citations = extract_answer_citations(steps)
        saved_note_ids = extract_saved_note_ids(steps)
        limitations = _step_limitations(steps)
        generated_at = self.clock()

        if not citations:
            return ReportDecision(
                report=ResearchReport(
                    report_id=f"report_{secrets.token_hex(6)}",
                    run_id=run_id,
                    question=question,
                    status="refused",
                    summary="现有工具结果中没有足够的可引用证据。",
                    limitations=limitations,
                    generated_at=generated_at,
                ),
                error=None,
                used_fallback=False,
            )

        try:
            content = await self._complete(self._messages(question, citations))
            draft = _parse_draft(content, citations)
        except ReporterGenerationError as exc:
            return self._fallback(
                exc=exc,
                run_id=run_id,
                question=question,
                citations=citations,
                saved_note_ids=saved_note_ids,
                limitations=limitations,
                generated_at=generated_at,
            )
        except Exception as exc:
            return self._fallback(
                exc=ReporterGenerationError(
                    "report_generation_failed",
                    f"Reporter 调用失败：{type(exc).__name__}。",
                ),
                run_id=run_id,
                question=question,
                citations=citations,
                saved_note_ids=saved_note_ids,
                limitations=limitations,
                generated_at=generated_at,
            )

        findings = [
            ReportFinding(
                finding_id=f"finding_{secrets.token_hex(6)}",
                text=finding.text,
                citation_ids=finding.citation_ids,
            )
            for finding in draft.findings
        ]
        return ReportDecision(
            report=ResearchReport(
                report_id=f"report_{secrets.token_hex(6)}",
                run_id=run_id,
                question=question,
                status="completed",
                summary=draft.summary,
                findings=findings,
                citations=citations,
                limitations=limitations,
                saved_note_ids=saved_note_ids,
                generated_at=generated_at,
                model=self.settings.model_name,
            ),
            error=None,
            used_fallback=False,
        )

    def _fallback(
        self,
        *,
        exc: ReporterGenerationError,
        run_id: str,
        question: str,
        citations: list[EvidenceCitation],
        saved_note_ids: list[str],
        limitations: list[str],
        generated_at: datetime,
    ) -> ReportDecision:
        findings = [
            ReportFinding(
                finding_id=f"finding_{secrets.token_hex(6)}",
                text=citation.quote[:2000],
                citation_ids=[citation.citation_id],
            )
            for citation in citations
        ]
        report = ResearchReport(
            report_id=f"report_{secrets.token_hex(6)}",
            run_id=run_id,
            question=question,
            status="partial",
            summary=(
                f"基于 {len(citations)} 条可验证引用生成确定性摘要；"
                "模型报告生成失败。"
            ),
            findings=findings,
            citations=citations,
            limitations=[
                *limitations,
                "Reporter LLM 不可用，已使用确定性证据摘要。",
            ],
            saved_note_ids=saved_note_ids,
            generated_at=generated_at,
        )
        return ReportDecision(
            report=report,
            error=AgentError(
                code=exc.code,
                message=exc.message,
                scope="report",
                retryable=False,
            ),
            used_fallback=True,
        )

    async def _complete(self, messages: list[dict[str, str]]) -> str:
        if self.completer is not None:
            return await self.completer(messages)

        if self.client is None:
            if not self.settings.llm_api_key:
                raise ReporterGenerationError(
                    "report_generation_failed",
                    "AGENT_LLM_API_KEY is not configured.",
                )
            self.client = AsyncOpenAI(
                api_key=self.settings.llm_api_key,
                base_url=self.settings.llm_base_url,
                timeout=self.settings.reporter_timeout_seconds,
                max_retries=0,
            )

        try:
            response = await self.client.chat.completions.create(
                model=self.settings.model_name,
                messages=messages,
                temperature=self.settings.temperature,
                response_format={"type": "json_object"},
                timeout=self.settings.reporter_timeout_seconds,
            )
        except Exception as exc:
            raise ReporterGenerationError(
                "report_generation_failed",
                "Reporter 模型调用失败。",
            ) from exc

        record("reporter", response)
        content = response.choices[0].message.content
        if not isinstance(content, str) or not content.strip():
            raise ReporterGenerationError(
                "report_generation_failed",
                "Reporter 返回了空内容。",
            )
        return content

    def _messages(
        self,
        question: str,
        citations: list[EvidenceCitation],
    ) -> list[dict[str, str]]:
        evidence = [
            {
                "citation_id": citation.citation_id,
                "original_citation_id": citation.original_citation_id,
                "trace_id": citation.evidence_trace_id,
                "chunk_id": citation.chunk_id,
                "quote": citation.quote,
                "source": citation.source,
                "heading_path": citation.heading_path,
            }
            for citation in citations
        ]
        system = (
            "你是证据约束的研究报告生成器。只输出一个 JSON object，"
            "不要输出 Markdown 或解释。"
            "只能使用给定 citations 中的事实，不得补充外部知识。"
            "输出结构："
            '{"summary":"...","findings":['
            '{"text":"...","citation_ids":["C1"]}]}。'
            "每条 finding 必须引用至少一个报告内 citation_id，禁止使用原始局部编号。"
        )
        user = (
            f"研究问题：{question}\n"
            f"可用证据：{json.dumps(evidence, ensure_ascii=False)}"
        )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]


def _parse_draft(
    content: str,
    citations: list[EvidenceCitation],
) -> _DraftReport:
    try:
        payload: Any = json.loads(content)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ReporterGenerationError(
            "report_generation_failed",
            "Reporter 没有返回合法 JSON。",
        ) from exc

    try:
        draft = _DraftReport.model_validate(payload)
    except ValidationError as exc:
        raise ReporterGenerationError(
            "report_without_supported_finding",
            "Reporter 输出不包含合法 finding。",
        ) from exc

    available_ids = {citation.citation_id for citation in citations}
    if not set(re.findall(r"\[(C[0-9]+)\]", draft.summary)) <= available_ids:
        raise ReporterGenerationError("report_invalid_citation", "摘要引用不存在。")
    for finding in draft.findings:
        if not set(re.findall(r"\[(C[0-9]+)\]", finding.text)) <= set(
            finding.citation_ids
        ):
            raise ReporterGenerationError(
                "report_invalid_citation", "正文与引用不一致。"
            )
        if not set(finding.citation_ids).issubset(available_ids):
            raise ReporterGenerationError(
                "report_citation_invalid",
                "Reporter 引用了不存在的 citation_id。",
            )
    return draft


def _step_limitations(steps: list[AgentStep]) -> list[str]:
    limitations: list[str] = []
    for step in steps:
        if step.status != "succeeded":
            limitations.append(
                f"步骤 {step.step_index}（{step.tool_call.tool}）"
                f"状态为 {step.status}。"
            )
        elif (
            step.tool_call.result is not None
            and step.tool_call.result.outcome == "insufficient_evidence"
        ):
            limitations.append(
                f"步骤 {step.step_index}（{step.tool_call.tool}）" "未返回可用证据。"
            )
    return limitations
