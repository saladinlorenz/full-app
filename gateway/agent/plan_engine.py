# -*- coding: utf-8 -*-
"""PlanEngine — plan de tâches atomiques, validé par le code (ÉTAPE 3).

Le principe : **le plan est le programme**. Un modèle fort produit 1 à 3 plans
candidats ; le code les valide, les note, puis un critique les classe. Un plan
invalide n'est jamais exécuté, et un plan qui échoue à la validation est
**réparé avec la liste exacte des fautes** (pas de « réessaie » vague).

Format d'une tâche (voir `Task`) :
  id            ``t1``, ``t2``… (unique, ordonné)
  kind          ``tool`` (code seul, zéro LLM) | ``generate`` (texte du petit
                modèle) | ``tool_fill`` (le petit modèle remplit les arguments
                d'UN outil imposé)
  tool          identifiant d'une carte fournie (jamais un outil inventé)
  args          arguments ; les références ``{{t3.output.chemin}}`` sont
                résolues par le code, jamais par le modèle
  dependences   identifiants de tâches préalables
  outputs       nom → type (``text``, ``json``, ``file``, ``url``…)
  success       critère **vérifiable par du code** : ``{"kind": "file_exists",
                "path": "{{t1.output.path}}"}`` (voir `CHECKS`)
  fallback      plan B exécutable sans LLM (outil + args, ou ``skip``)
  risk          ``read`` | ``write_reversible`` | ``irreversible``
  max_delay_s   délai au-delà duquel la tâche est un échec explicite
  approval      obligatoire pour une action irréversible

Réutilisation : un plan qui a réussi est enregistré comme **recette** dans
`agent.db` (`plan_recipes`) et proposé en candidat pour une demande de même
signature. Chaque demande est tracée (`plan_runs`) avec ses candidats, son
score et sa source — jamais un résultat inventé.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from gateway.agent import planner as legacy_planner
from gateway.agent import store
from gateway.agent.model_policy import (
    BudgetExceeded, ModelUnavailable, StrongLLM, settings_for,
)
from gateway.agent.planner import normalize
from gateway.agent.tool_cards import CardSelector, Selection, ToolCard, cards_prompt

__all__ = ["Task", "Plan", "PlanEngine", "PlanError", "validate_plan",
           "CHECKS", "resolve_refs"]

KINDS = ("tool", "generate", "tool_fill")
RISKS = ("read", "write_reversible", "irreversible")
ID_RE = re.compile(r"^t\d{1,2}$")
REF_RE = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\.output(?:\.([A-Za-z0-9_]+))?\s*\}\}")

# Critères de réussite évaluables sans aucun LLM (TaskRunner les exécute).
CHECKS: Dict[str, Dict[str, Any]] = {
    "non_empty": {"requires": [], "doc": "sortie texte non vide (> 12 caractères)"},
    "contains": {"requires": ["value"], "doc": "la sortie contient la chaîne `value`"},
    "regex": {"requires": ["pattern"], "doc": "la sortie correspond à `pattern`"},
    "json_has": {"requires": ["key"], "doc": "la sortie est du JSON contenant `key`"},
    "json_list_min": {"requires": ["key", "min"], "doc": "JSON : `key` est une liste de >= min"},
    "file_exists": {"requires": ["path"], "doc": "le fichier `path` existe et est non vide"},
    "file_min_bytes": {"requires": ["path", "min"], "doc": "fichier `path` >= min octets"},
    "number_gte": {"requires": ["min"], "doc": "un nombre de la sortie >= min"},
    "number_lte": {"requires": ["max"], "doc": "un nombre de la sortie <= max"},
    "url_reachable": {"requires": ["url"], "doc": "l'URL `url` répond 2xx/3xx"},
    "always": {"requires": [], "doc": "aucune vérification (déconseillé, pénalisé)"},
}

_TASK_SHAPE = """{"id": "t1", "kind": "tool|generate|tool_fill", "title": "3 à 8 mots",
 "tool": "identifiant EXACT d'une carte (vide pour generate)",
 "args": {"parametre": "valeur ou {{t1.output.nom}}"},
 "dependences": ["t0"],
 "outputs": {"nom": "text|json|file|url"},
 "success": {"kind": "non_empty|contains|regex|json_has|json_list_min|file_exists|file_min_bytes|number_gte|number_lte|url_reachable", "...": "argument du critère"},
 "fallback": {"kind": "tool", "tool": "id", "args": {}} ou {"kind": "skip"},
 "risk": "read|write_reversible|irreversible",
 "max_delay_s": 120, "approval": false}"""

_RULES = """Règles non négociables :
1. Chaque tâche est ATOMIQUE : un seul outil, un seul objectif, un seul critère.
2. `tool` doit être l'identifiant EXACT d'une carte fournie. Aucun outil inventé.
3. Une tâche `tool` est exécutée par du CODE, sans modèle : ses `args` doivent
   être complets et concrets (ou référencer une sortie précédente).
4. `generate` sert uniquement à produire du TEXTE ; `tool_fill` uniquement à
   remplir les arguments d'UN outil imposé.
5. `success` doit être vérifiable par du code (voir les critères autorisés) ;
   `always` est interdit sauf pour une tâche purement informative.
6. `fallback` obligatoire pour toute tâche qui touche un service externe.
7. Jamais plus de 10 tâches ; jamais une tâche qui n'apporte aucun livrable.
8. Une action irréversible (publication, envoi, suppression) exige
   `"approval": true` et `risk: "irreversible"`.
9. `max_delay_s` entre 5 et 1800.
10. Les références n'utilisent que des tâches listées dans `dependences`.
11. Pour un fichier joint, utilise EXACTEMENT le chemin de FICHIERS FOURNIS.
    N'invente jamais un nom de fichier (ni `document.pdf`, ni `fichier.pdf`)."""

_FILE_ARGS = ("file", "files", "path", "pdf", "image", "video", "audio",
              "document", "source_file", "input_file", "filename")


