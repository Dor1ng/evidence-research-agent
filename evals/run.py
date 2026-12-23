"""Run frozen Agent tasks with a fixture RAG, or opt into configured services."""

import argparse
import asyncio
from collections import Counter
from hashlib import sha256
import json
import math
import re
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory

import httpx

from app.config import Settings
from app.executor import ToolExecutor
from app.models import AgentRunRequest
from app.orchestrator import AgentOrchestrator
from app.planner import ResearchPlanner
from app.reporter import ResearchReporter
from app.validator import validate_plan

TASKS = Path(__file__).with_name("tasks.jsonl")
DIGEST = "0f167b98f39b36f2c3fc4786bfbbabfdf0632dc325b25ff3b8142c552458c3e0"


def tasks():
    raw = TASKS.read_bytes().replace(b"\r\n", b"\n")
    if sha256(raw).hexdigest() != DIGEST:
        raise ValueError("task set changed; version it before running")
    return [json.loads(line) for line in raw.splitlines()]


def fixed(t, legacy=False, recovery=False):
    steps = []

    def add(tool, **args):
        step = dict(purpose=tool, tool=tool, arguments=args)
        if not legacy:
            if tool == "rag_answer" and t["group"] == "multi":
                step["arguments"]["query"] = {"step": "s1", "field": "query"}
            step["step_id"] = "retry" if recovery else f"s{len(steps)+1}"
        steps.append(step)

    keys = list(t["corpus"])
    if t["group"] == "multi":
        add("rag_search", query=t["question"])
    for key in keys:
        add(
            "rag_answer",
            query=(
                key + "磁盘容量"
                if recovery and t["group"] == "unknown"
                else key + "命中率" if recovery or len(keys) > 1 else t["question"]
            ),
        )
    if t["value"]:
        if legacy:
            add("calculator", expression="30-20")
        else:
            add(
                "calculator",
                operation="points" if t["unit"] == "百分点" else "growth",
                base={"step": "s1", "field": "number"},
                current={"step": "s2", "field": "number"},
            )
    if t["notes"]:
        if legacy:
            add("save_note", title="研究", content="固定模板")
        else:
            add(
                "save_note",
                title="研究",
                source={
                    "step": f"s{len(steps)}",
                    "field": "calculation" if t["value"] else "citations",
                },
            )
    return json.dumps({"objective": t["question"], "steps": steps}, ensure_ascii=False)


def fixture_query(value: str) -> str:
    """Ignore whitespace in synthetic Chinese lookups, retaining the raw trace."""
    return "".join(value.split())


class Fixture:
    def __init__(self, task, inject):
        self.task = task
        self.fault = task["fault"] if inject else None
        self.calls = 0
        self.quotes = []

    def http(self, req):
        self.calls += 1
        t = self.task
        q = json.loads(req.content)["query"]
        if self.calls == 1:
            if self.fault == "timeout":
                raise httpx.ReadTimeout("fixture", request=req)
            if self.fault == "503":
                return httpx.Response(503)
        trace = f"trace_{t['id']}_{self.calls}"
        lookup = fixture_query(q)
        text = next(
            (v for k, v in t["corpus"].items() if fixture_query(k) in lookup), ""
        )
        if "磁盘" in lookup or (self.calls == 1 and self.fault == "first_empty"):
            text = ""
        cid = "chunk_" + trace
        data = dict(query=q, trace_id=trace)
        if req.url.path.endswith("retrieve"):
            chunk = dict(
                chunk_id=cid,
                document_id="fixture",
                ordinal=0,
                text=text,
                heading_path=[],
                start_char=0,
                end_char=len(text),
                character_count=len(text),
                sha256=sha256(text.encode()).hexdigest(),
                provenance={},
            )
            data["hits"] = [dict(chunk=chunk, rank=1, score=1)] if text else []
        else:
            cite = dict(
                citation_id="C1",
                quote=text,
                start_char=0,
                end_char=len(text),
                chunk_id=cid,
                source=t["id"] + ".txt",
                provenance={},
            )
            if text:
                self.quotes.append(text)
            data.update(
                answer_id=trace,
                answer=text + "[C1]" if text else "现有资料不足以回答该问题。",
                citations=[cite] if text else [],
                model="fixture",
                latency_ms=0,
                timings_ms={},
                evidence_gate=None,
            )
        return httpx.Response(200, json=data)

    async def report(self, messages):
        findings = [
            dict(text=q, citation_ids=[f"C{i}"]) for i, q in enumerate(self.quotes, 1)
        ]
        if self.fault == "wrong_report":
            findings[0]["text"] = "命中率为 999%。"
        return json.dumps(
            dict(summary=" ".join(f["text"] for f in findings), findings=findings)
        )


