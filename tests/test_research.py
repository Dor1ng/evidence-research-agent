"""Offline regression for typed research, provenance and event replay."""

import asyncio
import json
import time
from collections import Counter
from pathlib import Path

from fastapi.testclient import TestClient
import httpx
import pytest

from app.config import Settings
from app.flow import resolve
from app.main import create_app
from app.models import AgentRunTrace, PlanStepDraft
from app.orchestrator import AgentOrchestrator
from app.planner import ResearchPlanner
from app.reporter import ResearchReporter, extract_answer_citations
from app.validator import validate_plan
from evals.run import Fixture, fixed, run_case, tasks


@pytest.mark.parametrize("endpoint", ["retrieve", "answer"])
def test_fixture_whitespace_keeps_period_and_raw_query(endpoint):
    fixture = Fixture(case("compare", 3), False)
    for period, expected in [("上期", "60%"), ("本期", "90%"), ("下期", None)]:
        query = f"银杏集群　{period} 命中率"
        req = httpx.Request("POST", f"http://fixture/{endpoint}", json={"query": query})
        data = fixture.http(req).json()
        assert data["query"] == query
        if expected:
            assert expected in str(data)
        else:
            assert not data.get("hits") and not data.get("citations")


def case(group, index=0):
    return [t for t in tasks() if t["group"] == group][index]


def test_partition_and_wrong_answer_control():
    assert Counter(t["group"] for t in tasks()).most_common()[-1][1] == 5
    assert len(set(t["id"] for t in tasks())) == 30
    result = asyncio.run(run_case(case("failure", 4), "fault", 1))
    assert result["tools_ok"] and not result["success"]
    assert not result["checks"]["evidence"]
    assert all(x is None for x in result["tokens"].values())


def test_comparison_follows_changed_evidence_and_records_offsets():
    t = case("compare")
    for new, expected in [(30, "10"), (55, "35")]:
        t["corpus"]["青松集群本期"] = f"青松集群本期命中率为 {new}%。"
        t.update(facts=["20%", f"{new}%"], value=expected)
        row = asyncio.run(run_case(t, "fixed", 1))
        assert row["success"], row["checks"]
        steps = row["trace"]["steps"]
        assert expected + "百分点" in steps[-1]["tool_call"]["arguments"]["content"]
        operand = steps[2]["sources"]["operands"][1]
        assert (
            operand["citation"]["quote"][operand["start"] : operand["end"]]
            == str(new) + "%"
        )
        citations = row["trace"]["report"]["citations"]
        assert [(c["citation_id"], c["original_citation_id"]) for c in citations] == [
            ("C1", "C1"),
            ("C2", "C1"),
        ]
        assert citations[0]["evidence_trace_id"] != citations[1]["evidence_trace_id"]
    assert asyncio.run(run_case(case("compare", 1), "fixed", 1))["success"]


@pytest.mark.parametrize("value", ["0%", "20秒", "无数据", "20% 或 25%"])
def test_unsafe_operands_do_not_write(value):
    t = case("compare")
    t["corpus"]["青松集群上期"] = value
    trace = asyncio.run(run_case(t, "fixed", 1))["trace"]
    assert not trace["task_completed"]
    assert [s["tool_call"]["tool"] for s in trace["steps"]] == ["rag_answer"] * 2
    assert not trace["report"]["saved_note_ids"]


def test_reference_validation_and_limits():
    plan = json.loads(fixed(case("compare")))
    assert validate_plan(plan).plan.status == "accepted"
    assert (
        validate_plan(
            {
                "objective": "search",
                "steps": [
                    dict(purpose="x", tool="rag_search", arguments={"query": "q"})
                ],
            }
        ).plan.status
        == "rejected"
    )
    assert (
        validate_plan(
            {
                "objective": "dup",
                "steps": plan["steps"] + [dict(plan["steps"][-1], step_id="s5")],
            }
        ).error.code
        == "plan_tool_limit_exceeded"
    )
    for ref in [
        dict(step="s4", field="number"),
        dict(step="s1", field="citations"),
        dict(step="s1", field="secret"),
    ]:
        plan["steps"][2]["arguments"]["base"] = ref
        assert validate_plan(plan).plan.status == "rejected"
    with pytest.raises(ValueError):
        resolve(
            PlanStepDraft.model_validate(plan["steps"][-1] | {"depends_on": ["s3"]}), []
        )


