"""Application configuration loaded from environment."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict

# Load .env from project root regardless of cwd
ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env")


class Settings(BaseSettings):
    """Runtime configuration."""

    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    LLM_MODEL: str = os.getenv("LLM_MODEL", "gemini-2.5-flash-lite")

    POLICY_FILE: Path = ROOT_DIR / "assignment" / "policy_terms.json"
    TEST_CASES_FILE: Path = ROOT_DIR / "assignment" / "test_cases.json"
    TRACE_DIR: Path = ROOT_DIR / "traces"

    LLM_TIMEOUT_SECONDS: float = 30.0
    LLM_MAX_RETRIES: int = 2

    HOST: str = "127.0.0.1"
    PORT: int = 8000

    model_config = SettingsConfigDict(env_file=str(ROOT_DIR / ".env"), extra="ignore")


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.TRACE_DIR.mkdir(parents=True, exist_ok=True)
    return s
