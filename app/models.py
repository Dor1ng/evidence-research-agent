"""API and domain models for the Agent service."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class AgentModel(BaseModel):
    """Base model for future Agent domain types."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class HealthResponse(AgentModel):
    status: Literal["ok"]
    app: str
    version: str
    evidence_base_url: str


class AgentRunRequest(AgentModel):
    question: str = Field(min_length=1, max_length=4000)
    collection: str = Field(default="default", min_length=1, max_length=100)
    max_steps: int = Field(default=6, ge=1, le=6)


class ToolResult(AgentModel):
    """Stable result returned by every Agent tool adapter."""

    outcome: Literal["ok", "insufficient_evidence", "error"]
    summary: str = Field(min_length=1)
    data: dict[str, Any] = Field(default_factory=dict)
    evidence_trace_ids: list[str] = Field(default_factory=list)


ToolName = Literal["rag_search", "rag_answer", "calculator", "save_note"]
ToolCallStatus = Literal[
    "pending",
    "running",
    "succeeded",
    "failed",
    "timed_out",
    "rejected",
]
RunStatus = Literal["completed", "partial", "refused", "failed"]
PlanStatus = Literal["accepted", "rejected"]


class AgentError(AgentModel):
    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    scope: Literal["request", "plan", "tool", "report", "persistence"]
    tool: ToolName | None = None
    retryable: bool = False
    details: dict[str, Any] = Field(default_factory=dict)


class ToolCall(AgentModel):
    call_id: str
    tool: ToolName
    arguments: dict[str, Any]
    argument_summary: str = Field(min_length=1)
    status: ToolCallStatus
    attempt: int = Field(default=1, ge=1, le=2)
    started_at: datetime | None = None
    completed_at: datetime | None = None
    latency_ms: float = Field(default=0, ge=0)
    result: ToolResult | None = None
    error: AgentError | None = None

    @model_validator(mode="after")
    def validate_terminal_state(self) -> ToolCall:
        terminal = {"succeeded", "failed", "timed_out", "rejected"}
        if self.status in terminal and self.completed_at is None:
            raise ValueError("terminal tool calls require completed_at")
        if self.status == "succeeded" and self.error is not None:
            raise ValueError("succeeded tool calls must not include an error")
        if self.status in {"failed", "timed_out", "rejected"}:
            if self.error is None:
                raise ValueError("failed tool calls require an error")
        if (
            self.started_at is not None
            and self.completed_at is not None
            and self.completed_at < self.started_at
        ):
            raise ValueError("completed_at must not precede started_at")
        return self


class AgentStep(AgentModel):
    step_id: str | None = None
    sources: dict[str, Any] = Field(default_factory=dict)
    step_index: int = Field(ge=1, le=6)
    purpose: str = Field(min_length=1, max_length=300)
    status: ToolCallStatus
    tool_call: ToolCall
    observation: str | None = None

    @model_validator(mode="after")
    def validate_status_consistency(self) -> AgentStep:
        if self.status != self.tool_call.status:
            raise ValueError("step status must match tool call status")
        return self


class Reference(AgentModel):
    step: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,31}$")
    field: Literal["number", "citations", "calculation", "query"]


class Comparison(AgentModel):
    operation: Literal["points", "growth", "difference"]
    base: Reference
    current: Reference


class NoteFrom(AgentModel):
    title: str = Field(min_length=1, max_length=120)
    source: Reference


class AnswerFrom(AgentModel):
    query: Reference
    top_k: int = Field(default=5, ge=1, le=20)


class PlanStepDraft(AgentModel):
    step_id: str | None = Field(default=None, pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,31}$")
    depends_on: list[str] = Field(default_factory=list, max_length=5)
    purpose: str = Field(min_length=1, max_length=300)
    tool: ToolName
    arguments: dict[str, Any] = Field(min_length=1)