def test_recovery_refusal_and_attempt_limit():
    result = asyncio.run(run_case(case("revise"), "fault", 1))
    assert result["success"]
    assert [d["kind"] for d in result["trace"]["decisions"]].count("replan") == 1
    t = case("unknown")
    trace = asyncio.run(run_case(t, "fault", 1))["trace"]
    assert trace["status"] == "refused" and not trace["task_completed"]
    assert len(trace["steps"]) == 2
    assert [e["kind"] for e in trace["decisions"]].count("replan") == 1
    t["budget"] = 1
    assert len(asyncio.run(run_case(t, "fault", 1))["trace"]["steps"]) == 1


def test_background_replay_collision_fallback_and_v0(tmp_path: Path):
    import httpx
    from app.executor import ToolExecutor

    t = case("compare")
    fixture = Fixture(t, False)
    settings = Settings(
        _env_file=None, runtime_dir=tmp_path / "runtime", notes_dir=tmp_path / "notes"
    )

    async def plan(messages):
        return fixed(t)

    async def bad_report(messages):
        assert "C2" in messages[-1]["content"]
        return '{"summary":"[C9]","findings":[{"text":"bad","citation_ids":["C1"]}]}'

    mock = httpx.AsyncClient(transport=httpx.MockTransport(fixture.http))
    service = AgentOrchestrator(
        settings,
        planner=ResearchPlanner(settings, completer=plan),
        reporter=ResearchReporter(settings, completer=bad_report),
        executor_factory=lambda collection: ToolExecutor(
            settings, collection=collection, client=mock
        ),
    )
    with TestClient(create_app(settings, orchestrator=service)) as client:
        result = client.post(
            "/api/v1/agent/jobs",
            json={"question": t["question"], "collection": "sample"},
        )
        assert result.status_code == 202
        run = result.json()["run_id"]
        for _ in range(100):
            data = client.get("/api/v1/agent/jobs/" + run + "?after=1").json()
            if data["done"]:
                break
            time.sleep(0.01)
        assert data["done"]
        trace = client.get("/api/v1/agent/runs/" + run).json()
        assert data["events"] == trace["decisions"][1:]
        assert trace["status"] == "partial" and trace["tools_succeeded"]
        assert len(trace["report"]["citations"]) == 2
        assert len(list(settings.notes_dir.rglob("*.md"))) == 1
        for key in ("usage", "task_completed", "decisions", "tools_succeeded"):
            trace.pop(key)
        for c in trace["report"]["citations"]:
            c.pop("original_citation_id")
        old = AgentRunTrace.model_validate(trace)
        a = old.steps[0]
        assert len(extract_answer_citations([a, a])) == 1
        other = a.model_copy(deep=True)
        other.tool_call.result.data["citations"][0]["chunk_id"] = "different"
        with pytest.raises(ValueError, match="conflicting"):
            extract_answer_citations([a, other])
    asyncio.run(mock.aclose())


@pytest.mark.parametrize("action", ["recover", "duplicate", "overflow", "new_write"])
def test_replan_after_http_retry_respects_original_limits(tmp_path, action):
    import httpx
    from app.executor import ToolExecutor
    from app.models import AgentRunRequest

    task = case("single")
    fixture = Fixture(task, False)
    attempts = []

    def responder(req):
        attempts.append(req)
        if len(attempts) <= 2:
            return httpx.Response(503)
        return fixture.http(req)

    plans = []

    async def plan(messages):
        plans.append(messages)
        if len(plans) == 1:
            return fixed(task)
        assert "REPLAN" in messages[-1]["content"]
        candidate = json.loads(fixed(task, recovery=True))
        if action == "duplicate":
            candidate["steps"][0]["step_id"] = "s1"
        if action == "overflow":
            candidate["steps"].append(dict(candidate["steps"][0], step_id="third"))
        if action == "new_write":
            candidate["steps"].append(
                dict(
                    step_id="write",
                    purpose="save",
                    tool="save_note",
                    arguments=dict(
                        title="test", source=dict(step="retry", field="citations")
                    ),
                )
            )
        return json.dumps(candidate)

    async def run():
        cfg = Settings(
            _env_file=None, notes_dir=tmp_path / "notes", runtime_dir=tmp_path / "runs"
        )
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(responder)
        ) as client:
            service = AgentOrchestrator(
                cfg,
                planner=ResearchPlanner(cfg, completer=plan),
                reporter=ResearchReporter(cfg, completer=fixture.report),
            )
            return await service.run(
                AgentRunRequest(question=task["question"], max_steps=3),
                executor=ToolExecutor(cfg, client=client),
            )

    response = asyncio.run(run())
    assert len(plans) == 2 and response.steps[0].tool_call.attempt == 2
    assert not response.tools_succeeded
    assert response.task_completed == (action == "recover")
    assert len(attempts) == (3 if action == "recover" else 2)
    assert not list(tmp_path.rglob("*.md"))
