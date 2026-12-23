"""Run the deterministic four-tool Agent v0 acceptance scenario."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
from typing import Any

from dotenv import dotenv_values, load_dotenv
import httpx

from app.config import Settings
from app.fixed_scenario import (
    FIXED_SCENARIO_QUESTION,
    FixedScenarioPlanner,
    fixed_scenario_problems,
)
from app.models import AgentRunRequest, AgentRunResponse
from app.orchestrator import AgentOrchestrator
from app.storage import TracePersistenceError, TraceStore


PROJECT_ROOT = Path(__file__).resolve().parent
AGENT_ENV_PATH = PROJECT_ROOT / ".env"
EVIDENCELAB_ENV_PATH = PROJECT_ROOT.parent / "evidence-lab" / ".env"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the fixed four-tool Agent v0 acceptance chain."
    )
    parser.add_argument(
        "--evidence-url",
        default="http://127.0.0.1:8000",
        help="Running EvidenceLab base URL.",
    )
    parser.add_argument(
        "--collection",
        default="default",
        help="EvidenceLab collection used by both RAG tools.",
    )
    parser.add_argument(
        "--runtime-dir",
        type=Path,
        default=PROJECT_ROOT / "data" / "runtime",
        help="Directory for the persisted Agent Trace.",
    )
    parser.add_argument(
        "--notes-dir",
        type=Path,
        default=PROJECT_ROOT / "data" / "notes",
        help="Directory for the save_note tool.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        settings = _build_settings(args)
        _require_evidence_health(args.evidence_url)
        response, trace_path = asyncio.run(_run_fixed_chain(settings, args))
    except (httpx.HTTPError, TracePersistenceError, ValueError) as exc:
        print(
            f"Fixed chain failed: {_exception_chain(exc)}",
            file=sys.stderr,
        )
        return 1

    problems = fixed_scenario_problems(response)
    trace = TraceStore(settings.runtime_dir).load(response.run_id)
    if trace is None:
        problems.append("persisted trace was not found")
    elif trace.steps != response.steps or trace.report != response.report:
        problems.append("persisted trace does not match the run response")

    summary: dict[str, Any] = {
        "run_id": response.run_id,
        "status": response.status,
        "collection": response.collection,
        "tools": [step.tool_call.tool for step in response.steps],
        "findings": len(response.report.findings)
        if response.report is not None
        else 0,
        "citations": len(response.report.citations)
        if response.report is not None
        else 0,
        "saved_note_ids": response.report.saved_note_ids
        if response.report is not None
        else [],
        "trace_path": trace_path.as_posix(),
        "problems": problems,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if not problems else 1


async def _run_fixed_chain(
    settings: Settings,
    args: argparse.Namespace,
) -> tuple[AgentRunResponse, Path]:
    settings.ensure_directories()
    trace_store = TraceStore(settings.runtime_dir)
    orchestrator = AgentOrchestrator(
        settings,
        planner=FixedScenarioPlanner(),
        trace_store=trace_store,
    )
    response = await orchestrator.run(
        AgentRunRequest(
            question=FIXED_SCENARIO_QUESTION,
            collection=args.collection,
            max_steps=4,
        )
    )
    return response, trace_store.path_for(response.run_id)


def _build_settings(args: argparse.Namespace) -> Settings:
    load_dotenv(AGENT_ENV_PATH, override=False)
    evidence_values = (
        dotenv_values(EVIDENCELAB_ENV_PATH)
        if EVIDENCELAB_ENV_PATH.is_file()
        else {}
    )
    api_key = os.getenv("AGENT_LLM_API_KEY") or evidence_values.get(
        "EVIDENCELAB_LLM_API_KEY"
    )
    if not api_key:
        raise ValueError(
            "AGENT_LLM_API_KEY is not configured and no local EvidenceLab key "
            "is available for fallback."
        )

    settings_options: dict[str, Any] = {
        "evidence_base_url": args.evidence_url,
        "runtime_dir": args.runtime_dir,
        "notes_dir": args.notes_dir,
        "llm_api_key": api_key,
    }
    llm_base_url = os.getenv("AGENT_LLM_BASE_URL") or evidence_values.get(
        "EVIDENCELAB_LLM_BASE_URL"
    )
    model_name = os.getenv("AGENT_MODEL") or evidence_values.get(
        "EVIDENCELAB_LLM_MODEL"
    )
    if llm_base_url:
        settings_options["llm_base_url"] = llm_base_url
    if model_name:
        settings_options["model_name"] = model_name
    return Settings(_env_file=AGENT_ENV_PATH, **settings_options)


def _require_evidence_health(base_url: str) -> None:
    response = httpx.get(
        f"{base_url.rstrip('/')}/api/v1/health",
        timeout=5.0,
    )
    response.raise_for_status()


def _exception_chain(exc: BaseException) -> str:
    messages: list[str] = []
    current: BaseException | None = exc
    while current is not None:
        message = str(current).strip()
        rendered = type(current).__name__
        if message:
            rendered = f"{rendered}: {message}"
        messages.append(rendered)
        current = current.__cause__
    return " <- ".join(messages)


if __name__ == "__main__":
    raise SystemExit(main())
