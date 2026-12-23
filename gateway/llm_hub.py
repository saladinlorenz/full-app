# -*- coding: utf-8 -*-
"""llm_hub — point unique de gestion des routes LLM (Phase A du plan).

TOUTE la décision de route vit ici. `gateway.server` délègue (façades
conservées : `_llm_json`, `_agent_model_check`, `LLM_SWITCHES`,
`_LLM_ROUTE_STATE`, `/llm/switches`), les outils lisent les clés via
`api_key()`, la ladder lit ses paliers via `tiers()`.

Responsabilités :
  * interrupteurs local/cloud persistés (llm_switches.json) ;
  * ordre d'essai et règles de routage par action (llm_routes.json, Phase B/C) ;
  * état de routage observable (`state` → /roles, /llm/switches) ;
  * garde-fous des modèles locaux interdits (`local_guard`) ;
  * PLAN de route : une seule fonction choisit (`plan`) ;
  * exécution du plan avec repli honnête (`call`) ;
  * disponibilité de l'agent (`readiness`) et sondes réelles (`probe`) ;
  * clés d'API (`api_key`) et paliers d'escalade (`tiers`).

Contrats inviolables (code, pas prompt) :
  * `_sensitive` → TOUJOURS local ; local éteint → 503 `route_disabled` ;
  * route coupée → 503 `route_disabled` : ni appel contourné, ni repli
    silencieux, ni retry (le marqueur fait sauter les rejeux) ;
  * aucune valeur simulée : l'erreur réelle part toujours vers le client.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

import httpx

# (status, data, err) — contrat identique à _llm_json / _engine_json.
Result = Tuple[int, Any, str]

ROUTES = ("cloud", "local")
ACTION_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


def _loopback(url: str) -> bool:
    """Vrai si l'URL pointe vers la machine locale (service sans clé d'API)."""
    try:
        from urllib.parse import urlparse
        host = (urlparse(str(url or "")).hostname or "").strip().lower()
    except Exception:  # noqa: BLE001
        return False
    return host in ("127.0.0.1", "localhost", "::1", "0.0.0.0")


def api_key(name: str) -> str:
    """Résolution UNIQUE des clés d'API (lue à chaque usage, jamais en clair).

    Ordre : variable d'environnement, puis **coffre DPAPI** (`agent/vault.py`).
    Depuis la Phase 3, les clés ne sont plus écrites dans `.env` : sans ce repli,
    le maillon Chat2API de l'agent répondait « clé locale absente » alors que la
    clé `chat2api-local-key` existe dans le coffre (mesuré 2026-11-28).
    Convention de nom : `CHAT2API_LOCAL_KEY` -> secret `chat2api-local-key`.

    La valeur ne quitte jamais le processus : seuls `key_configured`
    (booléen) sont exposés par les endpoints.
    """
    valeur = os.environ.get(str(name or ""), "")
    if valeur:
        return valeur
    secret = str(name or "").strip().lower().replace("_", "-")
    if not secret:
        return ""
    try:
        from gateway.agent import vault as _vault
        return _vault.resolve(secret) or ""
    except Exception:  # noqa: BLE001 - secret absent ou coffre illisible
        return ""


class LLMHub:
    """Source de vérité des routes LLM (local = moteur :8900, cloud = FreeLLMAPI)."""

    def __init__(self, cfg: Optional[dict], *, switches_path: Path | str,
                 routes_path: Path | str = "", engine_url: str,
                 pc_url: str = "") -> None:
        self.cfg = cfg or {}
        self.switches_path = Path(switches_path)
        self.routes_path = (Path(routes_path) if routes_path
                            else self.switches_path.with_name("llm_routes.json"))
        self.engine_url = str(engine_url or "").rstrip("/")
        self.pc_url = str(pc_url or "").rstrip("/")

        # État partagé (mêmes objets que les façades de gateway.server).
        self.switches: Dict[str, Any] = {"local": True, "cloud": True, "updated_at": 0.0}
        self.state: Dict[str, Any] = {
            "mode": "", "cloud_ok": 0, "local_fallback": 0, "sensitive_local": 0,
            "last_route": "", "last_error": "",
        }
        self._guard: Dict[str, Any] = {"ts": 0.0, "allowed": True, "model": "", "reason": ""}
        self._probe_cache: Dict[str, Any] = {"ts": 0.0, "data": {}}

        # Transports injectés par gateway.server (aucun import circulaire).
        self._engine_fn: Optional[Callable[..., Awaitable[Result]]] = None
        self._cloud_fn: Optional[Callable[[dict], Awaitable[Result]]] = None
        self._cloud_route_fn: Optional[Callable[[], dict]] = None

        # Phases B/C : ordre d'essai + routage par action (persistés).
        self._order: list[str] = []
        self._action_routes: Dict[str, Dict[str, Any]] = {}
        self.load_switches()
        self.load_routes()

    # ------------------------------------------------------------- branchement
    def bind(self, *, engine_fn: Optional[Callable[..., Awaitable[Result]]] = None,
             cloud_fn: Optional[Callable[[dict], Awaitable[Result]]] = None,
             cloud_route_fn: Optional[Callable[[], dict]] = None) -> None:
        """Branche les transports (appelé par gateway.server après création)."""
        if engine_fn is not None:
            self._engine_fn = engine_fn
        if cloud_fn is not None:
            self._cloud_fn = cloud_fn
        if cloud_route_fn is not None:
            self._cloud_route_fn = cloud_route_fn

    # ------------------------------------------------------------ interrupteurs
    def load_switches(self) -> None:
        """Restaure les interrupteurs ; fichier absent/corrompu = tout allumé."""
        try:
            data = json.loads(self.switches_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self.switches["local"] = bool(data.get("local", True))
                self.switches["cloud"] = bool(data.get("cloud", True))
                self.switches["updated_at"] = float(data.get("updated_at") or 0.0)
        except (OSError, ValueError):
            pass

    def save_switches(self) -> None:
        try:
            self.switches_path.parent.mkdir(parents=True, exist_ok=True)
            self.switches_path.write_text(
                json.dumps({k: self.switches[k] for k in ("local", "cloud", "updated_at")},
                           ensure_ascii=False, indent=2),
                encoding="utf-8")
        except OSError as exc:
            print(f"[switches] sauvegarde impossible : {exc}", flush=True)

    def set_switches(self, **flags: bool) -> None:
        """Écrit les interrupteurs (booléens uniquement) et invalide le garde.

        ValueError = refus explicite (l'endpoint répond 400, rien n'est écrit).
        """
        for key, value in flags.items():
            if key not in ROUTES:
                raise ValueError(f"interrupteur inconnu : {key}")
            if not isinstance(value, bool):
                raise ValueError(f"'{key}' doit être un booléen")
            self.switches[key] = value
        self.switches["updated_at"] = time.time()
        self.save_switches()
        # Un local ré-allumé doit être réévalué sur son état réel, pas sur la
        # décision prise quand il était éteint.
        self.invalidate_guard()

    def invalidate_guard(self) -> None:
        """Oublie la décision du garde-modèle (prochaine lecture = /props réel)."""
        self._guard["ts"] = 0.0

    def switches_api(self) -> Dict[str, Any]:
        """Payload GET /llm/switches (aucune clé en clair, juste key_configured)."""
        route = self._cloud_route_fn() if self._cloud_route_fn else {}
        key_env = str(route.get("key_env") or "")
        key_ok = ((not key_env) or bool(api_key(key_env))
                  or _loopback(route.get("base_url") or ""))
        cloud_cfg_ok = (str(route.get("mode") or "") in ("cloud_first", "openai")
                        and bool(route.get("models")) and key_ok)
        return {"local": bool(self.switches.get("local", True)),
                "cloud": bool(self.switches.get("cloud", True)),
                "cloud_configured": cloud_cfg_ok,
                "updated_at": float(self.switches.get("updated_at") or 0.0),
                "routing_state": dict(self.state)}

    # ------------------------------------- ordre d'essai + routage par action
    def load_routes(self) -> None:
        """Charge ordre + règles d'action : config.yaml en seed, JSON en vérité."""
        agent_llm = self.cfg.get("agent_llm") or {}
        raw_order = agent_llm.get("order")
        self._order = self._clean_order(raw_order) or []
        routes_cfg = (self.cfg.get("llm") or {}).get("action_routes") or {}
        self._action_routes = self._clean_action_routes(routes_cfg) if isinstance(routes_cfg, dict) else {}
        try:
            data = json.loads(self.routes_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                order = self._clean_order(data.get("order"))
                if order:
                    self._order = order
                table = data.get("action_routes")
                if isinstance(table, dict):
                    self._action_routes = self._clean_action_routes(table)
        except (OSError, ValueError):
            pass

    def save_routes(self) -> None:
        try:
            self.routes_path.parent.mkdir(parents=True, exist_ok=True)
            self.routes_path.write_text(
                json.dumps({"order": self._order, "action_routes": self._action_routes,
                            "updated_at": time.time()},
                           ensure_ascii=False, indent=2),
                encoding="utf-8")
        except OSError as exc:
            print(f"[llm-routes] sauvegarde impossible : {exc}", flush=True)

    @staticmethod
    def _clean_order(raw: Any) -> list[str]:
        if not isinstance(raw, (list, tuple)) or len(raw) != 2:
            return []
        items = [str(x).strip().lower() for x in raw]
        if all(x in ROUTES for x in items) and len(set(items)) == 2:
            return items
        return []

    @staticmethod
    def _clean_action_routes(raw: Any) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        if not isinstance(raw, dict):
            return out
        for action, rule in raw.items():
            action = str(action).strip().lower()
            if not ACTION_NAME_RE.match(action) or not isinstance(rule, dict):
                continue
            route = str(rule.get("route") or "auto").lower()
            if route not in ("auto",) + ROUTES:
                continue
            model = str(rule.get("model") or "").strip()
            out[action] = {"route": route, **({"model": model} if model else {})}
        return out

    def set_order(self, order: Any) -> list[str]:
        """Phase B : permutation de l'ordre d'essai (2 routes distinctes)."""
        clean = self._clean_order(order)
        if not clean:
            raise ValueError("order doit être une liste de 2 entrées distinctes "
                             "parmi \"cloud\" et \"local\"")
        self._order = clean
        self.save_routes()
        return list(clean)

    def set_action_routes(self, table: Any) -> Dict[str, Dict[str, Any]]:
        """Phase C : table « quelle action → quelle route » (validation stricte)."""
        if not isinstance(table, dict):
            raise ValueError("action_routes doit être un objet {action: règle}")
        clean = self._clean_action_routes(table)
        if len(clean) != len(table):
            bad = [str(k) for k in table
                   if not isinstance(table.get(k), dict)
                   or str(k).strip().lower() not in clean]
            msg = (f"règle(s) invalide(s) : {', '.join(bad[:5])}" if bad
                   else "règles invalides")
            raise ValueError(msg)
        # Verrou : une action déclarée sensible ne peut jamais être poussée
        # vers le cloud par la table (le runtime force aussi _sensitive → local).
        sensitive = {str(a).strip().lower()
                     for a in ((self.cfg.get("agent_routing") or {}).get("sensitive_actions") or [])}
        for action, rule in clean.items():
            if action in sensitive and rule.get("route") == "cloud":
                raise ValueError(f"action « {action} » déclarée sensible : route cloud interdite")
        self._action_routes = clean
        self.save_routes()
        return dict(clean)

    def routes_api(self) -> Dict[str, Any]:
        """Payload public : ordre courant + table d'actions (pour le portail)."""
        return {"order": self.order(), "action_routes": dict(self._action_routes)}

    def order(self, mode: str = "") -> list[str]:
        """Ordre d'essai des routes (Phase B — permutation).

        `agent_llm.order` (ou llm_routes.json) prime s'il est valide ; sinon
        l'ordre dérive de `mode` : cloud_first/openai → cloud puis local ;
        engine → local seul (le cloud n'est JAMAIS tenté en mode engine :
        comportement historique conservé).
        """
        if not mode:
            mode = str((self.cfg.get("agent_llm") or {}).get("mode")
                       or "engine").strip().lower()
        if mode not in ("cloud_first", "openai"):
            return ["local"]
        return list(self._order) if self._order else ["cloud", "local"]

    def _action_rule(self, action: str) -> Dict[str, Any]:
        rule = self._action_routes.get(str(action or "").strip().lower())
        return dict(rule) if isinstance(rule, dict) else {}

    # ------------------------------------------------------------------ plan
    def plan(self, payload: dict, mode: str = "", action: str = "") -> Dict[str, Any]:
        """UNE seule fonction choisit la route (Phase A + B + C).

        Retourne {"first": "cloud"|"local"|None, "fallback": ...|None,
                  "label": <valeur pour routing_state.last_route>,
                  "reason": str, "blocked": {"status","reason","body"}?}.

        Règles, dans l'ordre :
          1. les deux interrupteurs éteints → bloqué (aucune requête possible) ;
          2. `_sensitive` → local exclusif (cloud interdit par contrat) ;
          3. règle d'action explicite → route imposée SANS repli ;
          4. sinon ordre global : première route allumée + repli éventuel.
        Une route éteinte n'est jamais appelée ni contournée.
        """
        cloud_on = bool(self.switches.get("cloud", True))
        local_on = bool(self.switches.get("local", True))
        mode = mode or str((self.cfg.get("agent_llm") or {}).get("mode")
                           or "engine").strip().lower()

        def blocked(reason: str, message: str) -> Dict[str, Any]:
            return {"first": None, "fallback": None, "label": "", "reason": reason,
                    "blocked": {"status": 503, "reason": reason,
                                "body": {"error": message, "type": "route_disabled"}}}

        # 1) Les deux routes coupées = aucune requête LLM possible.
        if not cloud_on and not local_on:
            return blocked("off:both", "routes local et cloud désactivées (portail)")

        # 2) Données sensibles : local exigé, cloud interdit par contrat.
        if bool(payload.get("_sensitive")):
            if not local_on:
                return blocked("blocked:local-off",
                               "route locale désactivée : traitement local exigé "
                               "pour les données sensibles")
            return {"first": "local", "fallback": None,
                    "label": "local:sensitive", "reason": "sensitive"}

        order = self.order(mode)

        # 3) Règle d'action explicite (Phase C) : route imposée, sans repli —
        #    un repli non demandé serait une surprise, un repli bloqué un mensonge.
        rule = self._action_rule(action)
        want = str(rule.get("route") or "auto").lower()
        if want in ROUTES:
            if want == "local" and not local_on:
                return blocked("blocked:local-off",
                               f"route locale demandée pour « {action} » mais désactivée")
            if want == "cloud" and not cloud_on:
                return blocked("blocked:cloud-off",
                               f"route cloud demandée pour « {action} » mais désactivée")
            return {"first": want, "fallback": None,
                    "label": f"{want}:action", "reason": f"action:{action}",
                    "action_rule": rule}

        # 4) Ordre global : première route encore allumée, puis repli éventuel.
        first = next((r for r in order
                      if (cloud_on if r == "cloud" else local_on)), None)
        if first is None:
            # Unique cas : mode engine (order=["local"]) avec local éteint.
            # Le cloud n'est pas une option dans ce mode — aucun contournement.
            return blocked("blocked:local-off",
                           "route locale désactivée et route cloud inactive pour ce mode")
        fallback = next((r for r in order if r != first
                         and (cloud_on if r == "cloud" else local_on)), None)
        if len(order) < 2:
            fallback = None  # mode engine : jamais de repli cloud
        if first == "local":
            if not cloud_on:
                label = "local:switch"
            elif len(order) == 1:
                label = "local:mode"
            else:
                label = "local:order"
        else:
            label = "cloud:order"
        return {"first": first, "fallback": fallback, "label": label,
                "reason": f"order:{'>'.join(order)}"}

    # ------------------------------------------------------------ garde local
    async def local_guard(self) -> Tuple[bool, str]:
        """Refuse les petits modèles explicitement bannis comme repli local.

        Le moteur peut encore tourner avec un ancien GGUF après une mise à
        jour de config : on lit /props et on bloque le routage plutôt que
        d'utiliser silencieusement Qwen 0.6B ou Gemma 1B. Cache 30 s.
        """
        now = time.time()
        if now - float(self._guard.get("ts") or 0) < 30:
            return (bool(self._guard.get("allowed")),
                    str(self._guard.get("reason") or ""))
        cfg = self.cfg.get("agent_llm") or {}
        forbidden = [str(x).lower() for x in (cfg.get("forbidden_local_models") or [])
                     if str(x).strip()]
        try:
            async with httpx.AsyncClient(timeout=3) as client:
                resp = await client.get(f"{self.engine_url}/props")
            props = resp.json() if resp.status_code == 200 else {}
            path = str((props or {}).get("model_path") or "")
        except Exception:  # noqa: BLE001 — moteur muet : on laisse l'appel local
            # échouer avec son erreur réelle plutôt que d'inventer un modèle.
            return True, ""
        low = path.replace("\\", "/").lower()
        bad = next((f for f in forbidden if f in low), "")
        allowed = not bool(bad)
        reason = f"modèle local interdit chargé : {path}" if bad else ""
        self._guard.update({"ts": now, "allowed": allowed, "model": path,
                            "reason": reason})
        return allowed, reason

    # ------------------------------------------------------------ transports
    async def _engine(self, payload: dict, priority: int, app_name: str) -> Result:
        if self._engine_fn is None:
            return (503, {"error": "hub LLM non branché (moteur local absent)",
                          "type": "route_disabled"},
                    "hub non branché : moteur local")
        return await self._engine_fn(payload, priority, app_name)

    async def _cloud(self, payload: dict) -> Result:
        if self._cloud_fn is None:
            return 0, {}, "route cloud non branchée (hub non configuré)"
        return await self._cloud_fn(payload)

    # ------------------------------------------------------------- exécution
    async def call(self, payload: Dict[str, Any], priority: int,
                   app_name: str) -> Result:
        """Exécute le plan de route (remplace `_llm_json` de la gateway).

        Cloud tenté selon l'ordre, repli local uniquement si le plan le
        prévoit et si la route locale est allumée. `_sensitive` ne sort
        jamais. Une route coupée rend 503 `route_disabled` (pas de rejeu).
        """
        cfg = self.cfg.get("agent_llm") or {}
        mode = str(cfg.get("mode") or "engine").strip().lower()
        self.state["mode"] = mode
        cloud_on = bool(self.switches.get("cloud", True))
        local_on = bool(self.switches.get("local", True))
        self.state["switches"] = {"local": local_on, "cloud": cloud_on}

        sensitive = bool(payload.get("_sensitive"))
        if sensitive:
            self.state["sensitive_local"] += 1
            self.state["last_route"] = "local:sensitive"

        # L'action sémantique (X-Action) prime ; le nom d'app reste le repli
        # historique pour les clients qui n'envoient que X-App-Name.
        action = str(payload.get("_action") or app_name or "").strip().lower()
        plan = self.plan(payload, mode, action)
        if plan.get("blocked"):
            blk = plan["blocked"]
            if blk["reason"] == "off:both":
                self.state["last_route"] = "off:both"
                self.state["last_error"] = "routes local ET cloud désactivées"
            else:
                self.state["last_route"] = str(blk["reason"])
                self.state["last_error"] = str(blk["body"].get("error") or "")
            return (int(blk["status"]), dict(blk["body"]), str(blk["reason"]))

        self.state["last_route"] = str(plan.get("label") or self.state["last_route"])

        if plan["first"] == "local":
            allowed, why = await self.local_guard()
            if not allowed:
                # Garde déclenché : erreur du garde elle-même, sans changement
                # de route (identique à l'historique `_llm_json`).
                return 503, {"error": why}, why
            st, dt, e = await self._engine(payload, priority, app_name)
            # Phase B : local d'abord → repli cloud si le plan le prévoit.
            if e and plan.get("fallback") == "cloud" and not sensitive:
                self.state["last_error"] = str(e)[:300]
                cst, cdt, ce = await self._cloud(payload)
                if (cst == 200 and not ce and isinstance(cdt, dict)
                        and cdt.get("choices")):
                    self.state["cloud_ok"] += 1
                    self.state["last_route"] = str(cdt.get("_provider") or "cloud")
                    self.state["last_error"] = ""
                    return cst, cdt, ce
                # Les deux causes sont conservées (jamais de faux succès).
                self.state["last_error"] = (
                    f"{str(e)[:150]} | cloud: {str(ce or cst)[:150]}")[:300]
            return st, dt, e

        # première route = cloud
        status, data, err = await self._cloud(payload)
        if (status == 200 and not err and isinstance(data, dict)
                and data.get("choices")):
            self.state["cloud_ok"] += 1
            self.state["last_route"] = str(data.get("_provider") or "cloud")
            self.state["last_error"] = ""
            return status, data, err

        # Cloud en échec : on conserve la cause réelle.
        self.state["last_error"] = str(err or f"cloud HTTP {status}")[:300]
        if plan.get("fallback") != "local":
            if not local_on:
                # Pas de repli car la route locale est coupée : erreur fidèle
                # qui garde les DEUX causes (échec cloud + local éteint).
                self.state["last_route"] = "blocked:local-off"
                return (503, {"error": f"route cloud indisponible et route "
                                       f"locale désactivée : {str(err or status)[:200]}",
                              "type": "route_disabled"},
                        f"cloud: {str(err or status)[:200]} | route locale désactivée")
            # Règle d'action « cloud » : échec réel du cloud, aucun repli
            # silencieux (l'utilisateur a choisi cette route).
            self.state["last_route"] = "blocked:cloud-action"
            return (502, {"error": f"route cloud requise pour « {action} » "
                                   f"indisponible : {str(err or status)[:200]}",
                          "type": "cloud_error"},
                    f"cloud: {str(err or status)[:200]}")

        self.state["local_fallback"] += 1
        allowed, why = await self.local_guard()
        if not allowed:
            self.state["last_route"] = "blocked:forbidden-local"
            return 503, {"error": why}, f"{why} | cloud: {str(err or status)[:200]}"
        st, dt, e = await self._engine(payload, priority, app_name)
        self.state["last_route"] = "local:fallback"
        if e and err:
            # On garde les deux causes : le client sait que le cloud a échoué
            # ET pourquoi le local n'a pas pu prendre le relais.
            e = f"{e} | cloud: {err[:200]}"
        return st, dt, e

    # ----------------------------------------------------------- disponibilité
    async def _engine_alive(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=5) as c:
                r = await c.get(f"{self.engine_url}/props")
            return r.status_code == 200
        except httpx.HTTPError:
            return False

    async def readiness(self) -> Dict[str, Any]:
        """Vérifie qu'au moins une route est RÉELLEMENT disponible (Phase A).

        On ne fait pas confiance à pc_app seul : après la mort du moteur, son
        /api/status peut encore dire ready. On sonde donc le moteur lui-même,
        puis la route cloud, puis on demande le chargement du modèle par défaut.
        Une route coupée n'est jamais réveillée en douce.
        """
        local_on = bool(self.switches.get("local", True))
        cloud_on = bool(self.switches.get("cloud", True))

        if not local_on and not cloud_on:
            return {"ready": False,
                    "message": "routes local et cloud désactivées "
                               "(interrupteurs de route du portail)"}

        if local_on and await self._engine_alive():
            return {"ready": True}

        # Cloud-first : le moteur local n'est PAS requis si la route cloud est
        # configurée et joignable (sinon l'agent refuserait de démarrer alors
        # que le cloud est précisément la cible principale).
        if cloud_on and self._cloud_route_fn is not None:
            try:
                route = self._cloud_route_fn()
                mode = str(route.get("mode") or "")
                key_env = str(route.get("key_env") or "")
                key_ok = ((not key_env) or bool(api_key(key_env))
                          or _loopback(route.get("base_url") or ""))
                if mode in ("cloud_first", "openai") and route.get("models") and key_ok:
                    base = str(route.get("base_url") or "").rstrip("/")
                    live = (base[:-3] if base.endswith("/v1") else base) + "/livez"
                    async with httpx.AsyncClient(timeout=4) as c:
                        probe = await c.get(live)
                    if probe.status_code == 200:
                        return {"ready": True, "cloud": True, "local": False,
                                "model": route["models"][0]}
            except Exception:  # noqa: BLE001 — cloud injoignable → on continue
                pass

        if not local_on:
            return {"ready": False,
                    "message": "route locale désactivée et route cloud "
                               "injoignable : aucune route LLM disponible"}

        if not self.pc_url:
            return {"ready": False,
                    "message": "aucun modèle chargé : URL pc_app inconnue"}

        # Moteur muet : on demande à pc_app de charger le modèle par défaut.
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                cfg_resp = await c.get(f"{self.pc_url}/api/config")
            default = (str((cfg_resp.json() or {}).get("default_model") or "")
                       if cfg_resp.status_code == 200 else "")
            if not default:
                return {"ready": False,
                        "message": "aucun modèle chargé : moteur injoignable et "
                                   "aucun modèle par défaut configuré"}
            async with httpx.AsyncClient(timeout=320) as c:
                loaded = await c.post(f"{self.pc_url}/api/load",
                                      json={"model": default})
            if loaded.status_code != 200:
                return {"ready": False,
                        "message": f"aucun modèle chargé : le chargement de "
                                   f"'{default}' a échoué (HTTP {loaded.status_code})"}
        except httpx.HTTPError as exc:
            return {"ready": False,
                    "message": f"aucun modèle chargé : pc_app injoignable "
                               f"({type(exc).__name__})"}

        if await self._engine_alive():
            return {"ready": True, "loaded": True, "model": default}
        return {"ready": False,
                "message": f"aucun modèle chargé : '{default}' annoncé chargé "
                           f"mais le moteur ne répond pas sur {self.engine_url}"}

    async def probe(self, ttl: float = 15.0) -> Dict[str, Any]:
        """Sonde RÉELLE des deux routes (cache 15 s), pour le portail.

        N'écrit aucune décision : c'est de l'observation, pas du routage.
        """
        now = time.time()
        if now - float(self._probe_cache.get("ts") or 0) < ttl:
            return dict(self._probe_cache.get("data") or {})

        local_on = bool(self.switches.get("local", True))
        cloud_on = bool(self.switches.get("cloud", True))
        engine_up = await self._engine_alive()

        route = self._cloud_route_fn() if self._cloud_route_fn else {}
        key_env = str(route.get("key_env") or "")
        key_ok = ((not key_env) or bool(api_key(key_env))
                  or _loopback(route.get("base_url") or ""))
        base = str(route.get("base_url") or "").rstrip("/")
        live = (base[:-3] if base.endswith("/v1") else base) + "/livez" if base else ""
        cloud_up = False
        if cloud_on and live:
            try:
                async with httpx.AsyncClient(timeout=4) as c:
                    r = await c.get(live)
                cloud_up = r.status_code == 200
            except httpx.HTTPError:
                cloud_up = False

        model = ""
        if engine_up:
            try:
                async with httpx.AsyncClient(timeout=3) as c:
                    r = await c.get(f"{self.engine_url}/props")
                props = r.json() if r.status_code == 200 else {}
                model = Path(str((props or {}).get("model_path") or "")).name
            except Exception:  # noqa: BLE001
                model = ""

        data = {
            "local": {"switch": local_on, "alive": engine_up, "model": model,
                      "url": self.engine_url},
            "cloud": {"switch": cloud_on, "alive": cloud_up,
                      "key_configured": key_ok,
                      "models": list(route.get("models") or []),
                      "configured": (str(route.get("mode") or "") in ("cloud_first", "openai")
                                     and bool(route.get("models")) and key_ok)},
            "ts": now,
        }
        self._probe_cache = {"ts": now, "data": data}
        return dict(data)

    # ------------------------------------------------------------------ divers
    def key(self, name: str) -> str:
        """Résolution des clés d'API (même point d'entrée que api_key())."""
        return api_key(name)

    def tiers(self) -> list[Dict[str, Any]]:
        """Paliers d'escalade : config `agent_llm.tiers` d'abord, sinon défauts.

        Le code codé en dur (ladder.DEFAULT_TIERS) n'est plus qu'un secours :
        la source de vérité est la configuration.
        """
        raw = (self.cfg.get("agent_llm") or {}).get("tiers")
        out: list[Dict[str, Any]] = []
        if isinstance(raw, list):
            for t in raw:
                if isinstance(t, dict) and str(t.get("name") or "").strip():
                    out.append({"name": str(t["name"]),
                                "model": (str(t["model"]) if t.get("model") else None),
                                "note": str(t.get("note") or "")})
        if out:
            return out
        from gateway.agent.ladder import DEFAULT_TIERS  # import tardu (pas de cycle)
        return [dict(t) for t in DEFAULT_TIERS]
