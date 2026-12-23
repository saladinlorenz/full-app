from __future__ import annotations

import httpx

from agent.config import Settings


class LlmError(RuntimeError):
    """Erreur de communication avec le serveur llama.cpp."""


def fetch_models(settings: Settings, timeout: float = 5.0) -> tuple[list[str], str | None]:
    """Liste les modèles exposés par le serveur (GET /models, compatible OpenAI).

    Retourne (modèles triés, erreur). En cas d'échec : ([], message clair),
    jamais d'exception — l'interface doit rester utilisable hors-ligne.
    """
    url = f"{settings.llama_base_url}/models"
    try:
        response = httpx.get(url, headers=settings.llama_headers(), timeout=timeout)
        response.raise_for_status()
        payload = response.json()
    except httpx.HTTPError as error:
        return [], f"Serveur injoignable ({url}) : {error}"
    except ValueError:
        return [], f"Réponse invalide de {url} (JSON attendu)."

    data = payload.get("data", payload) if isinstance(payload, dict) else payload
    models: list[str] = []
    for item in data if isinstance(data, list) else []:
        if isinstance(item, str):
            models.append(item.strip())
        elif isinstance(item, dict) and isinstance(item.get("id"), str):
            models.append(item["id"].strip())
    return sorted({model for model in models if model}), None


class LlamaClient:
    """Client minimal pour POST /v1/chat/completions (API compatible OpenAI).

    `model` permet de choisir un modèle du serveur ; par défaut celui de la
    variable d'environnement LLAMA_MODEL. Le champ est public : le noyau
    (CoreSession) le réaffecte selon le rôle, sans recréer le client.
    """

    def __init__(self, settings: Settings, model: str | None = None) -> None:
        self.settings = settings
        self.model = (model or "").strip() or settings.llama_model
        self.url = f"{settings.llama_base_url}/chat/completions"
        self.headers = settings.llama_headers()

    def chat(self, messages: list[dict[str, str]], temperature: float = 0.3,
             max_tokens: int = 1024) -> str:
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        last_error: Exception | None = None
        for _attempt in range(2):
            try:
                response = httpx.post(self.url, json=payload, headers=self.headers, timeout=300.0)
                response.raise_for_status()
                content = response.json()["choices"][0]["message"].get("content") or ""
                if not content.strip():
                    raise LlmError("Le modèle a renvoyé une réponse vide.")
                return content.strip()
            except httpx.HTTPStatusError as error:
                raise LlmError(
                    f"Réponse HTTP {error.response.status_code} du serveur : "
                    f"{error.response.text[:300]}"
                ) from error
            except httpx.HTTPError as error:
                last_error = error
        raise LlmError(f"Serveur llama.cpp injoignable ({self.url}) : {last_error}")