class ResearchPlan(AgentModel):
    plan_id: str = Field(pattern=r"^plan_[0-9a-f]{12}$")
    objective: str = Field(min_length=1, max_length=1000)
    steps: list[PlanStepDraft] = Field(default_factory=list, max_length=6)
    status: PlanStatus
    created_at: datetime
    rejection_reason: str | None = None

    @model_validator(mode="after")
    def validate_decision(self) -> ResearchPlan:
        if self.status == "accepted" and not self.steps:
            raise ValueError("accepted plans require at least one step")
        if self.status == "accepted" and self.rejection_reason is not None:
            raise ValueError("accepted plans must not include a rejection reason")
        if self.status == "rejected" and not self.rejection_reason:
            raise ValueError("rejected plans require a rejection reason")
        return self


class RagSearchArguments(AgentModel):
    query: str = Field(min_length=1, max_length=1000)
    top_k: int = Field(default=5, ge=1, le=20)


class RagAnswerArguments(AgentModel):
    query: str = Field(min_length=1, max_length=1000)
    top_k: int = Field(default=5, ge=1, le=20)


class CalculatorArguments(AgentModel):
    expression: str = Field(min_length=1, max_length=200)


class SaveNoteArguments(AgentModel):
    title: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=10000)


class EvidenceRetrievalChunk(AgentModel):
    """EvidenceLab chunk fields required to validate retrieval responses."""

    chunk_id: str
    document_id: str
    ordinal: int = Field(ge=0)
    text: str
    heading_path: list[str] = Field(default_factory=list)
    start_char: int = Field(ge=0)
    end_char: int = Field(gt=0)
    sha256: str
    character_count: int = Field(ge=1)
    provenance: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_offsets(self) -> EvidenceRetrievalChunk:
        if self.end_char <= self.start_char:
            raise ValueError("end_char must be greater than start_char")
        if self.character_count != self.end_char - self.start_char:
            raise ValueError("character_count must equal end_char - start_char")
        return self


class EvidenceRetrievalHit(AgentModel):
    chunk: EvidenceRetrievalChunk
    score: float
    rank: int = Field(ge=1)
    retriever: str = "vector"
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvidenceRetrieveResponse(AgentModel):
    query: str
    hits: list[EvidenceRetrievalHit]
    trace_id: str


class EvidenceCitation(AgentModel):
    citation_id: str
    chunk_id: str
    source: str
    heading_path: list[str] = Field(default_factory=list)
    quote: str
    start_char: int = Field(ge=0)
    end_char: int = Field(gt=0)
    evidence_trace_id: str | None = None
    original_citation_id: str | None = None
    provenance: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_offsets(self) -> EvidenceCitation:
        if self.end_char <= self.start_char:
            raise ValueError("end_char must be greater than start_char")
        return self


class EvidenceLink(AgentModel):
    citation_id: str = Field(min_length=1)
    chunk_id: str = Field(min_length=1)
    quote: str = Field(min_length=1)
    start_char: int = Field(ge=0)
    end_char: int = Field(gt=0)
    support_type: Literal["direct"] = "direct"

    @model_validator(mode="after")
    def validate_offsets(self) -> EvidenceLink:
        if self.end_char <= self.start_char:
            raise ValueError("end_char must be greater than start_char")
        return self


class EvidenceClaim(AgentModel):
    claim_id: str = Field(min_length=1)
    text: str = Field(min_length=1)
    support_status: Literal["supported", "unsupported"]
    evidence: list[EvidenceLink] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_support_consistency(self) -> EvidenceClaim:
        if self.support_status == "supported" and not self.evidence:
            raise ValueError("supported claims must include evidence")
        if self.support_status == "unsupported" and self.evidence:
            raise ValueError("unsupported claims must not include evidence")
        return self


class EvidenceTokenUsage(AgentModel):
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    estimated_cost: float = Field(default=0, ge=0)


