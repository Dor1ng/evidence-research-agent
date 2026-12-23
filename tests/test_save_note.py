from datetime import UTC, datetime
from pathlib import Path
import re

import pytest

from app.tools.save_note import save_note


def test_save_note_writes_markdown_inside_notes_root(tmp_path: Path) -> None:
    notes_dir = tmp_path / "notes"
    saved_at = datetime(2026, 10, 21, 8, 30, tzinfo=UTC)

    result = save_note(
        {"title": "context_k 对比", "content": "- ck=5\n- Recall@5 不变"},
        notes_dir=notes_dir,
        now=saved_at,
    )

    assert result.outcome == "ok"
    note_id = result.data["note_id"]
    assert re.fullmatch(r"note_[0-9a-f]{12}", note_id)

    note_path = Path(result.data["path"])
    assert note_path.is_relative_to(notes_dir.resolve())
    assert note_path.parent.name == "2026-10-21"
    assert note_path.name == f"{note_id}.md"
    assert note_path.read_text(encoding="utf-8") == (
        "# context_k 对比\n\n- ck=5\n- Recall@5 不变\n"
    )
    assert result.data["byte_count"] == len(
        note_path.read_bytes()
    )


@pytest.mark.parametrize(
    ("title", "reason"),
    [
        ("../escape", "title_unsafe"),
        ("..\\escape", "title_unsafe"),
        ("bad\nname", "title_unsafe"),
        ("bad\x00name", "title_unsafe"),
        ("   ", "title_empty"),
    ],
)
def test_save_note_rejects_unsafe_titles(
    tmp_path: Path,
    title: str,
    reason: str,
) -> None:
    result = save_note(
        {"title": title, "content": "content"},
        notes_dir=tmp_path / "notes",
    )

    assert result.outcome == "error"
    assert result.data["error"]["code"] == "tool_rejected"
    assert result.data["error"]["details"]["reason"] == reason
    assert not (tmp_path / "notes").exists()


def test_save_note_returns_structured_write_error(tmp_path: Path) -> None:
    notes_dir = tmp_path / "notes"
    notes_dir.write_text("not a directory", encoding="utf-8")

    result = save_note(
        {"title": "无法写入", "content": "content"},
        notes_dir=notes_dir,
    )

    assert result.outcome == "error"
    assert result.data["error"]["code"] == "note_write_failed"
    assert (
        result.data["error"]["details"]["reason"]
        == "directory_creation_failed"
    )
