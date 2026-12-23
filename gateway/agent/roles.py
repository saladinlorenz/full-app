"""Rôles de modèles (étape 7).

Trois rôles configurables dans `config.yaml` :
  * `planner`    : décomposition / plan ;
  * `executor`   : exécution des tâches et appels d'outils ;
  * `summarizer` : résumés de cycle / compactage.

Chaque rôle a `mode` (`engine` = moteur local via la file de la gateway, ou
`openai` = service compatible OpenAI), `base_url`, `model`, `api_key_env`.
La clé est lue dans l'environnement au moment de l'appel et n'est jamais
renvoyée ni journalisée.

Si `free_providers.yaml` existe, ses fournisseurs sont utilisés **en secours**
quand le rôle principal échoue. Aucune valeur n'est simulée : si tout échoue,
l'erreur réelle est renvoyée.
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import httpx

DEFAULT_ROLES = {
    "planner": {"mode": "engine", "base_url": "", "model": "",
                "api_key_env": "PLANNER_API_KEY", "max_tokens": 900, "temperature": 0.2},
    "executor": {"mode": "engine", "base_url": "", "model": "",
                 "api_key_env": "EXECUTOR_API_KEY", "max_tokens": 700, "temperature": 0.2},
    "summarizer": {"mode": "engine", "base_url": "", "model": "",
                   "api_key_env": "SUMMARIZER_API_KEY", "max_tokens": 500, "temperature": 0.2},
    # Rôles du cerveau à deux niveaux (IntentEngine / PlanEngine). `drafter`
    # sert aux échantillons de brouillon (modèle rapide), `critic`/`judge` au
    # modèle le plus fort, `executor_local` au petit modèle local d'exécution.
    "drafter": {"mode": "engine", "base_url": "", "model": "",
                "api_key_env": "", "max_tokens": 700, "temperature": 0.5},
    "critic": {"mode": "engine", "base_url": "", "model": "",
               "api_key_env": "", "max_tokens": 900, "temperature": 0.1},
    "judge": {"mode": "engine", "base_url": "", "model": "",
              "api_key_env": "", "max_tokens": 700, "temperature": 0.0},
    "executor_local": {"mode": "engine", "base_url": "", "model": "",
                       "api_key_env": "", "max_tokens": 500, "temperature": 0.1},
}


def is_loopback(url: str) -> bool:
    """Vrai si l'URL pointe vers la machine locale (agrégateur local sans clé)."""
    try:
        from urllib.parse import urlparse
        host = (urlparse(str(url or "")).hostname or "").strip().lower()
    except Exception:  # noqa: BLE001
        return False
    return host in ("127.0.0.1", "localhost", "::1", "0.0.0.0")


def _load_yaml(path: Path) -> dict:
    try:
        import yaml
        if path.is_file():
            return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        pass
    return {}