def _attach_files(tasks: Sequence[Task], files: Sequence[str],
                  cards: Sequence[Any]) -> int:
    """Rattache les fichiers réellement fournis aux arguments de fichier.

    Le code corrige ce qu'un modèle ne peut pas deviner : un argument de
    fichier **vide** reçoit le fichier joint, et un **simple nom inventé**
    (`document.pdf`, sans dossier) est remplacé par le vrai chemin. Un chemin
    explicite (même de sortie, ex. `shared/pdf/out.pdf`) n'est jamais touché.
    """
    provided = [str(f) for f in files if str(f).strip()]
    if not provided:
        return 0
    by_id = {str(getattr(c, "id", "") or ""): c for c in cards}
    fixed = 0
    for task in tasks:
        if task.kind not in ("tool", "tool_fill") or not task.tool:
            continue
        card = by_id.get(task.tool)
        inputs = getattr(card, "inputs", None) if card is not None else None
        names = [str(i.get("name") or "") for i in (inputs or []) if i.get("name")]
        for name in (names or list(_FILE_ARGS)):
            if name not in _FILE_ARGS:
                continue
            value = task.args.get(name)
            if isinstance(value, str) and REF_RE.search(value):
                continue
            empty = value in (None, "", [], {})
            invented = (isinstance(value, str) and value.strip()
                        and "/" not in value and "\\" not in value
                        and not Path(value).exists())
            if not (empty or invented):
                continue
            task.args[name] = list(provided) if name == "files" else provided[0]
            fixed += 1
    return fixed


class PlanError(RuntimeError):
    """Aucun plan valide : la raison exacte est dans le message."""


# --------------------------------------------------------------------------
# Modèle de données
# --------------------------------------------------------------------------

@dataclass
class Task:
    id: str
    kind: str
    title: str
    tool: str = ""
    args: Dict[str, Any] = field(default_factory=dict)
    dependences: List[str] = field(default_factory=list)
    outputs: Dict[str, str] = field(default_factory=dict)
    success: Dict[str, Any] = field(default_factory=dict)
    fallback: Dict[str, Any] = field(default_factory=dict)
    risk: str = "read"
    max_delay_s: int = 120
    approval: bool = False
    prompt: str = ""
    # remplis par la validation / l'exécution
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    status: str = "todo"
    result: str = ""
    error: str = ""
    seconds: float = 0.0
    attempts: int = 0

    def public(self) -> Dict[str, Any]:
        return {
            "id": self.id, "kind": self.kind, "title": self.title, "tool": self.tool,
            "args": self.args, "dependences": list(self.dependences),
            "outputs": dict(self.outputs), "success": dict(self.success),
            "fallback": dict(self.fallback), "risk": self.risk,
            "max_delay_s": self.max_delay_s, "approval": self.approval,
            "prompt": self.prompt, "status": self.status,
            "result": self.result[:4000], "error": self.error,
            "seconds": round(self.seconds, 2), "attempts": self.attempts,
        }

    def compact(self) -> Dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "title": self.title,
                "tool": self.tool, "args": self.args,
                "dependences": list(self.dependences),
                "outputs": dict(self.outputs), "success": dict(self.success),
                "fallback": dict(self.fallback), "prompt": self.prompt,
                "risk": self.risk, "max_delay_s": self.max_delay_s,
                "approval": self.approval}


@dataclass
class Plan:
    demande: str = ""
    objectif: str = ""
    langue: str = "fr"
    mode: str = "equilibre"
    tasks: List[Task] = field(default_factory=list)
    score: float = 0.0
    source: str = "llm"                 # llm | llm+reparation | recette | deterministe | direct
    run_id: str = ""
    recipe_id: str = ""
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    critique: Dict[str, Any] = field(default_factory=dict)
    candidates: List[Dict[str, Any]] = field(default_factory=list)
    direct_answer: bool = False
    reply: str = ""
    question: str = ""
    seconds: float = 0.0
    calls: int = 0
    repairs: int = 0

    @property
    def ok(self) -> bool:
        return not self.errors and (self.direct_answer or bool(self.tasks))

    def task(self, task_id: str) -> Optional[Task]:
        for item in self.tasks:
            if item.id == task_id:
                return item
        return None

    def public(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id, "demande": self.demande,
            "objectif": self.objectif, "langue": self.langue, "mode": self.mode,
            "tasks": [t.public() for t in self.tasks],
            "score": round(self.score, 3), "source": self.source,
            "recipe_id": self.recipe_id, "errors": list(self.errors),
            "warnings": list(self.warnings), "notes": list(self.notes),
            "critique": dict(self.critique), "candidates": list(self.candidates),
            "direct_answer": self.direct_answer, "reply": self.reply,
            "question": self.question, "seconds": round(self.seconds, 2),
            "calls": self.calls, "repairs": self.repairs,
        }

    def compact(self) -> Dict[str, Any]:
        return {"objectif": self.objectif, "score": round(self.score, 3),
                "taches": [t.compact() for t in self.tasks]}


# --------------------------------------------------------------------------
# Persistance (agent.db)
# --------------------------------------------------------------------------

PLANNER_SCHEMA = """
CREATE TABLE IF NOT EXISTS plan_runs (
    id TEXT PRIMARY KEY,
    demande TEXT NOT NULL,
    objectif TEXT NOT NULL DEFAULT '',
    langue TEXT NOT NULL DEFAULT 'fr',
    mode TEXT NOT NULL DEFAULT 'equilibre',
    brief_json TEXT NOT NULL DEFAULT '{}',
    cards_json TEXT NOT NULL DEFAULT '[]',
    candidates_json TEXT NOT NULL DEFAULT '[]',
    plan_json TEXT NOT NULL DEFAULT '{}',
    score REAL NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'llm',
    errors_json TEXT NOT NULL DEFAULT '[]',
    repairs INTEGER NOT NULL DEFAULT 0,
    calls INTEGER NOT NULL DEFAULT 0,
    seconds REAL NOT NULL DEFAULT 0,
    recipe_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'planned',
    outcome TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_plan_runs_created ON plan_runs(created DESC);

CREATE TABLE IF NOT EXISTS plan_recipes (
    id TEXT PRIMARY KEY,
    signature TEXT NOT NULL,
    objectif TEXT NOT NULL DEFAULT '',
    langue TEXT NOT NULL DEFAULT 'fr',
    livrables_json TEXT NOT NULL DEFAULT '[]',
    plan_json TEXT NOT NULL,
    tools_json TEXT NOT NULL DEFAULT '[]',
    uses INTEGER NOT NULL DEFAULT 0,
    successes INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0,
    score REAL NOT NULL DEFAULT 0,
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_plan_recipes_sig ON plan_recipes(signature, score DESC);
"""