def contains(text, expected):
    return bool(
        re.search(r"(?<![+\d.\-])" + re.escape(expected), text.replace(" ", ""))
    )


def grade(t, run, root, inject):
    calls = [s.tool_call for s in run.steps]
    tools = [c.tool for c in calls]
    required = Counter(t["required"])
    if not inject and t["group"] == "revise":
        required["rag_answer"] = 1
    selected = not (required - Counter(tools)) and set(tools) <= set(t["allowed"])
    ordered = all(
        a in tools and b in tools and tools.index(a) < tools.index(b)
        for a, b in (d.split(">") for d in t["dependencies"])
    )
    report = run.report
    citations = {c.citation_id: c for c in report.citations} if report else {}
    findings = report.findings if report else []
    notes = list(root.rglob("*.md"))
    body = "\n".join(p.read_text(encoding="utf8") for p in notes)
    params = all(
        any(
            fixture_query(k) in fixture_query(c.arguments.get("query", ""))
            for k in t["corpus"]
        )
        for c in calls
        if c.tool.startswith("rag_")
    )
    checks = dict(
        selection=selected,
        dependencies=ordered,
        budget=len(calls) <= t["budget"],
        writes=len(notes) == t["notes"] == tools.count("save_note"),
        status=run.status == ("completed" if t["facts"] else "refused"),
    )
    checks["side_effects"] = all(
        Path(c.result.data["path"]).is_relative_to(root / "notes")
        for c in calls
        if c.tool == "save_note" and c.result and c.result.outcome == "ok"
    )
    if not t["facts"]:
        checks["refusal"] = bool(
            report and report.status == "refused" and not findings and not citations
        )
        params &= all("磁盘" in fixture_query(c.arguments.get("query", "")) for c in calls)
    else:
        checks["evidence"] = all(
            any(
                contains(f.text, fact)
                and any(
                    k in citations
                    and contains(citations[k].quote, fact)
                    and citations[k].quote in t["corpus"].values()
                    and citations[k].evidence_trace_id
                    for k in f.citation_ids
                )
                for f in findings
            )
            for fact in t["facts"]
        )
        if t["notes"]:
            checks["note"] = all(contains(body, fact) for fact in t["facts"]) and all(
                c.evidence_trace_id in body for c in citations.values()
            )
        if t["value"]:
            target = t["value"] + t["unit"]
            checks["calculation"] = any(
                c.tool == "calculator"
                and c.result
                and c.result.data.get("value") == t["value"]
                and c.result.data.get("unit") == t["unit"]
                for c in calls
            )
            checks["formula"] = any(
                c.arguments["expression"] in body
                for c in calls
                if c.tool == "calculator"
            )
            checks["result"] = contains(body, target) and any(
                contains(f.text, target) for f in findings
            )
    if inject and t["fault"] == "first_empty":
        checks["changed_query"] = len({fixture_query(c.arguments.get("query", "")) for c in calls}) > 1
    checks["parameters"] = (
        bool(calls)
        and params
        and checks.get("calculation", True)
        and checks.get("note", True)
    )
    return checks


class LegacyPlanner:
    """Static v0 control, intentionally no recovery or generated arguments."""

    def __init__(self, task):
        self.task = task

    async def plan(self, question, *, max_steps):
        return validate_plan(
            json.loads(fixed(self.task, legacy=True)), max_steps=max_steps
        )