class RoleClient:
    def __init__(
        self,
        config: Optional[dict] = None,
        engine_fn: Optional[Callable[[dict], Awaitable[tuple]]] = None,
        free_providers_path: Path | str = "free_providers.yaml",
        timeout: float = 180.0,
    ) -> None:
        self.config = config or {}
        self.engine_fn = engine_fn
        self.free_providers_path = Path(free_providers_path)
        self.timeout = timeout
        roles = self.config.get("agent_roles") or {}
        self.roles: dict[str, dict] = {}
        for name, defaults in DEFAULT_ROLES.items():
            merged = dict(defaults)
            merged.update({k: v for k, v in (roles.get(name) or {}).items() if v is not None})
            self.roles[name] = merged

    def role(self, name: str) -> dict:
        return dict(self.roles.get(name) or DEFAULT_ROLES.get(name) or DEFAULT_ROLES["executor"])

    def public_roles(self) -> list[dict]:
        out = []
        for name, cfg in self.roles.items():
            out.append({
                "name": name, "mode": cfg.get("mode") or "engine",
                "base_url": cfg.get("base_url") or "",
                "model": cfg.get("model") or "",
                "api_key_env": cfg.get("api_key_env") or "",
                "key_configured": bool(self._cle(str(cfg.get("api_key_env") or ""))),
            })
        return out

    # ------------------------------------------------------- route cloud-first

    def cloud_route(self) -> dict:
        """Configuration explicite de la route cloud (aucune clé en clair).

        La route cloud est volontairement séparée de `agent_roles` : elle sert
        aux appels interactifs (chat) et à la boucle d'agent, tandis que les
        rôles restent utilisables pour des usages spécialisés. Le modèle est
        TOUJOURS épinglé (jamais `auto`) : sinon FreeLLMAPI choisirait le local
        en priorité 1 et le cloud ne serait qu'une façade.
        """
        cfg = self.config.get("agent_llm") or {}
        base_url = str(cfg.get("base_url") or "").strip()
        key_env = str(cfg.get("api_key_env") or "").strip()
        models = cfg.get("cloud_models") or []
        if isinstance(models, str):
            models = [models]
        models = [str(m).strip() for m in models if str(m).strip()]
        if not models:
            model = str(cfg.get("model") or "").strip()
            if model and model.lower() != "auto":
                models = [model]
        return {
            "mode": str(cfg.get("mode") or "engine").strip().lower(),
            "base_url": base_url,
            "key_env": key_env,
            "models": models,
            "timeout": float(cfg.get("timeout_seconds") or self.timeout),
        }

    def _cle(self, key_env: str) -> str:
        """Cle d'API du role : environement puis coffre (via llm_hub.api_key).

        Une seule resolution pour tout le systeme : `gateway/llm_hub.py:api_key`.
        """
        nom = str(key_env or "").strip()
        if not nom:
            return ""
        try:
            from gateway.llm_hub import api_key
        except Exception:  # noqa: BLE001 - import diffé : pas de dépendance dure
            return os.environ.get(nom, "")
        return api_key(nom)

    def chat2api_route(self) -> dict:
        cfg = self.config.get("chat2api") or {}
        return {
            "enabled": bool(cfg.get("enabled")),
            "base_url": str(cfg.get("base_url") or ""),
            "key_env": str(cfg.get("api_key_env") or "CHAT2API_LOCAL_KEY"),
            "model": str(cfg.get("model") or "deepseek-v4-flash"),
        }

    async def _chat2api_attempt(self, payload: dict, errors: list[str]) -> tuple[int, dict, str] | None:
        """Maillon Chat2API du secours cloud (comptes DeepSeek, jamais local)."""
        route = self.chat2api_route()
        if not route["enabled"] or not route["base_url"]:
            return None
        key = self._cle(route["key_env"])
        if not key:
            errors.append("chat2api: clé locale absente (" + route["key_env"]
                          + " : ni variable d'environnement, ni coffre)")
            return None
        st, dt, e = await self._attempt({
            "mode": "openai", "base_url": route["base_url"], "model": route["model"],
            "api_key_env": route["key_env"], "max_tokens": payload.get("max_tokens", 700),
            "temperature": payload.get("temperature", 0.2),
        }, payload)
        if st == 200 and not e and isinstance(dt, dict) and dt.get("choices"):
            dt.setdefault("_provider", "chat2api:" + route["model"])
            return st, dt, e
        errors.append("chat2api: " + (e or str(st)))
        return None

    async def chat2api_ping(self, texte: str = "ping") -> dict:
        """Sonde REELLE du maillon Chat2API (service de `GET /chat2api/test`).

        Une requete courte, authentifiee avec la cle du coffre, sur le modele de
        `config.yaml: chat2api.model`. Ne renvoie jamais un faux OK : si le
        maillon echoue, la raison collectee est retournee telle quelle.
        """
        route = self.chat2api_route()
        erreurs: list[str] = []
        cle = self._cle(route["key_env"])
        t0 = time.time()
        res = await self._chat2api_attempt(
            {"messages": [{"role": "user", "content": texte}],
             "max_tokens": 60, "temperature": 0}, erreurs)
        base = {"base_url": route["base_url"], "modele": route["model"],
                "cle_configured": bool(cle), "secondes": round(time.time() - t0, 2)}
        if res is None:
            return {**base, "ok": False,
                    "erreur": " ; ".join(erreurs) or "maillon chat2api muet"}
        st, dt, _err = res
        recu = ""
        if isinstance(dt, dict):
            try:
                recu = str(dt["choices"][0]["message"]["content"] or "")
            except (KeyError, IndexError, TypeError):
                recu = ""
        return {**base, "ok": bool(recu), "http": st,
                "fournisseur": (dt or {}).get("_provider") or ("chat2api:" + route["model"]),
                "texte": recu[:400]}

    async def chat_cloud_only(self, payload: dict) -> tuple[int, dict, str]:
        """Tente UNIQUEMENT le cloud, sans jamais retomber sur le local.

        L'appelant décide du repli local (afin de garder la priorité/file et le
        contexte exacts). Aucune donnée marquée `_sensitive` ne sort d'ici.
        """
        try:
            from gateway.agent import llm_stats
            llm_stats.bump("cloud")
        except Exception:  # noqa: BLE001 — la mesure ne bloque jamais l'appel
            pass
        if bool(payload.get("_sensitive")):
            return 0, {}, "route cloud refusée : données sensibles (local exigé)"
        route = self.cloud_route()
        if route["mode"] not in ("cloud_first", "openai"):
            return 0, {}, f"route cloud désactivée (mode={route['mode']})"
        if not route["base_url"] or not route["models"]:
            return 0, {}, "route cloud incomplète (base_url ou cloud_models absent)"
        if (route["key_env"] and not self._cle(route["key_env"])
                and not is_loopback(route["base_url"])):
            return 0, {}, f"clé cloud absente : variable {route['key_env']} non définie"

        payload, _refs = self._capture(dict(payload))
        if _refs:
            return 0, {}, "route cloud refusée : secret capturé (local exigé)"
        clean = {k: v for k, v in payload.items() if k != "_model"}
        clean["_cloud_only"] = True
        errors: list[str] = []
        for model in route["models"]:
            cfg = {
                "mode": "openai",
                "base_url": route["base_url"],
                "model": model,
                "api_key_env": route["key_env"],
                "max_tokens": payload.get("max_tokens", 700),
                "temperature": payload.get("temperature", 0.2),
            }
            st, dt, e = await self._attempt(cfg, clean)
            choices = (dt or {}).get("choices") if isinstance(dt, dict) else None
            if st == 200 and not e and choices:
                if isinstance(dt, dict):
                    dt.setdefault("_provider", f"cloud:{model}")
                return 200, dt, ""
            # 404 = modèle absent/disabled : on essaie le suivant sans bruit.
            errors.append(f"{model}: {e or st}")
        # Maillon suivant : Chat2API (processus séparé, comptes navigateur).
        result = await self._chat2api_attempt(payload, errors)
        if result is not None:
            return result
        return 0, {}, "cloud indisponible : " + " ; ".join(errors)

    # ------------------------------------------------------------------ secours

    def free_providers(self) -> list[dict]:
        data = _load_yaml(self.free_providers_path)
        providers = data.get("providers") or data.get("free_providers") or []
        if isinstance(providers, dict):
            providers = [{"name": k, **(v or {})} for k, v in providers.items()]
        return [p for p in providers if isinstance(p, dict) and p.get("enabled", True)]

    # ------------------------------------------------------------------ appel

    async def chat_model(self, model: str, payload: dict) -> tuple[int, dict, str]:
        """Appel d'UN modèle précis sur la route cloud configurée.

        Sert aux rôles du cerveau à deux niveaux (brouillon, plan, critique,
        juge) qui imposent chacun leur modèle : la clé, la capture de secrets
        et le transport restent ceux de `RoleClient` (aucune duplication).
        """
        route = self.cloud_route()
        cfg = {
            "mode": "openai",
            "base_url": route["base_url"],
            "model": str(model or ""),
            "api_key_env": route["key_env"],
            "max_tokens": payload.get("max_tokens", 700),
            "temperature": payload.get("temperature", 0.2),
        }
        return await self._attempt(cfg, payload)

    @staticmethod
    def _capture(payload: dict) -> tuple[dict, list]:
        from gateway.agent import vault as secret_vault
        out = dict(payload or {})
        if isinstance(out.get("messages"), list):
            out["messages"], refs = secret_vault.capture_messages(
                out["messages"], origin="role")
            if refs:
                out["_sensitive"] = True
            return out, refs
        return out, []

    async def chat(self, role: str, payload: dict) -> tuple[int, dict, str]:
        payload, _refs = self._capture(dict(payload))
        cfg = self.role(role)
        routing = (self.config.get("agent_routing") or {})
        # ── Règle 1 (CODE, pas prompt) : données sensibles JAMAIS externes ──
        # Payload marqué _sensitive (données de mission par défaut) : forcé sur
        # le moteur local ; si le local échoue, on retourne l'erreur — aucun
        # secours externe n'est essayé, même si le rôle est « openai ».
        sensitive = bool(payload.get("_sensitive"))
        if sensitive:
            if self.engine_fn is None:
                return 0, {}, ("données sensibles : routage local exigé mais "
                               "aucun moteur branché — on ne peut pas sortir la donnée")
            st, dt, e = await self._attempt({"mode": "engine"}, payload)
            if st != 200:
                # dt peut être None quand le moteur est injoignable (la file
                # renvoie (None, None, err)) : on ne doit jamais lever un
                # TypeError qui masquerait la vraie cause (prouvé en mission :
                # "TypeError: 'NoneType' object does not support item assignment").
                if not isinstance(dt, dict):
                    dt = {}
                dt["_note"] = ("échec local sur donnée sensible : aucun secours "
                               "externe autorisé (règle confidentiality)")
            return st, dt, e
        # ── Règle 2 : tâche commerciale exclut les routes sans feu vert ToS ──
        if bool(payload.get("_commercial")):
            allowed = [str(m).lower() for m in (routing.get("commercial_models") or [])]
            model = str(cfg.get("model") or "").lower()
            if model in ("", "auto") or (allowed and not any(a in model for a in allowed)):
                # goupille explicite sur un modèle déclaré commercial-ok par la config
                pinned = routing.get("commercial_pin") or "gemini-3.5-flash-lite"
                if pinned not in allowed and allowed:
                    pinned = allowed[0]
                payload = {**payload, "_model": pinned}
                cfg = {**cfg, "model": ""}
        errors: list[str] = []
        status, data, err = await self._attempt(cfg, payload)
        if status == 200 and not err:
            return status, data, err
        errors.append(f"{role}: {err or status}")
        # Secours 1 : Chat2API (comptes réels, processus séparé), puis free_providers.
        result = await self._chat2api_attempt(payload, errors)
        if result is not None:
            return result
        # Secours : free_providers.yaml, uniquement si le rôle principal échoue.
        # Règle 2 bis : un fournisseur de secours doit déclarer commercial_ok
        # pour les tâches commerciales ; sinon il est sauté (pas de scraping
        # keyless pour du contenu destiné à la vente).
        for provider in self.free_providers():
            if bool(payload.get("_commercial")) and not provider.get("commercial_ok", False):
                errors.append(f"{provider.get('name')}: sauté (non commercial_ok)")
                continue
            pcfg = {
                "mode": "openai",
                "base_url": str(provider.get("base_url") or ""),
                "model": str(provider.get("model") or ""),
                "api_key_env": str(provider.get("api_key_env") or ""),
                "max_tokens": cfg.get("max_tokens", 700),
                "temperature": cfg.get("temperature", 0.2),
            }
            st, dt, e = await self._attempt(pcfg, payload)
            if st == 200 and not e:
                if isinstance(dt, dict):
                    dt.setdefault("_provider", provider.get("name") or pcfg["base_url"])
                return st, dt, e
            errors.append(f"{provider.get('name') or 'secours'}: {e or st}")
        return 0, {}, " ; ".join(errors) or "aucun modèle disponible"

    async def _attempt(self, cfg: dict, payload: dict) -> tuple[int, dict, str]:
        payload, _refs = self._capture(dict(payload))
        mode = str(cfg.get("mode") or "engine").lower()
        if mode == "engine":
            if self.engine_fn is None:
                return 0, {}, "mode engine sans moteur branché"
            return await self.engine_fn(payload)
        if mode != "openai":
            return 0, {}, f"mode de rôle inconnu : {mode}"
        base_url = str(cfg.get("base_url") or "").strip()
        if not base_url:
            return 0, {}, f"base_url absente pour le rôle ({cfg.get('model') or '?'})"
        key_env = str(cfg.get("api_key_env") or "")
        key = self._cle(key_env) if key_env else ""
        # Un agrégateur LOCAL (FreeLLMAPI :3001, proxy sur la machine) n'exige
        # aucune clé : exiger `key_env` ici bloquait toute la chaîne cloud alors
        # que le service répond 200 sans authentification (mesuré 2026-11-29).
        # On tente donc l'appel sans clé ; un 401/403 reste une erreur explicite.
        if key_env and not key and not is_loopback(base_url):
            return 0, {}, (f"clé absente : {key_env} n'est ni une variable "
                           f"d'environnement ni un secret du coffre")
        url = base_url.rstrip("/")
        if not url.endswith("/chat/completions"):
            url = url + "/chat/completions"
        body = {
            # _model = goupille explicite posée par l'escalader/routage
            # commercial ; elle prime sur « auto » du rôle.
            "model": payload.get("_model") or cfg.get("model") or payload.get("model") or "local",
            "messages": payload.get("messages") or [],
            "temperature": payload.get("temperature", cfg.get("temperature", 0.2)),
            "max_tokens": payload.get("max_tokens", cfg.get("max_tokens", 700)),
            "stream": False,
        }
        if payload.get("tools"):
            body["tools"] = payload["tools"]
        if payload.get("response_format"):
            body["response_format"] = payload["response_format"]
        headers = {"Content-Type": "application/json"}
        cloud_proxy = bool(payload.get("_cloud_only")) and is_loopback(base_url)
        if cloud_proxy:
            headers["X-Cloud-Only"] = "1"
        if key:
            headers["Authorization"] = f"Bearer {key}"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                if cloud_proxy:
                    from urllib.parse import urlsplit
                    parsed = urlsplit(base_url)
                    health = await client.get(f"{parsed.scheme}://{parsed.netloc}/livez")
                    if health.status_code != 200 or health.json().get("cloud_only") is not True:
                        return 503, {}, "Le proxy cloud ne garantit pas l'exclusion du moteur local."
                resp = await client.post(url, json=body, headers=headers)
            try:
                data = resp.json()
            except Exception:
                data = {"raw": resp.text[:1000]}
            if resp.status_code != 200:
                if resp.status_code in (401, 403) and key_env and not key:
                    return resp.status_code, data, (
                        f"HTTP {resp.status_code} : authentification refusée, "
                        f"clé absente ({key_env} ni variable ni coffre)")
                return resp.status_code, data, f"HTTP {resp.status_code}"
            if isinstance(data, dict) and resp.headers.get("X-Routed-Via"):
                data["_provider"] = resp.headers["X-Routed-Via"]
            return 200, data, ""
        except httpx.HTTPError as exc:
            return 0, {}, f"{type(exc).__name__}: {exc}"