class PlanStore:
    """Tracé des demandes et recettes réutilisables (même base que la mémoire)."""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = db_path
        self._ready = False
        self.last_error = ""

    def _conn(self):
        conn = store.connect(self.db_path)
        if not self._ready:
            conn.executescript(PLANNER_SCHEMA)
            conn.commit()
            self._ready = True
        return conn

    # ------------------------------------------------------------- runs
    def save_run(self, plan: Plan, brief: Any, cards: Sequence[ToolCard]) -> str:
        run_id = plan.run_id or uuid.uuid4().hex[:16]
        plan.run_id = run_id
        now = time.time()
        row = {
            "id": run_id, "demande": plan.demande[:4000],
            "objectif": plan.objectif[:500], "langue": plan.langue,
            "mode": plan.mode,
            "brief_json": json.dumps(_brief_public(brief), ensure_ascii=False),
            "cards_json": json.dumps([c.id for c in cards], ensure_ascii=False),
            "candidates_json": json.dumps(plan.candidates, ensure_ascii=False),
            "plan_json": json.dumps(plan.public(), ensure_ascii=False),
            "score": float(plan.score), "source": plan.source,
            "errors_json": json.dumps(plan.errors, ensure_ascii=False),
            "repairs": int(plan.repairs), "calls": int(plan.calls),
            "seconds": float(plan.seconds), "recipe_id": plan.recipe_id,
            "status": "planned", "outcome": "", "created": now, "updated": now,
        }
        columns = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        try:
            conn = self._conn()
            conn.execute(f"INSERT OR REPLACE INTO plan_runs({columns}) VALUES({marks})",
                         tuple(row.values()))
            conn.commit()
            conn.close()
        except Exception as exc:  # noqa: BLE001 — une trace en échec ne bloque pas
            self.last_error = f"save_run: {type(exc).__name__}: {exc}"
        return run_id

    def update_run(self, run_id: str, **fields: Any) -> None:
        if not run_id or not fields:
            return
        try:
            conn = self._conn()
            sets = ", ".join(f"{k}=?" for k in fields)
            conn.execute(f"UPDATE plan_runs SET {sets}, updated=? WHERE id=?",
                         (*fields.values(), time.time(), run_id))
            conn.commit()
            conn.close()
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"update_run: {type(exc).__name__}: {exc}"

    # ---------------------------------------------------------- recettes
    def find_recipe(self, signature: str) -> Optional[Dict[str, Any]]:
        try:
            conn = self._conn()
            row = conn.execute(
                "SELECT * FROM plan_recipes WHERE signature=? "
                "ORDER BY successes DESC, score DESC LIMIT 1", (signature,)).fetchone()
            conn.close()
        except Exception:  # noqa: BLE001
            return None
        if not row:
            return None
        data = dict(row)
        try:
            data["plan"] = json.loads(data.pop("plan_json") or "{}")
        except Exception:  # noqa: BLE001
            return None
        return data

    def save_recipe(self, plan: Plan, signature: str, livrables: Sequence[Dict[str, str]],
                    tool_ids: Sequence[str]) -> str:
        recipe_id = hashlib.sha256(
            f"{signature}|{plan.objectif}|{json.dumps(plan.compact(), sort_keys=True)}"
            .encode("utf-8")).hexdigest()[:16]
        now = time.time()
        try:
            conn = self._conn()
            row = conn.execute("SELECT uses, successes, failures, created FROM plan_recipes "
                               "WHERE id=?", (recipe_id,)).fetchone()
            if row:
                conn.execute("UPDATE plan_recipes SET uses=uses+1, score=?, updated=? "
                             "WHERE id=?", (float(plan.score), now, recipe_id))
            else:
                conn.execute(
                    "INSERT INTO plan_recipes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (recipe_id, signature, plan.objectif[:500], plan.langue,
                     json.dumps(list(livrables), ensure_ascii=False),
                     json.dumps(plan.compact(), ensure_ascii=False),
                     json.dumps(list(tool_ids), ensure_ascii=False),
                     1, 0, 0, float(plan.score), now, now))
            conn.commit()
            conn.close()
        except Exception:  # noqa: BLE001
            return ""
        return recipe_id

    def bump_recipe(self, recipe_id: str, success: bool) -> None:
        if not recipe_id:
            return
        column = "successes" if success else "failures"
        try:
            conn = self._conn()
            conn.execute(f"UPDATE plan_recipes SET {column}={column}+1, updated=? "
                         "WHERE id=?", (time.time(), recipe_id))
            conn.commit()
            conn.close()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------- état
    def stats(self) -> Dict[str, Any]:
        """Compteurs réels de la mémoire de plans (aucune estimation)."""
        try:
            conn = self._conn()
            runs = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(status='done'),0), "
                "COALESCE(AVG(score),0), COALESCE(SUM(calls),0) FROM plan_runs"
            ).fetchone()
            by_source = dict(conn.execute(
                "SELECT source, COUNT(*) FROM plan_runs GROUP BY source").fetchall())
            recipes = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(uses),0), COALESCE(SUM(successes),0), "
                "COALESCE(SUM(failures),0) FROM plan_recipes").fetchone()
            conn.close()
            return {
                "runs": int(runs[0] or 0), "done": int(runs[1] or 0),
                "avg_score": round(float(runs[2] or 0), 3),
                "calls": int(runs[3] or 0),
                "by_source": {str(k): int(v) for k, v in by_source.items()},
                "recipes": int(recipes[0] or 0), "recipe_uses": int(recipes[1] or 0),
                "recipe_successes": int(recipes[2] or 0),
                "recipe_failures": int(recipes[3] or 0),
                "error": self.last_error,
            }
        except Exception as exc:  # noqa: BLE001 — l'état ne doit rien casser
            return {"error": f"{type(exc).__name__}: {exc}"}


def _brief_public(brief: Any) -> Dict[str, Any]:
    if brief is None:
        return {}
    if hasattr(brief, "public"):
        return brief.public()
    return dict(brief) if isinstance(brief, dict) else {}


def signature_of(brief: Any, files: Sequence[str] = ()) -> str:
    """Signature stable d'une demande : objectif + livrables + fichiers joints.

    Les fichiers entrent dans la signature : une recette « extraire le texte du
    PDF » ne doit jamais réutiliser le chemin d'un AUTRE PDF.
    """
    if brief is None:
        return ""
    obj = getattr(brief, "objectif", "") or (brief.get("objectif", "") if isinstance(brief, dict) else "")
    livrables = getattr(brief, "livrables", None) or (
        brief.get("livrables") if isinstance(brief, dict) else []) or []
    kinds = sorted({f"{_g(item, 'kind')}/{_g(item, 'format')}" for item in livrables})
    joined = ",".join(sorted(Path(str(f)).name.lower() for f in files if str(f).strip()))
    raw = normalize(obj) + "|" + ",".join(kinds) + "|" + joined
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _g(item: Any, key: str) -> str:
    if isinstance(item, dict):
        return str(item.get(key) or "")
    return str(getattr(item, key, "") or "")


# --------------------------------------------------------------------------
# Validation (le cœur : tout est vérifié par du code)
# --------------------------------------------------------------------------

