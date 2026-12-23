"""Resolve evidence-bound arguments. No template execution or arbitrary JSON paths."""

from decimal import Decimal
import re

from app.models import AgentStep, PlanStepDraft
from app.reporter import extract_answer_citations
from app.validator import TOOL_ARGUMENT_MODELS

NUMBER = re.compile(
    r"(?<![\d.,+\-])([+-]?\d+(?:\.\d+)?)\s*(个百分点|%|％|毫秒|ms|秒|小时|分钟|万元|元|人|次|个|台|GB|MB|QPS|条)(?![A-Za-z])"
)


def operand(step: AgentStep):
    result = step.tool_call.result
    answer = result.data["answer"]
    if len(list(NUMBER.finditer(answer))) != 1:
        raise ValueError("回答必须明确给出一个带单位数值")
    matches = []
    for citation in extract_answer_citations([step]):
        if citation.end_char - citation.start_char != len(citation.quote):
            continue
        marker = f"[{citation.original_citation_id}]"
        cited_numbers = []
        for x in NUMBER.finditer(answer):
            # Only consider the marker attached to this clause, not one in
            # an unrelated part of the answer.
            tail = answer[x.end() :]
            labels = re.match(r"[\s。.,，；;]*((?:\[C[0-9]+\]\s*)+)", tail)
            if labels and marker in labels[1]:
                cited_numbers.append(x.groups())
        for m in NUMBER.finditer(citation.quote):
            if m.groups() not in cited_numbers:
                continue
            matches.append(
                dict(
                    step=step.step_id,
                    value=m[1],
                    unit=m[2].replace("％", "%"),
                    citation=citation.model_dump(),
                    start=citation.start_char + m.start(),
                    end=citation.start_char + m.end(),
                )
            )
    if len(matches) != 1:
        raise ValueError("需要唯一且在回答和引用原文中一致的带单位数值")
    return matches[0]


def render(citations):
    return "\n".join(
        f"{c['source']} · {c['evidence_trace_id']}/{c['original_citation_id']} · "
        f"{c['chunk_id']} [{c['start_char']},{c['end_char']})\n{c['quote']}"
        for c in citations
    )


def resolve(draft: PlanStepDraft, steps: list[AgentStep]):
    prior = {
        s.step_id: s
        for s in steps
        if s.status == "succeeded"
        and s.tool_call.result
        and s.tool_call.result.outcome == "ok"
    }
    if any(d not in prior for d in draft.depends_on):
        raise ValueError("前置步骤未成功或没有证据")
    args = draft.arguments.copy()
    sources = dict(dependencies=draft.depends_on)
    if draft.tool == "rag_answer" and isinstance(args["query"], dict):
        data = prior[args["query"]["step"]].tool_call.result.data
        if not data.get("hits"):
            raise ValueError("检索为空")
        args["query"] = data["query"]
        sources.update(search_trace=data.get("trace_id"), field="query")
    if draft.tool == "calculator" and "operation" in args:
        base, current = (operand(prior[args[k]["step"]]) for k in ("base", "current"))
        unit, op = base["unit"], args["operation"]
        if unit != current["unit"] or (op == "points" and unit != "%"):
            raise ValueError("比较单位不一致或不适用于百分点")
        if unit == "%" and op == "difference":
            raise ValueError("百分比请明确使用百分点或相对增幅")
        if Decimal(base["value"]) == 0:
            raise ValueError("比较基数为零")
        x, y = base["value"], current["value"]
        expression = f"({y})-({x})"
        if op == "growth":
            expression = f"({expression})/({x})*100"
        args = {"expression": expression}
        sources.update(
            operands=[base, current],
            operation=op,
            unit={"points": "百分点", "growth": "%"}.get(op, unit),
        )
    if draft.tool == "save_note" and "source" in args:
        ref = args.pop("source")
        source = prior[ref["step"]]
        if ref["field"] == "calculation":
            data = source.tool_call.result.data
            citations = [m["citation"] for m in source.sources["operands"]]
            content = f"{data['expression']} = {data['value']}{data['unit']}\n"
        else:
            citations = [c.model_dump() for c in extract_answer_citations([source])]
            content = ""
        if not citations:
            raise ValueError("缺少可引用原文")
        args["content"] = content + render(citations)
    return (
        TOOL_ARGUMENT_MODELS[draft.tool]
        .model_validate(args)
        .model_dump(exclude_unset=True),
        sources,
    )
