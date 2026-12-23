# -*- coding: utf-8 -*-
"""TaskRunner — exécution d'un plan validé, une tâche à la fois (ÉTAPE 4).

Trois modes d'exécution, et **aucun n'a d'autorité de planification** :

  ``tool``       le code appelle l'outil avec les arguments résolus. Zéro LLM.
  ``tool_fill``  le petit modèle LOCAL remplit les arguments d'UN outil imposé,
                 puis le code appelle l'outil.
  ``generate``   le petit modèle LOCAL produit le texte demandé.

Le code fait le reste : ordre topologique, résolution des références
``{{t3.output.chemin}}``, contrôle du critère de réussite (`CHECKS`), **un seul
réessai** accompagné de l'erreur exacte, puis **correctif ciblé** demandé au
planificateur (jamais un nouveau plan complet), limite de délai par tâche,
approbation obligatoire pour une action irréversible.

Rien n'est simulé : une tâche qui échoue deux fois est `failed` avec l'erreur
réelle, une tâche dont une dépendance a échoué est `blocked`, une action
irréversible sans approbation reste `blocked` et le dit.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence

from gateway.agent import json_guard
from gateway.agent.plan_engine import (
    CHECKS, Plan, Task, _walk_refs, resolve_refs,
)

__all__ = ["TaskResult", "RunResult", "TaskRunner", "evaluate_check"]

ExecuteFn = Callable[[str, dict], Awaitable[str]]
LocalFn = Callable[..., Awaitable[str]]
ApproveFn = Callable[[Task], Awaitable[bool]]

_PATH_RE = re.compile(r"(?:[A-Za-z]:\\[^\s\"'<>|]+|(?:shared|runtime|workspace)[/\\][^\s\"'<>|]+)")
_URL_RE = re.compile(r"https?://[^\s\"'<>]+")
_ERROR_PREFIXES = ("erreur:", "error:", "echec:", "échec:", "échec :", "erreur :")
_JSON_KEYS = ("path", "chemin", "file", "fichier", "url", "lien", "text", "texte",
              "output", "result", "resultat", "id", "job_id")


@dataclass
class TaskResult:
    task_id: str
    title: str = ""
    tool: str = ""
    kind: str = ""
    status: str = "todo"          # ok | failed | blocked | skipped
    output: str = ""
    outputs: Dict[str, str] = field(default_factory=dict)
    check: Dict[str, Any] = field(default_factory=dict)
    check_detail: str = ""
    error: str = ""
    seconds: float = 0.0
    attempts: int = 0
    used_llm: bool = False
    recovery: Dict[str, Any] = field(default_factory=dict)

    def public(self) -> Dict[str, Any]:
        return {"task_id": self.task_id, "title": self.title, "tool": self.tool,
                "kind": self.kind, "status": self.status,
                "output": self.output[:8000],
                "outputs": {k: str(v)[:2000] for k, v in self.outputs.items()},
                "check": dict(self.check), "check_detail": self.check_detail,
                "error": self.error[:1500], "seconds": round(self.seconds, 2),
                "attempts": self.attempts, "used_llm": self.used_llm,
                "recovery": self.recovery}


@dataclass
class RunResult:
    plan: Optional[Plan] = None
    results: List[TaskResult] = field(default_factory=list)
    outputs: Dict[str, Dict[str, str]] = field(default_factory=dict)
    ok: bool = False
    status: str = "idle"          # done | failed | blocked | partial
    error: str = ""
    patches: int = 0
    seconds: float = 0.0
    events: List[Dict[str, Any]] = field(default_factory=list)

    def result(self, task_id: str) -> Optional[TaskResult]:
        """Dernier résultat connu pour une tâche (une ré-exécution fait foi)."""
        found = None
        for item in self.results:
            if item.task_id == task_id:
                found = item
        return found

    @property
    def summary(self) -> str:
        done = sum(1 for r in self.results if r.status == "ok")
        failed = [r for r in self.results if r.status == "failed"]
        blocked = [r for r in self.results if r.status == "blocked"]
        parts = [f"{done}/{len(self.results)} tâche(s) réussie(s)"]
        if failed:
            parts.append("échec: " + ", ".join(r.task_id for r in failed))
        if blocked:
            parts.append("bloquée(s): " + ", ".join(r.task_id for r in blocked))
        return " ; ".join(parts)

    def public(self) -> Dict[str, Any]:
        return {"ok": self.ok, "status": self.status, "error": self.error,
                "summary": self.summary, "patches": self.patches,
                "seconds": round(self.seconds, 2),
                "results": [r.public() for r in self.results],
                "outputs": {k: {kk: str(vv)[:4000] for kk, vv in v.items()}
                            for k, v in self.outputs.items()},
                "events": self.events[-60:]}


# --------------------------------------------------------------------------
# Critères de réussite (exécutés par du code, jamais par un modèle)
# --------------------------------------------------------------------------

def _as_json(text: str) -> Any:
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001
        return None


def _is_error_output(text: str) -> bool:
    """Une sortie d'outil qui EST une erreur ne peut jamais passer pour un succès.

    Le registre renvoie ses échecs sous la forme ``Erreur: ...`` (convention
    unique du dépôt) : sans ce garde-fou, un critère `non_empty` accepterait
    « Erreur: PDF introuvable » comme un résultat valide.
    """
    head = (text or "").lstrip().lower()
    return head.startswith(_ERROR_PREFIXES)


def _numbers(text: str) -> List[float]:
    out: List[float] = []
    for token in re.findall(r"-?\d+(?:[.,]\d+)?", text or ""):
        try:
            out.append(float(token.replace(",", ".")))
        except ValueError:
            continue
    return out


def evaluate_check(check: Dict[str, Any], output: str,
                   outputs: Dict[str, str]) -> tuple[bool, str]:
    """(réussi, détail lisible). Aucune interprétation par un modèle."""
    kind = str((check or {}).get("kind") or "non_empty")
    text = output or ""
    if kind == "non_empty":
        ok = len(text.strip()) >= 12
        return ok, f"{len(text.strip())} caractère(s)"
    if kind == "contains":
        needle = str(check.get("value") or "")
        return (bool(needle) and needle in text), f"contient {needle!r}"
    if kind == "regex":
        pattern = str(check.get("pattern") or "")
        try:
            return bool(re.search(pattern, text)), f"motif {pattern!r}"
        except re.error as exc:
            return False, f"motif invalide: {exc}"
    if kind == "json_has":
        data = _as_json(text)
        key = str(check.get("key") or "")
        ok = isinstance(data, dict) and key in data
        return ok, f"clé {key!r} {'présente' if ok else 'absente'}"
    if kind == "json_list_min":
        data = _as_json(text)
        key = str(check.get("key") or "")
        try:
            minimum = int(check.get("min") or 1)
        except (TypeError, ValueError):
            minimum = 1
        value = data.get(key) if isinstance(data, dict) else data
        ok = isinstance(value, list) and len(value) >= minimum
        return ok, f"{len(value) if isinstance(value, list) else 'pas une liste'} >= {minimum}"
    if kind in ("file_exists", "file_min_bytes"):
        path = str(check.get("path") or outputs.get("path") or "")
        if not path:
            return False, "aucun chemin à vérifier"
        from pathlib import Path
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = Path.cwd() / candidate
        if not candidate.exists() and path and outputs.get("path"):
            candidate = Path(outputs["path"])
        if not candidate.is_file():
            return False, f"fichier absent: {candidate}"
        size = candidate.stat().st_size
        if kind == "file_min_bytes":
            try:
                minimum = int(check.get("min") or 1)
            except (TypeError, ValueError):
                minimum = 1
            return size >= minimum, f"{size} octets (min {minimum})"
        return size > 0, f"{size} octets"
    if kind in ("number_gte", "number_lte"):
        values = _numbers(text)
        if not values:
            return False, "aucun nombre dans la sortie"
        try:
            bound = float(check.get("min") if kind == "number_gte" else check.get("max"))
        except (TypeError, ValueError):
            return False, "borne invalide"
        value = max(values) if kind == "number_gte" else min(values)
        ok = value >= bound if kind == "number_gte" else value <= bound
        return ok, f"{value} {'>=' if kind == 'number_gte' else '<='} {bound}"
    if kind == "url_reachable":
        url = str(check.get("url") or "")
        if not url.startswith("http"):
            return False, f"URL invalide: {url!r}"
        try:
            import httpx
            resp = httpx.head(url, timeout=8, follow_redirects=True)
            if resp.status_code >= 400:
                resp = httpx.get(url, timeout=8, follow_redirects=True)
            return 200 <= resp.status_code < 400, f"HTTP {resp.status_code}"
        except Exception as exc:  # noqa: BLE001 — réseau réel en échec
            return False, f"{type(exc).__name__}: {exc}"
    if kind == "always":
        return True, "aucune vérification"
    return False, f"critère inconnu: {kind}"


def _extract_outputs(text: str, declared: Dict[str, str]) -> Dict[str, str]:
    """Sorties exploitables : JSON structuré, chemins et URL réels détectés."""
    out: Dict[str, str] = {}
    raw = text or ""
    data = _as_json(raw)
    if isinstance(data, dict):
        for key in _JSON_KEYS:
            value = data.get(key)
            if isinstance(value, (str, int, float)) and str(value).strip():
                out[key] = str(value)
        for key in declared:
            if key not in out and isinstance(data.get(key), (str, int, float)):
                out[key] = str(data[key])
        out.setdefault("json", raw[:200000])
    elif isinstance(data, list):
        out["json"] = raw[:200000]
        out["count"] = str(len(data))
    path = _PATH_RE.search(raw)
    if path and "path" not in out:
        out["path"] = path.group(0).strip(" .,;:")
    url = _URL_RE.search(raw)
    if url and "url" not in out:
        out["url"] = url.group(0).rstrip(" .,;:)")
    for key in declared:
        if key not in out and raw.strip():
            out[key] = raw[:200000] if declared[key] in ("text", "json") else raw[:4000]
    out.setdefault("text", raw[:200000])
    return out


# --------------------------------------------------------------------------
# Exécuteur
# --------------------------------------------------------------------------

def _accepted_kwargs(fn: Optional[Callable[..., Any]]) -> Optional[set]:
    """Mots-clés acceptés par `fn` (None = signature inconnue, on passe tout)."""
    if fn is None:
        return None
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return None
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return None
    return {name for name, p in params.items()
            if p.kind in (inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)}


class TaskRunner:
    """Exécute un plan validé ; un réessai, puis correctif ciblé du plan."""

    def __init__(self, config: Optional[Dict[str, Any]] = None,
                 execute_fn: Optional[ExecuteFn] = None,
                 local_fn: Optional[LocalFn] = None,
                 plan_engine: Any = None,
                 approve_fn: Optional[ApproveFn] = None,
                 event_fn: Optional[Callable[[Dict[str, Any]], None]] = None,
                 registry: Any = None,
                 recovery: Any = None) -> None:
        self.config = config or {}
        self.execute_fn = execute_fn
        self.local_fn = local_fn
        self.plan_engine = plan_engine
        self.approve_fn = approve_fn
        self.event_fn = event_fn
        self.registry = registry
        self.recovery = recovery
        cfg = self.config.get("planner2") or {}
        self.max_patches = int(cfg.get("max_patches") or 2)
        self.max_retries = 1
        self._local_kwargs = _accepted_kwargs(local_fn)

    # ------------------------------------------------------------- événements
    def _event(self, result: RunResult, kind: str, task: Optional[Task] = None,
               detail: str = "", **extra: Any) -> None:
        item = {"ts": round(time.time(), 3), "kind": kind,
                "task": task.id if task else "", "detail": detail[:500], **extra}
        result.events.append(item)
        if self.event_fn is not None:
            try:
                self.event_fn(item)
            except Exception:  # noqa: BLE001 — un abonné en panne n'arrête rien
                pass

    # ------------------------------------------------------------------ ordre
    @staticmethod
    def _order(tasks: Sequence[Task]) -> List[Task]:
        """Tri topologique stable ; un cycle ne peut pas arriver (validé avant)."""
        by_id = {t.id: t for t in tasks}
        ordered: List[Task] = []
        seen: set[str] = set()

        def visit(task: Task) -> None:
            if task.id in seen:
                return
            seen.add(task.id)
            for dep in task.dependences:
                if dep in by_id:
                    visit(by_id[dep])
            ordered.append(task)

        for task in tasks:
            visit(task)
        return ordered

    # ------------------------------------------------------------- une tâche
    def _local_call(self, convo: List[Dict[str, str]], schema: Dict[str, dict],
                    purpose: str, max_tokens: int) -> Awaitable[str]:
        """Appelle le petit modèle avec les seuls mots-clés qu'il accepte.

        `local_fn` peut venir de la gateway (`purpose=` accepté) ou d'un simple
        appelant `(convo, schema=, temperature=, max_tokens=)` : on filtre sur la
        signature réelle au lieu de supposer, pour ne jamais casser un branchement.
        """
        kwargs: Dict[str, Any] = {"schema": schema, "temperature": 0.1,
                                  "max_tokens": max_tokens, "purpose": purpose}
        accepted = self._local_kwargs
        if accepted is not None:
            kwargs = {k: v for k, v in kwargs.items() if k in accepted}
        return self.local_fn(convo, **kwargs)  # type: ignore[misc]

    async def _local_json(self, messages: List[Dict[str, str]], schema: Dict[str, dict],
                          purpose: str, max_tokens: int = 700) -> Any:
        if self.local_fn is None:
            raise RuntimeError("petit modèle local indisponible (aucun moteur branché)")

        async def _call(convo: List[Dict[str, str]]) -> str:
            return await self._local_call(convo, schema, purpose, max_tokens)

        return await json_guard.call_json_async(_call, messages, schema,
                                                purpose=purpose, max_attempts=2)

    async def _fill_args(self, task: Task, card_inputs: List[Dict[str, Any]],
                         objective: str, previous_error: str = "") -> Dict[str, Any]:
        """Le petit modèle remplit les arguments MANQUANTS d'un outil imposé."""
        wanted = [f"- {i.get('name')} ({i.get('type')}"
                  f"{'' if i.get('required') else ', optionnel'}) : "
                  f"{i.get('description') or ''}" for i in card_inputs[:12]]
        user = (f"Objectif : {objective}\nOutil imposé : {task.tool}\n"
                f"Arguments déjà fournis : {json.dumps(task.args, ensure_ascii=False)}\n"
                f"Paramètres attendus :\n" + "\n".join(wanted) + "\n\n"
                "Complète UNIQUEMENT les paramètres manquants. Réponds "
                '{"arguments": {...}} — aucun texte autour.')
        if previous_error:
            user += f"\n\nTa tentative précédente a échoué : {previous_error[:600]}"
        payload = await self._local_json(
            [{"role": "system", "content": "Tu remplis des arguments d'outil. "
                                           "Réponds uniquement un objet JSON."},
             {"role": "user", "content": user}],
            {"arguments": {"type": "dict"}}, purpose="tool_fill", max_tokens=600)
        filled = payload.get("arguments") if isinstance(payload, dict) else None
        merged = dict(task.args)
        if isinstance(filled, dict):
            for key, value in filled.items():
                if key not in merged or merged[key] in (None, "", [], {}):
                    merged[key] = value
        return merged

    async def _generate(self, task: Task, context: str, language: str,
                        previous_error: str = "") -> str:
        prompt = task.prompt or str(task.args.get("prompt") or "")
        user = (f"Objectif : {task.title}\n{prompt}\n\n"
                f"Éléments fournis :\n{context[:12000] or 'aucun'}\n\n"
                f"Rédige le texte final en {language}. Pas de préambule, pas de "
                "commentaire sur ta méthode.")
        if previous_error:
            user += f"\n\nTa tentative précédente a échoué : {previous_error[:600]}"
        payload = await self._local_json(
            [{"role": "system", "content": "Tu rédiges le texte demandé. Réponds "
                                           'uniquement {"texte": "..."}.'},
             {"role": "user", "content": user}],
            {"texte": {"type": "str"}}, purpose="generate", max_tokens=900)
        text = str((payload or {}).get("texte") or "").strip()
        if not text:
            raise RuntimeError("le petit modèle n'a produit aucun texte")
        return text

    async def _run_once(self, task: Task, outputs: Dict[str, Dict[str, str]],
                        objective: str, language: str,
                        cards_by_id: Dict[str, List[Dict[str, Any]]],
                        previous_error: str = "") -> tuple[str, bool]:
        """Exécute la tâche une fois. Renvoie (sortie, a_utilisé_le_llm)."""
        args = resolve_refs(dict(task.args or {}), outputs)
        if task.kind == "generate":
            context = "\n\n".join(
                f"[{dep}] {(outputs.get(dep) or {}).get('text', '')[:6000]}"
                for dep in task.dependences if outputs.get(dep))
            text = await self._generate(task, context, language, previous_error)
            return text, True
        if task.kind == "tool_fill":
            filled = await self._fill_args(task, cards_by_id.get(task.tool, []),
                                           objective, previous_error)
            args = resolve_refs(filled, outputs)
        if self.execute_fn is None:
            raise RuntimeError("aucun exécuteur d'outil branché")
        text = await self.execute_fn(task.tool, args)
        used_llm = task.kind == "tool_fill"
        return str(text or ""), used_llm

    async def _run_task(self, task: Task, outputs: Dict[str, Dict[str, str]],
                        result: RunResult, objective: str, language: str,
                        cards_by_id: Dict[str, List[Dict[str, Any]]]) -> TaskResult:
        item = TaskResult(task_id=task.id, title=task.title, tool=task.tool,
                          kind=task.kind, check=dict(task.success or {}))
        t0 = time.time()

        # 1. dépendances réellement disponibles
        missing = [dep for dep in task.dependences
                   if (result.result(dep) or TaskResult("")).status != "ok"]
        if missing:
            item.status = "blocked"
            item.error = ("dépendance non réussie : " + ", ".join(missing))
            item.seconds = time.time() - t0
            self._event(result, "task_blocked", task, item.error)
            return item

        # 2. références non résolues (le code refuse d'appeler à l'aveugle)
        pending = [ref for ref in _walk_refs({"args": task.args,
                                              "success": task.success})
                   if ref not in outputs]
        if pending:
            item.status = "failed"
            item.error = ("référence non résolue : "
                          + ", ".join(f"{{{{{p}.output}}}}" for p in sorted(set(pending))))
            item.seconds = time.time() - t0
            self._event(result, "task_failed", task, item.error)
            return item

        # 3. approbation pour une action irréversible
        if task.risk == "irreversible" or task.approval:
            approved = False
            if self.approve_fn is not None:
                try:
                    approved = bool(await self.approve_fn(task))
                except Exception as exc:  # noqa: BLE001
                    approved = False
                    item.error = f"approbation en échec : {exc}"
            if not approved:
                item.status = "blocked"
                item.error = item.error or (
                    f"approbation requise avant '{task.title}' "
                    f"({task.tool or task.kind}, risque irréversible)")
                item.seconds = time.time() - t0
                self._event(result, "task_blocked", task, item.error)
                return item

        delay = max(5, min(1800, int(task.max_delay_s or 120)))
        previous_error = ""
        current = task
        recovery_note: Dict[str, Any] = {}
        for attempt in (1, 2):
            item.attempts = attempt
            started = time.time()
            try:
                text, used_llm = await asyncio.wait_for(
                    self._run_once(current, outputs, objective, language,
                                   cards_by_id, previous_error), timeout=delay)
                item.used_llm = item.used_llm or used_llm
                item.output = text
                if current.kind in ("tool", "tool_fill") and _is_error_output(text):
                    raise RuntimeError(text.strip()[:300])
                produced = _extract_outputs(text, dict(current.outputs or {}))
                resolved_check = resolve_refs(dict(current.success or {}), outputs)
                ok, detail = evaluate_check(resolved_check, text, produced)
                item.check = resolved_check
                item.check_detail = detail
                item.outputs = produced
                if ok:
                    item.status = "ok"
                    item.seconds = time.time() - t0
                    if recovery_note:
                        recovery_note["resolved"] = True
                        item.recovery = recovery_note
                        self._record_recovery(current, recovery_note, True)
                    outputs[task.id] = produced
                    self._event(result, "task_ok", task,
                                f"{len(text)} caractères ({detail})",
                                seconds=round(time.time() - started, 2))
                    return item
                previous_error = f"critère '{item.check.get('kind')}' non satisfait: {detail}"
            except asyncio.TimeoutError:
                previous_error = (f"délai dépassé ({delay} s) — résultat inconnu, "
                                  "ne pas relancer à l'aveugle")
            except Exception as exc:  # noqa: BLE001 — erreur réelle de l'outil
                previous_error = f"{type(exc).__name__}: {exc}"
            self._event(result, "task_retry", task, previous_error[:400],
                        attempt=attempt)
            if attempt == 1 and self.recovery is not None:
                try:
                    fix = self.recovery.plan(task.tool or task.kind, dict(task.args or {}),
                                             previous_error, goal=objective,
                                             start_level=1)
                except Exception as exc:  # noqa: BLE001 — la récupération ne casse jamais l'exécution
                    fix = {"action": "escalate", "detail": f"recovery en panne : {exc}"}
                recovery_note = {
                    "diagnosis": fix.get("diagnosis"), "level": fix.get("level"),
                    "level_name": fix.get("level_name"), "action": fix.get("action"),
                    "detail": fix.get("detail"), "stop_repeating": fix.get("stop_repeating")}
                item.recovery = recovery_note
                if fix.get("stop_repeating"):
                    break
                action = fix.get("action") or ""
                if action == "retry_args" and fix.get("retry_args"):
                    current = replace(task, args=dict(fix.get("retry_args") or {}))
                    previous_error += " | récupération niveau 1 : arguments corrigés"
                elif action == "retry_delay":
                    step = next((s for s in (fix.get("proposed_steps") or [])
                                 if s.get("action") == "retry_delay"), {})
                    wait = min(20.0, max(1.0, float(
                        (step.get("changes") or {}).get("retry_after_seconds") or 5)))
                    previous_error += (f" | récupération niveau {fix.get('level')} : "
                                       f"réessai après {wait:.0f} s")
                    await asyncio.sleep(wait)
                elif action == "switch_tool" and fix.get("switch_tool"):
                    current = replace(task, tool=str(fix["switch_tool"]))
                    previous_error += (f" | récupération niveau "
                                       f"{fix.get('level')} : outil "
                                       f"'{fix.get('switch_tool')}'")
                else:
                    # Aucun correctif réel exécutable : réessayer à l'identique
                    # serait un échec déguisé. On s'arrête et on rapporte le diagnostic.
                    previous_error += (f" | récupération niveau {fix.get('level')} "
                                       f"({fix.get('level_name')}) : {fix.get('detail')}"
                                       f" — aucun réessai identique")
                    break
            if attempt == 1:
                continue
        item.status = "failed"
        item.error = previous_error
        item.seconds = time.time() - t0
        if recovery_note:
            recovery_note["resolved"] = False
            item.recovery = recovery_note
            self._record_recovery(current, recovery_note, False)
        self._event(result, "task_failed", task, previous_error[:400])
        return item

    def _record_recovery(self, task: Task, note: Dict[str, Any], resolved: bool) -> None:
        if self.recovery is None or not note:
            return
        try:
            diagnosis = note.get("diagnosis") or {}
            self.recovery.record(
                task.tool or task.kind, str((diagnosis or {}).get("match") or ""),
                int(note.get("level") or 1), note.get("detail") or "",
                resolved, category=str((diagnosis or {}).get("category") or ""))
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------- run
    async def run(self, plan: Plan, *, cards: Optional[Sequence[Any]] = None,
                  language: str = "fr", objective: str = "",
                  max_patches: Optional[int] = None) -> RunResult:
        t0 = time.time()
        result = RunResult(plan=plan)
        objective = objective or plan.objectif
        language = language or plan.langue or "fr"
        limit = self.max_patches if max_patches is None else int(max_patches)
        cards_by_id: Dict[str, List[Dict[str, Any]]] = {}
        for card in cards or []:
            inputs = getattr(card, "inputs", None)
            if inputs is None and isinstance(card, dict):
                inputs = card.get("inputs") or []
            cards_by_id[getattr(card, "id", None) or (card.get("id") if isinstance(card, dict) else "")] = list(inputs or [])
        # Sans cartes fournies, le registre donne les vrais paramètres de
        # l'outil imposé (tool_fill a besoin de leurs noms et descriptions).
        if not cards_by_id and self.registry is not None:
            for task in plan.tasks:
                if not task.tool or task.tool in cards_by_id:
                    continue
                cap = self.registry.get(task.tool)
                if cap is not None:
                    try:
                        cards_by_id[task.tool] = list(cap.public().get("inputs") or [])
                    except Exception:  # noqa: BLE001 — carte indisponible, pas bloquant
                        cards_by_id[task.tool] = []

        if plan.direct_answer:
            result.ok = True
            result.status = "done"
            result.seconds = time.time() - t0
            self._event(result, "direct", None, plan.reply[:300])
            return result
        if plan.question and not plan.tasks:
            result.status = "blocked"
            result.error = plan.question
            result.seconds = time.time() - t0
            return result
        if not plan.tasks:
            result.status = "failed"
            result.error = "plan sans tâche exécutable"
            result.seconds = time.time() - t0
            return result

        pending = self._order(plan.tasks)
        index = 0
        while index < len(pending):
            task = pending[index]
            item = await self._run_task(task, result.outputs, result, objective,
                                        language, cards_by_id)
            result.results.append(item)
            if item.status != "failed":
                index += 1
                continue

            # correctif ciblé (jamais un nouveau plan complet)
            if self.plan_engine is None or result.patches >= limit:
                result.status = "failed"
                result.error = f"{task.id} a échoué : {item.error[:600]}"
                break
            try:
                patched = await self.plan_engine.patch(
                    plan, task.id, item.error, item.output, max_patches=limit)
            except Exception as exc:  # noqa: BLE001 — correctif impossible : arrêt net
                result.status = "failed"
                result.error = (f"{task.id} a échoué : {item.error[:400]} ; "
                                f"correctif impossible : {exc}")
                break
            result.patches += 1
            plan = patched
            # Le correctif remplace la tâche fautive : son échec ne doit ni
            # rester dans le rapport final, ni bloquer ses dépendantes.
            keep_ids = {t.id for t in plan.tasks}
            result.results = [r for r in result.results
                              if r.task_id != task.id and r.task_id in keep_ids]
            done_ids = {r.task_id for r in result.results if r.status == "ok"}
            pending = [t for t in self._order(plan.tasks) if t.id not in done_ids]
            index = 0
            self._event(result, "plan_patched", task,
                        f"correctif #{result.patches} après {task.id}")

        ok_count = sum(1 for r in result.results if r.status == "ok")
        result.ok = ok_count == len(plan.tasks) and not any(
            r.status in ("failed", "blocked") for r in result.results)
        if result.status not in ("failed",):
            if result.ok:
                result.status = "done"
            elif any(r.status == "blocked" for r in result.results):
                result.status = "blocked"
                result.error = result.error or next(
                    r.error for r in result.results if r.status == "blocked")
            else:
                result.status = "partial"
        result.seconds = time.time() - t0
        if self.plan_engine is not None and plan.run_id:
            self.plan_engine.record_outcome(plan, result.ok, result.summary)
        self._event(result, "run_" + result.status, None, result.summary)
        return result
