from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel

PROJECT_ROOT = Path(__file__).resolve().parent.parent

load_dotenv(PROJECT_ROOT / ".env")


class Settings(BaseModel):
    llama_base_url: str = "http://127.0.0.1:8080/api/agent/v1"
    llama_model: str = "local"
    llama_api_key: str = "local"
    llama_pin: str = ""
    workspace_root: Path = PROJECT_ROOT / "workspace"
    docs_root: Path = PROJECT_ROOT / "docs"
    max_context_tokens: int = 4000
    max_history_messages: int = 10
    command_timeout: int = 30
    auto_confirm: bool = False

    def llama_headers(self) -> dict[str, str]:
        """En-têtes pour le proxy Local Chat : Bearer + X-Pin si un PIN est défini."""
        headers = {
            "Authorization": f"Bearer {self.llama_api_key}",
            "Content-Type": "application/json",
        }
        if self.llama_pin:
            headers["X-Pin"] = self.llama_pin
        return headers


def _to_bool(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "oui"}


@lru_cache
def get_settings() -> Settings:
    defaults = Settings()
    return Settings(
        llama_base_url=os.getenv("LLAMA_BASE_URL", defaults.llama_base_url).rstrip("/"),
        llama_model=os.getenv("LLAMA_MODEL", defaults.llama_model),
        llama_api_key=os.getenv("LLAMA_API_KEY", defaults.llama_api_key),
        llama_pin=os.getenv("LLAMA_PIN", defaults.llama_pin),
        workspace_root=Path(os.getenv("WORKSPACE_ROOT", str(defaults.workspace_root))).resolve(),
        docs_root=Path(os.getenv("DOCS_ROOT", str(defaults.docs_root))).resolve(),
        max_context_tokens=int(os.getenv("MAX_CONTEXT_TOKENS", defaults.max_context_tokens)),
        max_history_messages=int(os.getenv("MAX_HISTORY_MESSAGES", defaults.max_history_messages)),
        command_timeout=int(os.getenv("COMMAND_TIMEOUT", defaults.command_timeout)),
        auto_confirm=_to_bool(os.getenv("AUTO_CONFIRM", "false")),
    )