def _walk_refs(value: Any) -> List[str]:
    refs: List[str] = []
    if isinstance(value, str):
        refs.extend(match.group(1) for match in REF_RE.finditer(value))
    elif isinstance(value, dict):
        for item in value.values():
            refs.extend(_walk_refs(item))
    elif isinstance(value, list):
        for item in value:
            refs.extend(_walk_refs(item))
    return refs


def _iter_strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _iter_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_strings(item)


REF_ALIASES = {
    "chemin": "path", "fichier": "path", "file": "path",
    "lien": "url", "link": "url",
    "texte": "text", "contenu": "text", "content": "text", "output": "text",
}


def resolve_refs(value: Any, outputs: Dict[str, Dict[str, str]]) -> Any:
    """Résout ``{{t3.output.chemin}}`` depuis les sorties déjà produites.

    Une référence inconnue reste **littérale** : l'appelant la détecte avant
    exécution et échoue explicitement. Jamais une valeur vide ou inventée.
    """
    if isinstance(value, str):
        def _sub(match: re.Match) -> str:
            task_id, key = match.group(1), match.group(2) or ""
            produced = outputs.get(task_id) or {}
            if not produced:
                return match.group(0)
            if not key:
                for candidate in ("text", "output", "path"):
                    if produced.get(candidate):
                        return str(produced[candidate])
                return match.group(0)
            if key in produced and produced[key] not in (None, ""):
                return str(produced[key])
            alias = REF_ALIASES.get(key, "")
            if alias and produced.get(alias):
                return str(produced[alias])
            return match.group(0)
        return REF_RE.sub(_sub, value)
    if isinstance(value, dict):
        return {k: resolve_refs(v, outputs) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve_refs(v, outputs) for v in value]
    return value


def validate_plan(tasks: Sequence[Task], *, available: Sequence[str],
                  actions_irreversibles: bool = False,
                  max_tasks: int = 10,
                  cards: Optional[Sequence[Any]] = None) -> Tuple[List[str], List[str]]:
    """Erreurs bloquantes + avertissements. Un plan avec erreurs ne s'exécute pas."""
    errors: List[str] = []
    warnings: List[str] = []
    ids: List[str] = [t.id for t in tasks]
    available_set = set(available)
    by_card: Dict[str, Any] = {}
    for card in cards or []:
        card_id = getattr(card, "id", None) or (
            card.get("id") if isinstance(card, dict) else "")
        if card_id:
            by_card[str(card_id)] = card

    if not tasks:
        return ["plan vide : aucune tâche"], warnings
    if len(tasks) > max_tasks:
        errors.append(f"{len(tasks)} tâches : le maximum est {max_tasks}")
    if len(set(ids)) != len(ids):
        errors.append("identifiants de tâche en double")
    for task in tasks:
        if not ID_RE.match(task.id or ""):
            errors.append(f"identifiant invalide '{task.id}' (attendu t1, t2, ...)")

    known = set(ids)
    for task in tasks:
        prefix = f"{task.id}: "
        if task.kind not in KINDS:
            errors.append(prefix + f"kind '{task.kind}' inconnu (tool|generate|tool_fill)")
        if task.kind in ("tool", "tool_fill"):
            if not task.tool:
                errors.append(prefix + "tool manquant pour une tâche " + task.kind)
            elif task.tool not in available_set:
                errors.append(prefix + f"outil '{task.tool}' absent des cartes proposées")
        if task.kind == "generate" and not (task.prompt or task.args.get("prompt")):
            errors.append(prefix + "generate sans prompt")
        if task.kind == "tool_fill" and not task.tool:
            errors.append(prefix + "tool_fill sans outil imposé")
        if task.risk not in RISKS:
            errors.append(prefix + f"risk '{task.risk}' inconnu")
        if task.risk == "irreversible":
            if not task.approval:
                errors.append(prefix + "action irréversible sans approval=true")
            if not actions_irreversibles:
                warnings.append(prefix + "action irréversible alors que le brief n'en prévoit pas")
        try:
            delay = int(task.max_delay_s)
        except (TypeError, ValueError):
            delay = 0
        if delay < 5 or delay > 1800:
            errors.append(prefix + f"max_delay_s={task.max_delay_s} hors bornes (5..1800)")
        if not task.outputs:
            errors.append(prefix + "aucune sortie déclarée dans outputs")
        for dep in task.dependences:
            if dep not in known:
                errors.append(prefix + f"dépendance '{dep}' inexistante")
            if dep == task.id:
                errors.append(prefix + "dépend de elle-même")
        # critère de réussite
        check = task.success or {}
        kind = str(check.get("kind") or "")
        if not kind:
            errors.append(prefix + "success sans 'kind'")
        elif kind not in CHECKS:
            errors.append(prefix + f"critère '{kind}' inconnu")
        else:
            for needed in CHECKS[kind]["requires"]:
                if check.get(needed) in (None, ""):
                    errors.append(prefix + f"critère '{kind}' sans '{needed}'")
            if kind == "always":
                warnings.append(prefix + "critère 'always' : aucune vérification réelle")
        # références : uniquement vers des tâches déjà déclarées en dépendance
        for ref in _walk_refs({"args": task.args, "success": task.success,
                               "fallback": task.fallback}):
            if ref not in known:
                errors.append(prefix + f"référence {{{{{ref}.output}}}} vers une tâche inconnue")
            elif ref not in task.dependences:
                errors.append(prefix + f"référence à '{ref}' absente de dependences")
        if task.kind == "tool" and task.fallback.get("kind") not in (None, "", "skip", "tool"):
            errors.append(prefix + "fallback de kind inconnu (tool|skip)")
        if task.fallback.get("kind") == "tool":
            fb_tool = str(task.fallback.get("tool") or "")
            if not fb_tool:
                errors.append(prefix + "fallback 'tool' sans tool")
            elif fb_tool not in available_set:
                errors.append(prefix + f"fallback '{fb_tool}' absent des cartes")
        # arguments : types/énumérations réels de la carte (jamais une valeur
        # inventée transmise à un service) ; un `tool_fill` les remplit lui-même.
        card = by_card.get(task.tool)
        if card is not None and task.kind == "tool":
            inputs = getattr(card, "inputs", None)
            if inputs is None and isinstance(card, dict):
                inputs = card.get("inputs") or []
            given = dict(task.args or {})
            for spec in inputs or []:
                name = str(spec.get("name") or "")
                if not name:
                    continue
                value = given.get(name)
                if value in (None, "") and spec.get("required"):
                    errors.append(prefix + f"argument requis '{name}' absent")
                    continue
                enum = spec.get("enum") or []
                if enum and isinstance(value, str) and not REF_RE.search(value):
                    if value not in [str(e) for e in enum]:
                        errors.append(
                            prefix + f"argument '{name}'='{value}' invalide : "
                            f"valeurs autorisées {'|'.join(str(e) for e in enum[:6])}")

    # cycles (tri topologique)
    graph = {t.id: [d for d in t.dependences if d in known] for t in tasks}
    state: Dict[str, int] = {}

    def _visit(node: str) -> bool:
        mark = state.get(node, 0)
        if mark == 1:
            return False
        if mark == 2:
            return True
        state[node] = 1
        for dep in graph.get(node, []):
            if not _visit(dep):
                return False
        state[node] = 2
        return True

    for node in graph:
        if not _visit(node):
            errors.append(f"cycle de dépendances autour de '{node}'")
            break

    return errors, warnings


