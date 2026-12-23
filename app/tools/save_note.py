"""Safe local Markdown note persistence."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
import secrets
import unicodedata
from typing import Any

from pydantic import ValidationError

from app.models import SaveNoteArguments, ToolResult


def _error_result(
    code: str,
    message: str,
    *,
    reason: str,
) -> ToolResult:
    return ToolResult(
        outcome="error",
        summary=message,
        data={
            "error": {
                "code": code,
                "message": message,
                "retryable": False,
                "details": {"reason": reason},
            }
        },
    )


def _has_unsafe_title_character(value: str) -> bool:
    return any(
        character in {"/", "\\"}
        or unicodedata.category(character).startswith("C")
        for character in value
    )


def save_note(
    arguments: SaveNoteArguments | Mapping[str, Any],
    *,
    notes_dir: Path,
    now: datetime | None = None,
) -> ToolResult:
    """Write one new Markdown note without trusting user-controlled paths."""

    try:
        request = SaveNoteArguments.model_validate(arguments)
    except ValidationError:
        return _error_result(
            "tool_rejected",
            "save_note 参数不合法。",
            reason="arguments_invalid",
        )

    title = request.title.strip()
    if not title:
        return _error_result(
            "tool_rejected",
            "save_note 标题不能为空。",
            reason="title_empty",
        )
    if _has_unsafe_title_character(title):
        return _error_result(
            "tool_rejected",
            "save_note 标题包含路径分隔符或控制字符。",
            reason="title_unsafe",
        )

    saved_at = now or datetime.now(UTC)
    if saved_at.tzinfo is None:
        saved_at = saved_at.replace(tzinfo=UTC)
    else:
        saved_at = saved_at.astimezone(UTC)

    note_id = f"note_{secrets.token_hex(6)}"
    notes_root = notes_dir.resolve()
    day_dir = notes_root / saved_at.date().isoformat()
    note_path = (day_dir / f"{note_id}.md").resolve()
    if not note_path.is_relative_to(notes_root):
        return _error_result(
            "note_write_failed",
            "笔记路径越过了 notes 根目录。",
            reason="path_traversal",
        )

    rendered = f"# {title}\n\n{request.content}"
    if not rendered.endswith("\n"):
        rendered += "\n"

    try:
        day_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return _error_result(
            "note_write_failed",
            "笔记写入失败。",
            reason="directory_creation_failed",
        )

    try:
        note_path.write_text(rendered, encoding="utf-8", newline="\n")
    except OSError:
        return _error_result(
            "note_write_failed",
            "笔记写入失败。",
            reason="write_failed",
        )

    return ToolResult(
        outcome="ok",
        summary="笔记已保存。",
        data={
            "note_id": note_id,
            "path": note_path.as_posix(),
            "byte_count": len(rendered.encode("utf-8")),
        },
    )
