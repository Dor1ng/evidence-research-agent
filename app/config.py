"""Environment-backed Agent configuration."""

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    """Runtime settings loaded from AGENT_* environment variables."""

    app_name: str = "Evidence Research Agent"
    environment: str = "development"
    web_origins: list[str] = ["http://127.0.0.1:8000", "http://localhost:8000"]
    evidence_base_url: str = "http://127.0.0.1:8000"
    runtime_dir: Path = PROJECT_ROOT / "data" / "runtime"
    notes_dir: Path = PROJECT_ROOT / "data" / "notes"

    llm_base_url: str = "https://api.deepseek.com"
    llm_api_key: str | None = None
    model_name: str = Field(
        default="deepseek-chat",
        validation_alias=AliasChoices("AGENT_MODEL", "model_name"),
    )
    temperature: float = Field(default=0.0, ge=0, le=2)

    # Optional, same currency as EvidenceLab. Missing prices remain unknown.
    input_cost_per_million: float | None = Field(default=None, ge=0)
    output_cost_per_million: float | None = Field(default=None, ge=0)

    top_k: int = Field(default=5, ge=1, le=20)
    max_steps: int = Field(default=6, ge=1, le=6)
    planner_timeout_seconds: int = Field(default=60, ge=1, le=300)
    reporter_timeout_seconds: int = Field(default=60, ge=1, le=300)

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_prefix="AGENT_",
        extra="ignore",
        populate_by_name=True,
        protected_namespaces=("settings_",),
    )

    def ensure_directories(self) -> None:
        """Create local runtime directories without creating source files."""
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.notes_dir.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
