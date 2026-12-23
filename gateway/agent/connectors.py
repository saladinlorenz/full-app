"""Connecteurs sûrs vers l'extérieur (étape 5) — cadre générique.

Règles appliquées par le code :
  * un connecteur est déclaré dans `config.yaml` : type, liste blanche
    (commandes SSH / domaines+chemins HTTP), risque par action, sauvegarde,
    mode dry-run, secrets par **nom de variable d'environnement** ;
  * SSH : seules les commandes qui correspondent à la liste blanche sont
    exécutées ; les opérateurs shell de chaînage sont refusés ; la clé est lue
    dans l'environnement au moment de l'appel et n'est **jamais** renvoyée,
    journalisée ni écrite en mémoire ;
  * HTTP : domaines/méthodes/chemins limités ; les secrets sont masqués dans
    l'audit et les retours ;
  * aucun connecteur de paiement : le type `payment` est refusé, une action
    `money` va toujours en approbation et n'est jamais exécutée ;
  * écriture = sauvegarde préalable obligatoire ; sans sauvegarde configurée,
    l'action part en approbation (elle n'est pas exécutée) ;
  * modes Manuel / Semi-auto / Autonome appliqués par le code :
      - read            : autorisé partout ;
      - write_reversible: manuel → à valider ; semi/auto → autorisé après sauvegarde ;
      - irreversible    : à valider (sauf `allow_auto_irreversible: true` + auto) ;
      - money           : toujours à valider, jamais exécuté.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

import httpx

from gateway.agent import store
from gateway.agent.memory import redact

RISKS = ("read", "write_reversible", "irreversible", "money")
_SHELL_META = re.compile(r"[;&|<>`]|\$\(")


def _now_iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


class ConnectorManager:
    def __init__(
        self,
        db_path: Optional[Path | str] = None,
        connectors: Optional[dict | list] = None,
        now_fn: Callable[[], float] = time.time,
        default_mode: str = "semi",
    ) -> None:
        self.db_path = Path(db_path) if db_path else store.default_db_path()
        store.init_schema(self.db_path)
        self.now = now_fn
        self.default_mode = default_mode
        self.connectors: dict[str, dict] = {}
        for name, cfg in self._normalize(connectors or {}).items():
            self._register(name, cfg)

    # ------------------------------------------------------------------ config

    def _normalize(self, connectors: dict | list) -> dict[str, dict]:
        if isinstance(connectors, dict):
            # {name: {type: ...}} ou {type: {name: {...}}}
            if all(isinstance(v, dict) and "type" in v for v in connectors.values()):
                return {str(k): dict(v) for k, v in connectors.items()}
            out: dict[str, dict] = {}
            for group, items in connectors.items():
                if isinstance(items, dict) and "type" not in items:
                    for name, cfg in items.items():
                        if isinstance(cfg, dict):
                            out[str(name)] = {**cfg, "type": cfg.get("type") or group}
            return out
        out = {}
        for item in connectors:
            if isinstance(item, dict) and item.get("name"):
                out[str(item["name"])] = dict(item)
        return out

    def _register(self, name: str, cfg: dict) -> None:
        kind = str(cfg.get("type") or "").lower()
        if kind == "payment":
            raise ValueError(f"connecteur '{name}' : les connecteurs de paiement sont interdits")
        if kind not in ("ssh", "http"):
            raise ValueError(f"connecteur '{name}' : type inconnu '{kind}' (ssh ou http)")
        cfg = dict(cfg)
        cfg["name"] = name
        cfg["type"] = kind
        cfg.setdefault("dry_run", True)
        cfg.setdefault("default_risk", "read")
        cfg.setdefault("risks", {})
        self.connectors[name] = cfg

    def public_connectors(self) -> list[dict]:
        out = []
        for name, cfg in self.connectors.items():
            item = {
                "name": name, "type": cfg["type"], "dry_run": bool(cfg.get("dry_run")),
                "default_risk": cfg.get("default_risk"),
                "allow_auto_irreversible": bool(cfg.get("allow_auto_irreversible")),
            }
            if cfg["type"] == "ssh":
                item["host"] = cfg.get("host")
                item["user"] = cfg.get("user")
                item["key_env"] = cfg.get("key_env")
                item["allowed_commands"] = len(cfg.get("allowed_commands") or [])
                item["backup_configured"] = bool(cfg.get("backup_cmd"))
            else:
                item["allowed_domains"] = cfg.get("allowed_domains") or []
                item["allowed_methods"] = cfg.get("allowed_methods") or ["GET"]
                item["allowed_paths"] = cfg.get("allowed_paths") or []
                item["backup_configured"] = bool(cfg.get("backup_url"))
            out.append(item)
        return out

    # ------------------------------------------------------------------ risques

    def classify(self, name: str, action: str, method: str = "") -> str:
        cfg = self.connectors.get(name) or {}
        for prefix, risk in (cfg.get("risks") or {}).items():
            if str(action).lower().startswith(str(prefix).lower()):
                return str(risk)
        low = str(action).lower()
        if method.upper() == "GET" or low.startswith(("read", "get", "list", "status", "probe")):
            return "read"
        if any(w in low for w in ("pay", "purchase", "refund", "transfer", "invoice-pay")):
            return "money"
        if any(w in low for w in ("delete", "drop", "rm", "format", "publish", "deploy", "destroy")):
            return "irreversible"
        if any(w in low for w in ("write", "update", "create", "post", "put", "patch", "backup")):
            return "write_reversible"
        return str(cfg.get("default_risk") or "read")

    # ------------------------------------------------------------------ audit

    def _audit(self, mission_id: str, connector: str, action: str, risk: str,
               mode: str, status: str, detail: str) -> None:
        conn = store.connect(self.db_path)
        try:
            conn.execute("INSERT INTO audit(ts, mission_id, connector, action, risk, mode, "
                         "status, detail) VALUES (?,?,?,?,?,?,?,?)",
                         (self.now(), mission_id, connector, action, risk, mode, status,
                          redact(detail)[:2000]))
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------ approbations

    def create_approval(self, mission_id: str, action: str, risk: str,
                        payload: dict, reason: str = "") -> str:
        aid = f"a-{uuid.uuid4().hex[:10]}"
        conn = store.connect(self.db_path)
        try:
            conn.execute("INSERT INTO approvals(id, mission_id, kind, action, risk, "
                         "payload_json, status, reason, created) VALUES (?,?,?,?,?,?,?,?,?)",
                         (aid, mission_id, "action", action, risk,
                          redact(json.dumps(payload, ensure_ascii=False)), "pending",
                          redact(reason), self.now()))
            conn.commit()
        finally:
            conn.close()
        self._audit(mission_id, str(payload.get("connector") or ""), action, risk,
                    "manuel", "pending_approval", reason)
        return aid

    def list_approvals(self, mission_id: str = "", status: str = "") -> list[dict]:
        conn = store.connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT * FROM approvals WHERE (? = '' OR mission_id = ?) "
                "AND (? = '' OR status = ?) ORDER BY created DESC",
                (mission_id, mission_id, status, status)).fetchall()
            out = []
            for row in rows:
                item = dict(row)
                item["payload"] = json.loads(item.pop("payload_json") or "{}")
                out.append(item)
            return out
        finally:
            conn.close()

    def get_approval(self, approval_id: str) -> Optional[dict]:
        rows = [a for a in self.list_approvals() if a["id"] == approval_id]
        return rows[0] if rows else None

    def decide(self, approval_id: str, approve: bool, reason: str = "") -> dict:
        approval = self.get_approval(approval_id)
        if not approval:
            raise ValueError("approbation inconnue")
        if approval["status"] != "pending":
            raise ValueError(f"approbation déjà traitée ({approval['status']})")
        status = "approved" if approve else "refused"
        conn = store.connect(self.db_path)
        try:
            conn.execute("UPDATE approvals SET status=?, reason=?, decided_at=? WHERE id=?",
                         (status, redact(reason), self.now(), approval_id))
            conn.commit()
        finally:
            conn.close()
        self._audit(approval.get("mission_id", ""), "", approval["action"], approval["risk"],
                    "manuel", status, reason)
        return {**approval, "status": status, "reason": reason}

    # ------------------------------------------------------------------ exécution

    def _mode(self, mission_id: str, mode: str = "") -> str:
        if mode:
            value = {"manual": "manuel", "auto": "auto"}.get(mode.lower(), mode.lower())
            if value in ("manuel", "semi", "auto"):
                return value
        if mission_id:
            conn = store.connect(self.db_path)
            try:
                row = conn.execute("SELECT autonomy FROM missions WHERE id=?",
                                   (mission_id,)).fetchone()
                if row and row["autonomy"] in ("manuel", "semi", "auto"):
                    return row["autonomy"]
            finally:
                conn.close()
        return self.default_mode

    def _requires_approval(self, risk: str, mode: str, cfg: dict, action: str) -> tuple[bool, str]:
        if risk == "read":
            return False, ""
        if risk == "money":
            return True, "action d'argent : jamais exécutée, approbation obligatoire"
        if risk == "irreversible":
            if mode == "auto" and cfg.get("allow_auto_irreversible"):
                return False, ""
            return True, "action irréversible : approbation obligatoire"
        # write_reversible
        if mode == "manuel":
            return True, "mode manuel : toute écriture doit être validée"
        if cfg["type"] == "ssh" and not cfg.get("backup_cmd"):
            return True, "sauvegarde SSH non configurée : approbation obligatoire"
        if cfg["type"] == "http" and not cfg.get("backup_url"):
            return True, "sauvegarde HTTP non configurée : approbation obligatoire"
        return False, ""

    async def execute(
        self,
        name: str,
        action: str,
        params: Optional[dict] = None,
        mission_id: str = "",
        mode: str = "",
        dry_run: Optional[bool] = None,
        approval_id: str = "",
    ) -> dict:
        cfg = self.connectors.get(name)
        if not cfg:
            return {"status": "error", "error": f"connecteur inconnu '{name}'"}
        params = params or {}
        # Action HTTP naturelle : "GET /api/status" (ou "/api/status").
        # Sans cela, l'URL restait base_url ("/") et tout était refusé par la
        # liste blanche des chemins, alors que l'action visait un chemin autorisé.
        action_method = ""
        action_target = ""
        if cfg["type"] == "http":
            m = re.match(r"^\s*(GET|POST|PUT|PATCH|DELETE)\s+(\S+)\s*$", str(action), re.I)
            if m:
                action_method, action_target = m.group(1).upper(), m.group(2)
            elif str(action).startswith("/"):
                action_target = str(action)
            if action_target and not params.get("url"):
                if action_target.startswith(("http://", "https://")):
                    params["url"] = action_target
                else:
                    base = str(cfg.get("base_url") or "").rstrip("/")
                    params["url"] = base + "/" + action_target.lstrip("/")
        method = str(params.get("method") or action_method
                     or ("GET" if cfg["type"] == "http" else "")).upper()
        risk = self.classify(name, action, method)
        if risk not in RISKS:
            return {"status": "error", "error": f"risque inconnu '{risk}'"}
        mode = self._mode(mission_id, mode)
        is_dry = bool(cfg.get("dry_run")) if dry_run is None else bool(dry_run)

        # Argent : jamais exécuté, même avec une approbation.
        if risk == "money":
            if approval_id:
                return {"status": "refused", "risk": risk,
                        "error": "action d'argent interdite par construction"}
            aid = self.create_approval(
                mission_id, action, risk,
                {"connector": name, "action": action,
                 "params": self._mask_payload(cfg, params)},
                "action d'argent : jamais exécutée, approbation humaine seulement")
            return {"status": "pending_approval", "approval_id": aid, "risk": risk,
                    "reason": "action d'argent jamais exécutée"}

        # Liste blanche AVANT toute décision (approbation, dry-run) : un chemin
        # ou une commande interdite ne doit jamais produire un faux "dry-run OK".
        scope_error = None
        if cfg["type"] == "http":
            scope_error = self._check_http(cfg, str(params.get("url") or cfg.get("base_url") or ""),
                                           method)
        elif cfg["type"] == "ssh":
            scope_error = self._check_ssh_command(cfg, str(params.get("command") or action))
        if scope_error:
            self._audit(mission_id, name, action, risk, mode, "refused", scope_error)
            return {"status": "refused", "error": scope_error, "risk": risk}

        # Approbation explicite fournie : elle doit être approuvée.
        if approval_id:
            approval = self.get_approval(approval_id)
            if not approval or approval["status"] != "approved":
                return {"status": "refused", "error": "approbation absente ou non approuvée"}
            if str(approval["action"]) != str(action):
                return {"status": "refused", "error": "l'approbation ne correspond pas à l'action"}
        else:
            needed, reason = self._requires_approval(risk, mode, cfg, action)
            if needed:
                aid = self.create_approval(
                    mission_id, action, risk,
                    {"connector": name, "action": action, "params": self._mask_payload(cfg, params),
                     "mode": mode},
                    reason)
                return {"status": "pending_approval", "approval_id": aid, "risk": risk,
                        "reason": reason}

        if is_dry:
            detail = (f"DRY-RUN {cfg['type']} {name} action={action} "
                      f"risk={risk} mode={mode} params={self._mask_payload(cfg, params)}")
            self._audit(mission_id, name, action, risk, mode, "dry_run", detail)
            return {"status": "dry_run", "risk": risk, "mode": mode,
                    "detail": detail}

        # Sauvegarde préalable obligatoire pour toute écriture non dry-run.
        if risk in ("write_reversible", "irreversible"):
            backup_ok, backup_detail = await self._backup(cfg, mission_id, action)
            if not backup_ok:
                aid = self.create_approval(
                    mission_id, action, risk,
                    {"connector": name, "action": action,
                     "params": self._mask_payload(cfg, params)},
                    f"sauvegarde impossible : {backup_detail}")
                return {"status": "pending_approval", "approval_id": aid, "risk": risk,
                        "reason": f"sauvegarde impossible : {backup_detail}"}
            self._audit(mission_id, name, action, risk, mode, "backup", backup_detail)

        if cfg["type"] == "ssh":
            return await self._execute_ssh(cfg, action, params, mission_id, mode, risk)
        return await self._execute_http(cfg, action, params, mission_id, mode, risk, method)

    # ------------------------------------------------------------------ sauvegarde

    async def _backup(self, cfg: dict, mission_id: str, action: str) -> tuple[bool, str]:
        if cfg["type"] == "ssh":
            cmd = str(cfg.get("backup_cmd") or "")
            if not cmd:
                return False, "backup_cmd absent"
            return await self._run_ssh_command(cfg, cmd, timeout=30, check_whitelist=False)
        url = str(cfg.get("backup_url") or "")
        if not url:
            return False, "backup_url absent"
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                resp = await client.get(url)
            return resp.status_code < 500, f"backup HTTP {resp.status_code}"
        except httpx.HTTPError as exc:
            return False, f"backup HTTP injoignable ({type(exc).__name__})"

    # ------------------------------------------------------------------ SSH

    def _ssh_target(self, cfg: dict) -> str:
        host = str(cfg.get("host") or "")
        user = str(cfg.get("user") or "")
        if not host:
            raise ValueError("hôte SSH non configuré")
        return f"{user}@{host}" if user else host

    def _check_ssh_command(self, cfg: dict, command: str) -> Optional[str]:
        command = str(command or "").strip()
        if not command:
            return "commande vide"
        if _SHELL_META.search(command) and not cfg.get("allow_shell_operators"):
            return "opérateurs shell (; & | < > ` $()) interdits"
        patterns = cfg.get("allowed_commands") or []
        if not patterns:
            return "aucune commande autorisée (liste blanche vide)"
        for pattern in patterns:
            try:
                if re.fullmatch(str(pattern), command):
                    return None
            except re.error:
                continue
        return "commande hors liste blanche"
    async def _run_ssh_command(self, cfg: dict, command: str, timeout: float = 60,
                               check_whitelist: bool = True) -> tuple[bool, str]:
        if check_whitelist:
            error = self._check_ssh_command(cfg, command)
            if error:
                return False, error
        key_env = str(cfg.get("key_env") or "")
        key_path = os.environ.get(key_env, "") if key_env else ""
        if not key_path:
            return False, f"clé SSH absente : variable d'environnement {key_env or '(non configurée)'}"
        if not Path(key_path).is_file():
            return False, "clé SSH introuvable (chemin jamais journalisé)"
        args = ["ssh", "-i", key_path, "-o", "BatchMode=yes",
                "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10",
                self._ssh_target(cfg), command]
        try:
            proc = await __import__("asyncio").to_thread(
                subprocess.run, args, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            return False, f"ssh non exécuté ({type(exc).__name__})"
        output = ((proc.stdout or "") + (proc.stderr or "")).strip()
        return proc.returncode == 0, output[:4000] or f"code {proc.returncode}"

    async def _execute_ssh(self, cfg: dict, action: str, params: dict,
                           mission_id: str, mode: str, risk: str) -> dict:
        command = str(params.get("command") or action)
        ok, output = await self._run_ssh_command(cfg, command,
                                                timeout=float(params.get("timeout") or 60))
        safe_output = redact(output)
        self._audit(mission_id, cfg["name"], command, risk, mode,
                    "ok" if ok else "error", safe_output)
        return {"status": "ok" if ok else "error", "risk": risk, "mode": mode,
                "output": safe_output, "error": None if ok else safe_output}

    # ------------------------------------------------------------------ HTTP

    def _mask_payload(self, cfg: dict, payload: dict) -> dict:
        text = json.dumps(payload, ensure_ascii=False)
        for value in self._secret_values(cfg):
            if value:
                text = text.replace(value, "***")
        try:
            return json.loads(text)
        except Exception:
            return {"payload": redact(text)}

    def _secret_values(self, cfg: dict) -> list[str]:
        values = []
        for ref in (cfg.get("secrets") or {}).values():
            name = str(ref)
            if name.startswith("env:"):
                value = os.environ.get(name[4:], "")
                if value:
                    values.append(value)
        return values

    def _check_http(self, cfg: dict, url: str, method: str, path: str = "") -> Optional[str]:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return "schéma HTTP(S) requis"
        host = (parsed.hostname or "").lower()
        domains = [str(d).lower() for d in (cfg.get("allowed_domains") or [])]
        if not domains:
            return "aucun domaine autorisé (liste blanche vide)"
        if not any(host == d or (d.startswith("*.") and host.endswith(d[1:])) for d in domains):
            return "domaine hors liste blanche"
        methods = [str(m).upper() for m in (cfg.get("allowed_methods") or ["GET"])]
        if method.upper() not in methods:
            return f"méthode {method.upper()} hors liste blanche"
        prefixes = cfg.get("allowed_paths") or []
        if prefixes:
            path = path or parsed.path or "/"
            if not any(path.startswith(str(p)) for p in prefixes):
                return "chemin hors liste blanche"
        return None

    async def _execute_http(self, cfg: dict, action: str, params: dict,
                            mission_id: str, mode: str, risk: str, method: str) -> dict:
        url = str(params.get("url") or cfg.get("base_url") or "")
        method = str(params.get("method") or method or "GET").upper()
        error = self._check_http(cfg, url, method)
        if error:
            self._audit(mission_id, cfg["name"], action, risk, mode, "refused", error)
            return {"status": "refused", "error": error, "risk": risk}
        headers = {str(k): str(v) for k, v in (params.get("headers") or {}).items()}
        for header, ref in (cfg.get("secrets") or {}).items():
            name = str(ref)
            if name.startswith("env:"):
                value = os.environ.get(name[4:], "")
                if value:
                    headers[str(header)] = value
        body = params.get("json")
        try:
            async with httpx.AsyncClient(timeout=float(params.get("timeout") or 60)) as client:
                resp = await client.request(method, url, headers=headers, json=body,
                                            params=params.get("query"))
            text = resp.text[:4000]
        except httpx.HTTPError as exc:
            self._audit(mission_id, cfg["name"], action, risk, mode, "error",
                        f"{type(exc).__name__}")
            return {"status": "error", "error": f"{type(exc).__name__}: {exc}", "risk": risk}
        safe = redact(text)
        for value in self._secret_values(cfg):
            if value:
                safe = safe.replace(value, "***")
        self._audit(mission_id, cfg["name"], action, risk, mode,
                    "ok" if resp.status_code < 400 else "error",
                    f"HTTP {resp.status_code} {safe[:800]}")
        return {"status": "ok" if resp.status_code < 400 else "error",
                "http_status": resp.status_code, "output": safe, "risk": risk, "mode": mode}

    # ------------------------------------------------------------------ audit public

    def list_audit(self, limit: int = 100, mission_id: str = "") -> list[dict]:
        conn = store.connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT * FROM audit WHERE (? = '' OR mission_id = ?) "
                "ORDER BY ts DESC LIMIT ?", (mission_id, mission_id, int(limit))).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()
