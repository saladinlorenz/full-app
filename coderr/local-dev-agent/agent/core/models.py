"""Sélection de modèle par rôle + quota/cache cloud.

Règle fondamentale : le modèle local (llama.cpp) est le seul autorisé à
exécuter des actions. « Cloud » ne désigne aucun fournisseur précis : c'est
une source de texte que l'utilisateur colle. Le cloud n'exécute et ne modifie
jamais rien ; il conseille. En cas de cloud désactivé ou de quota dépassé, on
retombe toujours sur le local.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

from agent.context_engine import approx_tokens

LOCAL = "local"
CLOUD = "cloud"
PROVIDERS = (LOCAL, CLOUD)
ROLES = ("plan", "build", "general")

DEFAULT_DAILY_REQUESTS = 50
DEFAULT_DAILY_TOKENS = 200_000

MAX_MODEL_NAME_LEN = 200


def _clean_model(model: str | None) -> str:
    """Valide un identifiant de modèle ; '' signifie « revenir au défaut »."""
    cleaned = (model or "").strip()
    if cleaned == "":
        return ""
    if len(cleaned) > MAX_MODEL_NAME_LEN or any(ch in cleaned for ch in "\n\r\t"):
        raise ValueError(f"Nom de modèle invalide : {cleaned[:50]!r}")
    return cleaned


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _today() -> str:
    return date.today().isoformat()


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")


class ModelManager:
    """Gère les préférences de modèle, le quota et le cache (fichiers JSON locaux)."""

    def __init__(self, workspace_root: str | Path, default_model: str = "") -> None:
        self.root = Path(workspace_root)
        self.default_env_model = default_model  # LLAMA_MODEL de la config .env
        self.agent_dir = self.root / ".agent"
        self.settings_path = self.agent_dir / "model_settings.json"
        self.usage_path = self.agent_dir / "cloud_usage.json"
        self.cache_path = self.agent_dir / "cloud_cache.json"

    # --------------------------------------------------------- préférences

    def _default_settings(self) -> dict[str, Any]:
        return {
            "roles": {role: LOCAL for role in ROLES},
            "llm_models": {role: "" for role in ROLES},
            "default_model": "",
            "cloud_enabled": True,
            "daily_limit_requests": DEFAULT_DAILY_REQUESTS,
            "daily_limit_tokens": DEFAULT_DAILY_TOKENS,
        }

    def _load_settings(self) -> dict[str, Any]:
        data = _read_json(self.settings_path, {})
        settings = self._default_settings()
        if isinstance(data, dict):
            roles = data.get("roles")
            if isinstance(roles, dict):
                for role in ROLES:
                    if roles.get(role) in PROVIDERS:
                        settings["roles"][role] = roles[role]
            llm_models = data.get("llm_models")
            if isinstance(llm_models, dict):
                for role in ROLES:
                    if isinstance(llm_models.get(role), str):
                        settings["llm_models"][role] = _clean_model(llm_models[role])
            if isinstance(data.get("default_model"), str):
                settings["default_model"] = _clean_model(data["default_model"])
            if isinstance(data.get("cloud_enabled"), bool):
                settings["cloud_enabled"] = data["cloud_enabled"]
            for key in ("daily_limit_requests", "daily_limit_tokens"):
                if isinstance(data.get(key), int):
                    settings[key] = data[key]
        return settings

    def _save_settings(self, settings: dict[str, Any]) -> None:
        _write_json(self.settings_path, settings)

    def providers(self) -> dict[str, str]:
        return dict(self._load_settings()["roles"])

    def get_role_provider(self, role: str) -> str:
        return self._load_settings()["roles"].get(role, LOCAL)

    def set_role_provider(self, role: str, provider: str) -> dict[str, str]:
        if role not in ROLES:
            raise ValueError(f"Rôle inconnu : '{role}'. Rôles : {', '.join(ROLES)}.")
        if provider not in PROVIDERS:
            raise ValueError(f"Fournisseur inconnu : '{provider}'.")
        settings = self._load_settings()
        settings["roles"][role] = provider
        self._save_settings(settings)
        return dict(settings["roles"])

    @property
    def cloud_enabled(self) -> bool:
        return bool(self._load_settings()["cloud_enabled"])

    # ------------------------------------------- modèles llama.cpp par rôle

    def llm_models(self) -> dict[str, str]:
        return dict(self._load_settings()["llm_models"])

    def get_role_llm_model(self, role: str) -> str:
        return self._load_settings()["llm_models"].get(role, "")

    def set_role_llm_model(self, role: str, model: str) -> dict[str, str]:
        """Choisit le modèle llama.cpp d'un rôle ('' = revenir au défaut)."""
        if role not in ROLES:
            raise ValueError(f"Rôle inconnu : '{role}'. Rôles : {', '.join(ROLES)}.")
        settings = self._load_settings()
        settings["llm_models"][role] = _clean_model(model)
        self._save_settings(settings)
        return dict(settings["llm_models"])

    @property
    def default_model(self) -> str:
        return self._load_settings()["default_model"]

    def set_default_model(self, model: str) -> str:
        """Définit le modèle par défaut ('' = revenir à LLAMA_MODEL du .env)."""
        settings = self._load_settings()
        settings["default_model"] = _clean_model(model)
        self._save_settings(settings)
        return settings["default_model"]

    def effective_llm_model(self, role: str) -> str:
        """Modèle effectif d'un rôle : rôle > défaut agent > LLAMA_MODEL (.env)."""
        return self.get_role_llm_model(role) or self.default_model or self.default_env_model

    def set_cloud_enabled(self, enabled: bool) -> None:
        settings = self._load_settings()
        settings["cloud_enabled"] = bool(enabled)
        self._save_settings(settings)

    def resolve_provider(self, role: str, task_provider: str | None = None) -> str:
        """Retourne le fournisseur effectif, avec repli obligatoire sur le local."""
        chosen = task_provider if task_provider in PROVIDERS else self.get_role_provider(role)
        if chosen == CLOUD and (not self.cloud_enabled or self.quota_exceeded()):
            return LOCAL
        return chosen

    # -------------------------------------------------------------- quota

    def _default_usage(self) -> dict[str, Any]:
        return {"days": {}, "last_call": None, "last_error": None, "cache_hits": 0}

    def _load_usage(self) -> dict[str, Any]:
        data = _read_json(self.usage_path, {})
        usage = self._default_usage()
        if isinstance(data, dict):
            usage.update({k: data[k] for k in usage if k in data})
        return usage

    def _save_usage(self, usage: dict[str, Any]) -> None:
        _write_json(self.usage_path, usage)

    def usage_today(self) -> dict[str, int]:
        days = self._load_usage().get("days", {})
        today = days.get(_today(), {}) if isinstance(days, dict) else {}
        return {"requests": int(today.get("requests", 0)), "tokens": int(today.get("tokens", 0))}

    def quota_exceeded(self) -> bool:
        settings = self._load_settings()
        used = self.usage_today()
        return (
            used["requests"] >= settings["daily_limit_requests"]
            or used["tokens"] >= settings["daily_limit_tokens"]
        )

    def record_cloud(self, prompt: str = "", response: str = "", error: str | None = None) -> None:
        usage = self._load_usage()
        days = usage.setdefault("days", {})
        day = days.setdefault(_today(), {"requests": 0, "tokens": 0})
        day["requests"] = int(day.get("requests", 0)) + 1
        day["tokens"] = int(day.get("tokens", 0)) + approx_tokens(prompt) + approx_tokens(response)
        usage["last_call"] = _now()
        usage["last_error"] = error
        self._save_usage(usage)

    # -------------------------------------------------------------- cache

    def _cache_key(self, prompt: str) -> str:
        return hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:32]

    def _load_cache(self) -> dict[str, Any]:
        data = _read_json(self.cache_path, {})
        return data if isinstance(data, dict) else {}

    def cache_get(self, prompt: str) -> str | None:
        entry = self._load_cache().get(self._cache_key(prompt))
        if isinstance(entry, dict) and isinstance(entry.get("response"), str):
            usage = self._load_usage()
            usage["cache_hits"] = int(usage.get("cache_hits", 0)) + 1
            self._save_usage(usage)
            return entry["response"]
        return None

    def cache_put(self, prompt: str, response: str) -> None:
        cache = self._load_cache()
        cache[self._cache_key(prompt)] = {"response": response, "ts": _now()}
        _write_json(self.cache_path, cache)

    # ------------------------------------------------------------- statut

    def cloud_status(self) -> dict[str, Any]:
        settings = self._load_settings()
        usage = self._load_usage()
        used = self.usage_today()
        return {
            "enabled": settings["cloud_enabled"],
            "requests_today": used["requests"],
            "tokens_today": used["tokens"],
            "daily_limit_requests": settings["daily_limit_requests"],
            "daily_limit_tokens": settings["daily_limit_tokens"],
            "requests_remaining": max(settings["daily_limit_requests"] - used["requests"], 0),
            "tokens_remaining": max(settings["daily_limit_tokens"] - used["tokens"], 0),
            "quota_exceeded": self.quota_exceeded(),
            "last_call": usage.get("last_call"),
            "last_error": usage.get("last_error"),
            "cache_hits": int(usage.get("cache_hits", 0)),
        }
