"""Atomic persistence for complete Agent run traces."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
from typing import Any

from pydantic import ValidationError

from app import __version__
from app.config import Settings
from app.models import AgentRunTrace
from app.validator import TOOL_LIMITS


RUN_ID_PATTERN = re.compile(r"^run_[0-9a-f]{12}$")
TOOL_TIMEOUT_SECONDS = {
    "rag_search": 20,
    "rag_answer": 90,
    "calculator": 2,
    "save_note": 5,
}


class TracePersistenceError(RuntimeError):
    """A trace could not be written or read safely."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def build_runtime_config(
    settings: Settings,
    *,
    collection: str,
    git_revision: str | None = None,
) -> dict[str, Any]:
    """Build the credential-free runtime section stored with each trace."""

    return {
        "agent_version": __version__,
        "evidence_base_url": settings.evidence_base_url,
        "collection": collection,
        "agent_model": settings.model_name,
        "temperature": settings.temperature,
        "retrieval_top_k": settings.top_k,
        "tool_timeouts_seconds": TOOL_TIMEOUT_SECONDS,
        "tool_retry_limits": {
            "http_tools": 1,
            "calculator": 0,
            "save_note": 0,
        },
        "tool_call_limits": TOOL_LIMITS,
        "git_revision": git_revision,
    }


class TraceStore:
    """Read and write one complete trace per run as atomic JSON files."""

    def __init__(self, runtime_dir: Path) -> None:
        self.runtime_dir = runtime_dir
        self.runs_dir = runtime_dir / "runs"

    def path_for(self, run_id: str) -> Path:
        if not RUN_ID_PATTERN.fullmatch(run_id):
            raise TracePersistenceError(
                "trace_write_failed",
                "run_id 不符合 Trace 文件命名规则。",
            )

        runs_root = self.runs_dir.resolve()
        path = (runs_root / f"{run_id}.json").resolve()
        if not path.is_relative_to(runs_root):
            raise TracePersistenceError(
                "trace_write_failed",
                "Trace 路径越过了 runtime 根目录。",
            )
        return path

    def save(self, trace: AgentRunTrace) -> Path:
        """Write a complete trace, replacing the prior copy atomically."""

        path = self.path_for(trace.run_id)
        temp_path = path.with_name(
            f"{path.name}.{secrets.token_hex(4)}.tmp"
        )

        try:
            self.runs_dir.mkdir(parents=True, exist_ok=True)
            payload = trace.model_dump(mode="json")
            rendered = (
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
            )
            temp_path.write_text(
                rendered,
                encoding="utf-8",
                newline="\n",
            )
            os.replace(temp_path, path)
        except (OSError, TypeError, ValueError) as exc:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise TracePersistenceError(
                "trace_write_failed",
                "Agent Trace 写入失败。",
            ) from exc

        return path

    def load(self, run_id: str) -> AgentRunTrace | None:
        """Load a trace, returning None only when the run file is absent."""

        path = self.path_for(run_id)
        if not path.exists():
            return None

        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            return AgentRunTrace.model_validate(payload)
        except (OSError, ValueError, ValidationError) as exc:
            raise TracePersistenceError(
                "trace_read_failed",
                "Agent Trace 读取失败或内容不合法。",
            ) from exc


def save_trace(trace: AgentRunTrace, runtime_dir: Path) -> Path:
    return TraceStore(runtime_dir).save(trace)


def load_trace(
    run_id: str,
    runtime_dir: Path,
) -> AgentRunTrace | None:
    return TraceStore(runtime_dir).load(run_id)