class EvidenceAnswerResponse(AgentModel):
    evidence_gate: dict[str, Any] | None = None
    timings_ms: dict[str, float] = Field(default_factory=dict)
    answer_id: str
    query: str
    answer: str
    citations: list[EvidenceCitation] = Field(default_factory=list)
    claims: list[EvidenceClaim] = Field(default_factory=list)
    trace_id: str
    model: str
    latency_ms: float = Field(ge=0)
    token_usage: EvidenceTokenUsage = Field(default_factory=EvidenceTokenUsage)


class TokenUsage(AgentModel):
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    estimated_cost: float = Field(default=0, ge=0)


class ReportFinding(AgentModel):
    finding_id: str
    text: str = Field(min_length=1, max_length=2000)
    citation_ids: list[str] = Field(min_length=1)


class ResearchReport(AgentModel):
    report_id: str = Field(pattern=r"^report_[0-9a-f]{12}$")
    run_id: str = Field(pattern=r"^run_[0-9a-f]{12}$")
    question: str = Field(min_length=1, max_length=4000)
    status: Literal["completed", "partial", "refused"]
    summary: str
    findings: list[ReportFinding] = Field(default_factory=list)
    citations: list[EvidenceCitation] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    saved_note_ids: list[str] = Field(default_factory=list)
    generated_at: datetime
    model: str | None = None
    token_usage: TokenUsage = Field(default_factory=TokenUsage)

    @model_validator(mode="after")
    def validate_report_evidence(self) -> ResearchReport:
        citation_ids = {citation.citation_id for citation in self.citations}
        if len(citation_ids) != len(self.citations):
            raise ValueError("duplicate report citation id")
        finding_citation_ids = {
            citation_id
            for finding in self.findings
            for citation_id in finding.citation_ids
        }

        if self.status in {"completed", "partial"}:
            if not self.findings:
                raise ValueError("completed and partial reports require findings")
            if not self.citations:
                raise ValueError("completed and partial reports require citations")
            if not finding_citation_ids.issubset(citation_ids):
                raise ValueError("finding citations must exist in the report")
            if any(citation.evidence_trace_id is None for citation in self.citations):
                raise ValueError("report citations require evidence_trace_id")
        elif self.findings or self.citations:
            raise ValueError("refused reports must not include findings")

        return self


class RunAudit(AgentModel):
    decisions: list[dict[str, Any]] = Field(default_factory=list)
    usage: dict[str, int | None] = Field(default_factory=dict)
    costs: dict[str, float | None] = Field(default_factory=dict)
    tools_succeeded: bool | None = None
    task_completed: bool | None = None


class AgentRunResponse(RunAudit):
    run_id: str = Field(pattern=r"^run_[0-9a-f]{12}$")
    status: RunStatus
    question: str = Field(min_length=1, max_length=4000)
    collection: str = Field(min_length=1, max_length=100)
    plan: ResearchPlan | None = None
    steps: list[AgentStep] = Field(default_factory=list, max_length=6)
    report: ResearchReport | None = None
    errors: list[AgentError] = Field(default_factory=list)
    started_at: datetime
    completed_at: datetime
    duration_ms: float = Field(ge=0)

    @model_validator(mode="after")
    def validate_timestamps(self) -> AgentRunResponse:
        if self.completed_at < self.started_at:
            raise ValueError("completed_at must not precede started_at")
        return self


class AgentRunTrace(RunAudit):
    run_id: str = Field(pattern=r"^run_[0-9a-f]{12}$")
    request: AgentRunRequest
    runtime_config: dict[str, Any] = Field(default_factory=dict)
    status: RunStatus
    plan: ResearchPlan | None = None
    steps: list[AgentStep] = Field(default_factory=list, max_length=6)
    report: ResearchReport | None = None
    errors: list[AgentError] = Field(default_factory=list)
    started_at: datetime
    completed_at: datetime

    @model_validator(mode="after")
    def validate_timestamps(self) -> AgentRunTrace:
        if self.completed_at < self.started_at:
            raise ValueError("completed_at must not precede started_at")
        return self