async def run_case(t, mode, iteration=1):
    inject = mode in ("fault", "legacy")
    fixture = Fixture(t, inject)

    async def planner(messages):
        return fixed(
            t,
            legacy=mode == "legacy",
            recovery=any("REPLAN" in m["content"] for m in messages),
        )

    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        cfg = Settings(runtime_dir=root / "runs", notes_dir=root / "notes")
        free = mode == "free"
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(fixture.http)
        ) as client:
            service = AgentOrchestrator(
                cfg,
                planner=(
                    LegacyPlanner(t)
                    if mode == "legacy"
                    else ResearchPlanner(cfg, completer=None if free else planner)
                ),
                reporter=ResearchReporter(
                    cfg, completer=None if free else fixture.report
                ),
            )
            run = await service.run(
                AgentRunRequest(
                    question=t["question"], collection="fixture", max_steps=t["budget"]
                ),
                executor=ToolExecutor(cfg, collection="fixture", client=client),
            )
        checks = grade(t, run, root, inject)
        return dict(
            id=t["id"],
            split=t["split"],
            round=iteration,
            mode=mode,
            model=cfg.model_name if free else "fixture",
            temperature=cfg.temperature,
            steps=len(run.steps),
            latency_ms=run.duration_ms,
            checks=checks,
            success=all(checks.values()),
            tools_ok=all(s.status == "succeeded" for s in run.steps)
            and bool(run.steps),
            recoverable=inject and t["fault"] in ("timeout", "503", "first_empty"),
            tokens=run.usage,
            costs=run.costs,
            cost=sum(run.costs.values()) if None not in run.costs.values() else None,
            trace=run.model_dump(mode="json"),
        )


def summarize(rows):
    failures = [r for r in rows if r["recoverable"]]
    return dict(
        n=len(rows),
        success=mean(r["success"] for r in rows),
        selection=mean(r["checks"]["selection"] for r in rows),
        parameters=mean(r["checks"]["parameters"] for r in rows),
        recovery=mean(r["success"] for r in failures) if failures else None,
        avg_steps=mean(r["steps"] for r in rows),
        p95_ms=sorted(r["latency_ms"] for r in rows)[math.ceil(len(rows) * 0.95) - 1],
        tokens={
            k: (
                sum(r["tokens"][k] for r in rows)
                if all(r["tokens"].get(k) is not None for r in rows)
                else None
            )
            for k in ["planner", "rag", "reporter"]
        },
        cost=(
            sum(r["cost"] for r in rows)
            if all(r["cost"] is not None for r in rows)
            else None
        ),
    )


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode", choices=["legacy", "fixed", "fault", "free"], required=True
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--split", choices=["dev", "acceptance", "all"], default="dev")
    parser.add_argument("--paid", action="store_true")
    args = parser.parse_args()
    if args.rounds < 1 or (args.mode == "free" and not args.paid):
        parser.error("free requires --paid; rounds must be positive")
    if args.mode == "free" and not Settings().llm_api_key:
        parser.error("free requires an Agent model key")
    args.out.mkdir(parents=True, exist_ok=False)
    rows = []
    with (args.out / "runs.jsonl").open("w", encoding="utf8") as f:
        for i in range(1, args.rounds + 1):
            for t in tasks():
                if args.split not in (t["split"], "all"):
                    continue
                row = await run_case(t, args.mode, i)
                rows.append(row)
                print(json.dumps(row, ensure_ascii=False), file=f, flush=True)
    results = {
        k: summarize([r for r in rows if r["split"] == k])
        for k in sorted({r["split"] for r in rows})
    }
    results["total"] = summarize(rows)
    print(results)
    (args.out / "summary.json").write_text(
        json.dumps(dict(tasks=DIGEST, metrics=results), indent=2), encoding="utf8"
    )


if __name__ == "__main__":
    asyncio.run(main())
