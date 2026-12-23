from pathlib import Path

from fastapi.testclient import TestClient

from app import __version__
from app.config import Settings
from app.main import create_app


def test_health_endpoint_and_directory_initialization(tmp_path: Path) -> None:
    runtime_dir = tmp_path / "runtime"
    notes_dir = tmp_path / "notes"
    settings = Settings(
        _env_file=None,
        runtime_dir=runtime_dir,
        notes_dir=notes_dir,
    )

    app = create_app(settings)

    with TestClient(app) as client:
        response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "app": "Evidence Research Agent",
        "version": __version__,
        "evidence_base_url": "http://127.0.0.1:8000",
    }
    assert runtime_dir.is_dir()
    assert notes_dir.is_dir()