# --------------------------------------------------------------------------
# Notation
# --------------------------------------------------------------------------

def _coverage(plan: Plan, brief: Any) -> float:
    livrables = getattr(brief, "livrables", None) or (
        brief.get("livrables") if isinstance(brief, dict) else []) or []
    if not livrables:
        return 0.6
    kinds = {str(_g(item, "kind")).lower() for item in livrables}
    formats = {str(_g(item, "format")).lower() for item in livrables}
    produced = set()
    for task in plan.tasks:
        for name, typ in (task.outputs or {}).items():
            produced.add(str(typ).lower())
            produced.add(str(name).lower())
        if task.tool:
            produced.add(task.tool.lower())
    hits = 0
    for kind in kinds:
        alias = {"video": {"file", "mp4"}, "image": {"file", "png", "jpg"},
                 "audio": {"file", "mp3", "wav"}, "code": {"file", "text", "py"},
                 "donnees": {"json", "file", "csv"}, "fichier": {"file"},
                 "texte": {"text", "file", "md"}, "lien": {"url"}}.get(kind, set())
        if kind in produced or (alias & produced):
            hits += 1
    for fmt in formats:
        if fmt in produced or any(fmt in p for p in produced):
            hits += 1
    total = len(kinds) + len(formats)
    return min(1.0, hits / total) if total else 0.6


def score_plan(plan: Plan, brief: Any, cards: Sequence[ToolCard]) -> float:
    if plan.errors:
        return 0.0
    n = max(1, len(plan.tasks))
    coverage = _coverage(plan, brief)
    compactness = 1.0 - min(1.0, max(0, len(plan.tasks) - 3) / 8.0)
    fallbacks = sum(1 for t in plan.tasks if t.fallback) / n
    checks = sum(1 for t in plan.tasks
                 if str((t.success or {}).get("kind") or "") not in ("", "always")) / n
    reversibility = sum(1 for t in plan.tasks if t.risk != "irreversible") / n
    tool_match = sum(1 for t in plan.tasks
                     if t.kind == "generate" or t.tool in {c.id for c in cards}) / n
    value = (0.32 * coverage + 0.18 * compactness + 0.14 * fallbacks
             + 0.16 * checks + 0.10 * reversibility + 0.10 * tool_match)
    return round(min(1.0, max(0.0, value)), 4)


# --------------------------------------------------------------------------
# Parsing des réponses du modèle
# --------------------------------------------------------------------------

def _task_from(data: Dict[str, Any], index: int, cards: Dict[str, ToolCard]) -> Task:
    task_id = str(data.get("id") or f"t{index}").strip()
    if not ID_RE.match(task_id):
        task_id = f"t{index}"
    tool = str(data.get("tool") or "").strip()
    outputs = data.get("outputs")
    if isinstance(outputs, list):
        outputs = {str(x): "text" for x in outputs if x}
    if not isinstance(outputs, dict) or not outputs:
        outputs = {"output": "file" if tool else "text"}
    success = data.get("success") if isinstance(data.get("success"), dict) else {}
    if not success:
        success = {"kind": "non_empty"}
    fallback = data.get("fallback") if isinstance(data.get("fallback"), dict) else {}
    if isinstance(data.get("fallback"), str) and data["fallback"]:
        fallback = {"kind": "tool", "tool": str(data["fallback"])}
    risk = str(data.get("risk") or "").strip()
    if risk not in RISKS:
        risk = cards[tool].risk if tool in cards else "read"
    try:
        delay = int(data.get("max_delay_s") or 120)
    except (TypeError, ValueError):
        delay = 120
    return Task(
        id=task_id,
        kind=str(data.get("kind") or ("tool" if tool else "generate")).strip(),
        title=str(data.get("title") or data.get("titre") or tool or task_id)[:160],
        tool=tool,
        args=dict(data.get("args") or {}),
        dependences=[str(d) for d in (data.get("dependences") or data.get("depends_on") or [])],
        outputs={str(k): str(v) for k, v in outputs.items()},
        success=success,
        fallback=fallback,
        risk=risk,
        max_delay_s=delay,
        approval=bool(data.get("approval")),
        prompt=str(data.get("prompt") or (data.get("args") or {}).get("prompt") or "")[:4000],
    )


def _tasks_from(payload: Any, cards: Sequence[ToolCard]) -> List[Task]:
    if isinstance(payload, dict):
        raw = payload.get("taches") or payload.get("tasks") or []
    else:
        raw = payload or []
    by_id = {c.id: c for c in cards}
    tasks: List[Task] = []
    for index, item in enumerate(raw if isinstance(raw, list) else [], 1):
        if isinstance(item, dict):
            tasks.append(_task_from(item, index, by_id))
    # renumérotation stable : les identifiants doivent être t1..tN et l'ordre
    # des dépendances remappé (le modèle peut produire t3 avant t1).
    mapping = {t.id: f"t{i}" for i, t in enumerate(tasks, 1)}
    for task in tasks:
        task.dependences = [mapping[d] for d in task.dependences if d in mapping]
        task.id = mapping[task.id]
        task.args = _remap_refs(task.args, mapping)
        task.success = _remap_refs(task.success, mapping)
        task.fallback = _remap_refs(task.fallback, mapping)
    return tasks


def _remap_refs(value: Any, mapping: Dict[str, str]) -> Any:
    if isinstance(value, str):
        def _sub(match: re.Match) -> str:
            task_id, key = match.group(1), match.group(2)
            new_id = mapping.get(task_id, task_id)
            return "{{" + new_id + ".output" + ("." + key if key else "") + "}}"
        return REF_RE.sub(_sub, value)
    if isinstance(value, dict):
        return {k: _remap_refs(v, mapping) for k, v in value.items()}
    if isinstance(value, list):
        return [_remap_refs(v, mapping) for v in value]
    return value


# --------------------------------------------------------------------------
# Moteur
# --------------------------------------------------------------------------

class PlanEngine:
    """1–3 plans candidats → validation → notation → critique → réparation."""

    def __init__(self, config: Optional[Dict[str, Any]], llm: StrongLLM,
                 selector: Optional[CardSelector] = None,
                 plan_store: Optional[PlanStore] = None) -> None:
        self.config = config or {}
        self.llm = llm
        self.selector = selector or CardSelector(config=self.config)
        self.store = plan_store or PlanStore()
        self.settings = settings_for(self.config)

    # -------------------------------------------------------------- prompts
    def _plan_messages(self, brief: Any, cards: Sequence[ToolCard], variant: str,
                       feedback: Sequence[str] = (),
                       files: Sequence[str] = ()) -> List[Dict[str, str]]:
        b = _brief_public(brief)
        angles = {
            "direct": "Variante A : le chemin le plus direct, le moins de tâches possible.",
            "robuste": "Variante B : chaque étape critique a un repli explicite.",
            "court": "Variante C : version minimale — uniquement les tâches indispensables.",
        }
        system = (
            "Tu es le PLANIFICATEUR d'un système d'exécution. Tu produis un plan de "
            "tâches atomiques exécutables par un petit modèle ou par du code. Tu ne "
            "discutes pas, tu ne réponds pas à la demande : tu la planifies. "
            "Réponds UNIQUEMENT par un objet JSON valide, sans texte autour."
        )
        user = (
            f"{angles.get(variant, angles['direct'])}\n\n"
            f"BRIEF (ce que l'utilisateur veut) :\n{json.dumps(b, ensure_ascii=False)}\n\n"
            f"FICHIERS FOURNIS (chemins réels, à recopier tels quels) :\n"
            + ("\n".join(f"- {p}" for p in files) if files else "- aucun") + "\n\n"
            f"CAPACITÉS DISPONIBLES (les seules autorisées) :\n{cards_prompt(cards)}\n\n"
            f"CRITÈRES DE RÉUSSITE AUTORISÉS :\n"
            + "\n".join(f"- {k} : {v['doc']}" for k, v in CHECKS.items()) + "\n\n"
            f"{_RULES}\n\n"
            f"FORMAT D'UNE TÂCHE :\n{_TASK_SHAPE}\n\n"
            'Réponse attendue : {"taches": [ ... ], "notes": "une phrase sur le choix"}'
        )
        if feedback:
            user += ("\n\nCORRECTION OBLIGATOIRE — ton plan précédent a été refusé. "
                     "Corrige EXACTEMENT ces fautes, sans en créer d'autres :\n"
                     + "\n".join(f"- {e}" for e in feedback[:20]))
        return [{"role": "system", "content": system},
                {"role": "user", "content": user}]

    def _critique_messages(self, brief: Any, candidates: Sequence[Plan]) -> List[Dict[str, str]]:
        compact = []
        for index, plan in enumerate(candidates, 1):
            compact.append({"n": index, "score": plan.score,
                            "source": plan.source,
                            "taches": [t.compact() for t in plan.tasks]})
        system = ("Tu es le CRITIQUE d'un planificateur. Tu compares des plans déjà "
                  "validés par le code. Tu ne réécris pas les plans. Réponds "
                  "UNIQUEMENT un objet JSON valide.")
        user = (
            f"BRIEF :\n{json.dumps(_brief_public(brief), ensure_ascii=False)}\n\n"
            f"PLANS VALIDES :\n{json.dumps(compact, ensure_ascii=False)}\n\n"
            "Réponds : {\"classement\": [numéros du meilleur au moins bon], "
            "\"problemes\": [{\"plan\": n, \"tache\": \"t2\", \"probleme\": \"...\", "
            "\"gravite\": \"basse|moyenne|haute\"}], \"choix\": n, "
            "\"justification\": \"2 phrases\"}.\n"
            "Critères : couverture des livrables, atomicité, critères vérifiables, "
            "risque minimal, nombre de tâches raisonnable."
        )
        return [{"role": "system", "content": system},
                {"role": "user", "content": user}]

    def _patch_messages(self, plan: Plan, failed: Task, error: str,
                        observation: str, cards: Sequence[ToolCard]) -> List[Dict[str, str]]:
        system = ("Tu es le PLANIFICATEUR. Une tâche a échoué. Tu renvoies uniquement "
                  "les tâches à changer (ou `retire`) pour corriger CE plan, sans le "
                  "réécrire entièrement. Réponds UNIQUEMENT un objet JSON valide.")
        user = (
            f"PLAN ACTUEL :\n{json.dumps(plan.compact(), ensure_ascii=False)}\n\n"
            f"TÂCHE EN ÉCHEC : {failed.id} ({failed.tool or failed.kind})\n"
            f"ERREUR EXACTE : {error[:1200]}\n"
            f"OBSERVATION : {observation[:1200] or 'aucune'}\n\n"
            f"CAPACITÉS DISPONIBLES :\n{cards_prompt(cards)}\n\n"
            f"{_RULES}\n\nFORMAT D'UNE TÂCHE :\n{_TASK_SHAPE}\n\n"
            'Réponse attendue : {"taches": [ ...tâches nouvelles ou corrigées... ], '
            '"retire": ["t3"], "notes": "ce que tu corriges"}'
        )
        return [{"role": "system", "content": system},
                {"role": "user", "content": user}]

    # ------------------------------------------------------------- candidats
    async def _candidate(self, brief: Any, cards: Sequence[ToolCard],
                         variant: str, feedback: Sequence[str] = (),
                         temperature: float = 0.2,
                         files: Sequence[str] = ()) -> Optional[Plan]:
        try:
            payload = await self.llm.json(
                "plan", self._plan_messages(brief, cards, variant, feedback, files),
                {"taches": {"type": "list", "min_items": 1},
                 "notes": {"type": "str", "req": False, "max_len": 400}},
                temperature=temperature, max_tokens=2400,
                purpose=f"plan-{variant}", max_attempts=2)
        except (ModelUnavailable, BudgetExceeded) as exc:
            return None
        tasks = _tasks_from(payload, cards)
        plan = Plan(demande=str(getattr(brief, "demande", "") or ""),
                    objectif=str(getattr(brief, "objectif", "") or ""),
                    langue=str(getattr(brief, "langue", "fr") or "fr"),
                    tasks=tasks)
        attached = _attach_files(tasks, files, cards)
        if attached:
            plan.notes.append(f"{attached} chemin(s) de fichier rattaché(s) aux "
                              "fichiers réellement fournis")
        notes = payload.get("notes") if isinstance(payload, dict) else ""
        if notes:
            plan.notes.append(str(notes)[:400])
        return plan

    def _check(self, plan: Plan, cards: Sequence[ToolCard], brief: Any) -> None:
        plan.errors, plan.warnings = validate_plan(
            plan.tasks, available=[c.id for c in cards],
            actions_irreversibles=bool(getattr(brief, "actions_irreversibles", False)),
            cards=cards)
        plan.score = score_plan(plan, brief, cards)

    async def _repair(self, plan: Plan, cards: Sequence[ToolCard], brief: Any,
                      max_repairs: int, files: Sequence[str] = ()) -> Plan:
        """Réparation guidée : on renvoie les fautes exactes, pas un « réessaie »."""
        attempt = 0
        while plan.errors and attempt < max_repairs:
            attempt += 1
            feedback = list(plan.errors)
            candidate = await self._candidate(brief, cards, "direct", feedback,
                                              temperature=0.0, files=files)
            if candidate is None:
                break
            candidate.notes.extend(plan.notes)
            self._check(candidate, cards, brief)
            candidate.repairs = attempt
            if not candidate.errors:
                candidate.source = "llm+reparation"
                return candidate
            plan = candidate
        return plan

    # ------------------------------------------------------------------ API
    async def build(self, brief: Any, message: str = "",
                    files: Optional[Sequence[str]] = None,
                    cards: Optional[Selection] = None,
                    mode: str = "") -> Plan:
        """Plan validé pour un brief. Lève PlanError si rien d'exécutable."""
        t0 = time.time()
        used_before = self.llm.budget.used
        settings = settings_for(self.config, mode or self.settings.get("mode"))
        message = message or str(getattr(brief, "demande", "") or "")

        if getattr(brief, "needs_clarification", False):
            plan = Plan(demande=message, objectif=str(getattr(brief, "objectif", "")),
                        langue=str(getattr(brief, "langue", "fr")),
                        mode=str(settings["mode"]),
                        question=str(getattr(brief, "besoin_clarification", "")))
            plan.source = "clarification"
            return plan

        selection = cards or self.selector.select(
            message, brief=brief, files=list(files or []), limit=settings["cards"])
        if not selection.cards:
            raise PlanError("aucune capacité disponible : " + "; ".join(
                f"{e['id']} ({e['reason']})" for e in selection.excluded[:6]))
        card_list = selection.cards

        candidates: List[Plan] = []
        recipes_used: List[str] = []

        # 1. recette connue (même signature, déjà réussie) : réutilisée telle
        #    quelle, sans aucun appel LLM — mais re-validée par le code, car les
        #    cartes disponibles ont pu changer depuis.
        signature = signature_of(brief, files or [])
        recipe = self.store.find_recipe(signature) if signature else None
        if recipe and (recipe.get("successes") or 0) > 0:
            try:
                tasks = _tasks_from(recipe["plan"], card_list)
                if tasks:
                    _attach_files(tasks, files or [], card_list)
                    reused = Plan(demande=message,
                                  objectif=str(getattr(brief, "objectif", "") or ""),
                                  langue=str(getattr(brief, "langue", "fr")),
                                  tasks=tasks, source="recette",
                                  recipe_id=str(recipe.get("id") or ""),
                                  mode=str(settings["mode"]))
                    reused.notes.append(
                        f"recette réutilisée ({recipe.get('successes')} succès, "
                        f"aucun appel LLM)")
                    self._check(reused, card_list, brief)
                    if not reused.errors:
                        reused.seconds = time.time() - t0
                        reused.calls = self.llm.budget.used - used_before
                        self.store.bump_recipe(reused.recipe_id, True)
                        self.store.save_run(reused, brief, card_list)
                        return reused
            except Exception as exc:  # noqa: BLE001 — recette illisible : on replanifie
                self.store.last_error = f"recette: {type(exc).__name__}: {exc}"

        # 2. plans neufs (variantes)
        variants = ["direct", "robuste", "court"][:max(1, int(settings["candidates"]))]
        temperatures = settings["temperatures"]
        for index, variant in enumerate(variants):
            plan = await self._candidate(brief, card_list, variant,
                                         temperature=temperatures[min(index, len(temperatures) - 1)],
                                         files=files or [])
            if plan is None:
                continue
            self._check(plan, card_list, brief)
            candidates.append(plan)

        if not candidates:
            return await self._degrade(message, brief, files, selection, settings, t0,
                                       "aucun modèle fort n'a produit de plan")

        # 3. réparation du meilleur candidat invalide
        valid = [p for p in candidates if not p.errors]
        if not valid:
            best = max(candidates, key=lambda p: p.score)
            repaired = await self._repair(best, card_list, brief,
                                          max(0, int(settings["max_repairs"])),
                                          files=files or [])
            if not repaired.errors:
                candidates.append(repaired)
                valid = [repaired]
            else:
                # dernière chance : un jeu de cartes plus large
                wide = self.selector.select(message, brief=brief,
                                            files=list(files or []),
                                            limit=max(24, settings["cards"] * 2))
                wide_valid = [p for p in (repaired,) if p.errors]
                if wide_valid:
                    again = await self._repair(repaired, wide.cards, brief, 1,
                                               files=files or [])
                    self._check(again, wide.cards, brief)
                    if not again.errors:
                        card_list = wide.cards
                        candidates.append(again)
                        valid = [again]

        if not valid:
            detail = " | ".join((candidates[0].errors or ["inconnu"])[:6])
            return await self._degrade(message, brief, files, selection, settings, t0,
                                       f"plan invalide après réparation : {detail}")

        # 4. critique (uniquement sur des plans valides)
        valid.sort(key=lambda p: -p.score)
        chosen = valid[0]
        critique: Dict[str, Any] = {}
        if len(valid) > 1:
            try:
                critique = await self.llm.json(
                    "critic", self._critique_messages(brief, valid),
                    {"classement": {"type": "list", "min_items": 1},
                     "problemes": {"type": "list", "req": False},
                     "choix": {"type": "int", "req": False},
                     "justification": {"type": "str", "req": False, "max_len": 500}},
                    temperature=0.1, max_tokens=900, purpose="critique",
                    max_attempts=2)
            except (ModelUnavailable, BudgetExceeded):
                critique = {}
            order: List[int] = []
            for item in (critique.get("classement") or []):
                try:
                    number = int(item)
                except (TypeError, ValueError):
                    continue
                if 1 <= number <= len(valid):
                    order.append(number - 1)
            pick = critique.get("choix")
            try:
                pick_index = int(pick) - 1 if pick is not None else None
            except (TypeError, ValueError):
                pick_index = None
            if pick_index is not None and 0 <= pick_index < len(valid):
                chosen = valid[pick_index]
            elif order:
                chosen = valid[order[0]]

        chosen.mode = str(settings["mode"])
        chosen.critique = critique if isinstance(critique, dict) else {}
        chosen.candidates = [
            {"n": i, "source": p.source, "score": p.score,
             "tasks": len(p.tasks), "valid": not p.errors,
             "tools": [t.tool for t in p.tasks if t.tool]}
            for i, p in enumerate(candidates, 1)]
        chosen.seconds = time.time() - t0
        chosen.calls = self.llm.budget.used - used_before
        chosen.demande = message

        if chosen.source in ("llm", "llm+reparation") and not chosen.recipe_id:
            chosen.recipe_id = self.store.save_recipe(
                chosen, signature, getattr(brief, "livrables", []) or [],
                [t.tool for t in chosen.tasks if t.tool])
        self.store.save_run(chosen, brief, card_list)
        return chosen
    # --------------------------------------------------------------- repli
    async def _degrade(self, message: str, brief: Any, files: Optional[Sequence[str]],
                       selection: Selection, settings: Dict[str, Any], t0: float,
                       reason: str) -> Plan:
        """Repli déterministe (planner historique) — jamais un plan inventé."""
        if not settings.get("local_fallback", True):
            raise PlanError(reason)
        legacy = legacy_planner.plan(message, files=list(files or []))
        plan = Plan(demande=message,
                    objectif=str(getattr(brief, "objectif", "") or ""),
                    langue=str(getattr(brief, "langue", "fr") or "fr"),
                    mode=str(settings["mode"]))
        plan.source = "deterministe"
        plan.notes.append(f"repli déterministe : {reason}")
        if legacy.get("direct_answer"):
            plan.direct_answer = True
            plan.reply = str(legacy.get("reply") or "")
            plan.question = str(legacy.get("question") or "")
            plan.seconds = time.time() - t0
            return plan
        if legacy.get("question") and not legacy.get("steps"):
            plan.question = str(legacy["question"])
            plan.seconds = time.time() - t0
            return plan
        tasks: List[Task] = []
        id_map = {str(s.get("id")): f"t{i}"
                  for i, s in enumerate(legacy.get("steps") or [], 1)}
        for step in legacy.get("steps") or []:
            sid = str(step.get("id"))
            tool = str(step.get("tool") or "")
            card = next((c for c in selection.cards if c.id == tool), None)
            tasks.append(Task(
                id=id_map.get(sid, f"t{len(tasks) + 1}"),
                kind="tool", title=tool or sid, tool=tool,
                args=dict(step.get("args") or {}),
                dependences=[id_map.get(d, d) for d in (step.get("depends_on") or [])],
                outputs={"output": "text"},
                success={"kind": "non_empty"},
                fallback=({"kind": "tool", "tool": str(step["fallback"][0]["tool"]),
                           "args": dict(step["fallback"][0].get("args") or {})}
                          if step.get("fallback") else {"kind": "skip"}),
                risk=(card.risk if card else "read"),
                max_delay_s=int(step.get("timeout") or 180) or 180))
        plan.tasks = tasks
        available = {c.id for c in selection.cards} | {t.tool for t in tasks if t.tool}
        plan.errors, plan.warnings = validate_plan(
            tasks, available=sorted(available),
            actions_irreversibles=bool(getattr(brief, "actions_irreversibles", False)))
        plan.score = score_plan(plan, brief, selection.cards)
        plan.seconds = time.time() - t0
        plan.calls = 0
        if plan.errors:
            raise PlanError(f"{reason} ; repli déterministe invalide : "
                            + " | ".join(plan.errors[:4]))
        self.store.save_run(plan, brief, selection.cards)
        return plan

    # ------------------------------------------------------------ correctif
    async def patch(self, plan: Plan, failed_id: str, error: str,
                    observation: str = "", cards: Optional[Selection] = None,
                    max_patches: int = 0) -> Plan:
        """Correctif ciblé après l'échec d'UNE tâche (pas un nouveau plan)."""
        failed = plan.task(failed_id)
        if failed is None:
            raise PlanError(f"tâche inconnue : {failed_id}")
        limit = max_patches or int(self.settings.get("max_patches") or 2)
        if plan.repairs >= limit:
            raise PlanError(f"limite de {limit} correctifs atteinte pour ce plan")
        selection = cards or self.selector.select(
            plan.demande, brief={"objectif": plan.objectif},
            limit=max(20, self.settings["cards"]))
        payload = await self.llm.json(
            "plan", self._patch_messages(plan, failed, error, observation, selection.cards),
            {"taches": {"type": "list", "req": False},
             "retire": {"type": "list", "req": False},
             "notes": {"type": "str", "req": False, "max_len": 400}},
            temperature=0.1, max_tokens=1800, purpose="correctif", max_attempts=2)
        new_tasks = _tasks_from(payload, selection.cards)
        retire = {str(x) for x in (payload.get("retire") or [])}
        kept = [t for t in plan.tasks if t.id not in retire and t.id != failed_id]
        merged = kept + new_tasks
        patched = Plan(demande=plan.demande, objectif=plan.objectif,
                       langue=plan.langue, mode=plan.mode, tasks=merged,
                       source="llm+correctif", run_id=plan.run_id,
                       recipe_id=plan.recipe_id, notes=list(plan.notes),
                       repairs=plan.repairs + 1)
        patched.notes.append(f"correctif après {failed_id}: {error[:200]}")
        note = payload.get("notes")
        if note:
            patched.notes.append(str(note)[:300])
        patched.errors, patched.warnings = validate_plan(
            merged, available=[c.id for c in selection.cards],
            actions_irreversibles=any(t.risk == "irreversible" for t in merged),
            cards=selection.cards)
        if patched.errors:
            raise PlanError("correctif invalide : " + " | ".join(patched.errors[:6]))
        patched.score = score_plan(patched, {"objectif": plan.objectif}, selection.cards)
        if plan.run_id:
            self.store.update_run(plan.run_id, plan_json=json.dumps(
                patched.public(), ensure_ascii=False), repairs=patched.repairs)
        return patched

    # -------------------------------------------------------------- résultat
    def record_outcome(self, plan: Plan, success: bool, detail: str = "") -> None:
        if plan.run_id:
            self.store.update_run(plan.run_id, status="done" if success else "failed",
                                  outcome=detail[:400])
        self.store.bump_recipe(plan.recipe_id, success)
