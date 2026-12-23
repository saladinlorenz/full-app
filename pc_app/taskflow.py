"""Orchestrateur de taches : une grande tache -> plan optionnel -> execution sequentielle.

Le modele local decide lui-meme :
1. si la tache merite une DECOMPOSITION en sous-taches (ou non : tache directe) ;
2. l'execution se fait UNE tache apres l'autre, chaque resultat alimentant la suivante ;
3. apres chaque tache, le modele peut AJOUTER une sous-tache ou en IGNORER une
   (le plan est vivant, pas une liste figee) ;
4. chaque sous-tache de type "rechercher" appelle le moteur web_search (extraits
   cites), les autres sont produites par le modele ;
5. une synthese finale (livrable) est generee et retournee au serveur, qui
   l'enregistre dans l'espace de travail.

API publique : TaskFlow (etat + run). Repli sans modele : tache directe unique.
Le decoupage entre en jeu avec un modele charge (plan via engine_complete).
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

import web_search
from deep_research import _safe_json, _Stop

# (prompt, timeout) -> texte brut du modele
LLM = Callable[[str, float], str]
# (requete) -> payload web_search.search()
WEB = Callable[[str], dict[str, Any]]

MAX_TASKS_DEFAULT = 6
BUDGET_DEFAULT = 420.0
MAX_RESULTS_PER_TASK = 6

# --------------------------------------------------------------------------- #
# Prompts
# --------------------------------------------------------------------------- #
_PLAN_PROMPT = """Tu es un interpr�teur d'intention et orchestrateur de taches.

�tape 1 -- D�tection de style (max 1 question si n�cessaire) :
D�termine le style souhaité par l'utilisateur parmi ces options :
  - "texte"     : reponse en langage naturel classique
  - "voix"     : reponse g�n�r�e en parole (TTS) -> preciser le ton si possible
  - "video_h"  : vid�o horizontale (16:9) pour pr�sentation / partage
  - "video_v"  : vid�o verticale (9:16) pour mobile / Stories
  - "code"     : extrait de code source (Python, JS, HTML, etc.)
  - "recherche": recherche d'informations sur le web / documentation
  - "autre"    : tout autre format (pr�sentation, diagramme, etc.)

Si le style n'est pas clairement exprim� dans le message, pose UNE SEULE question courte en une phrase :
  "Voulais-tu une reponse texte, une vid�o, du code ou autre chose ?"

Si l'utilisateur a d�j� donn� un indice (ex. "fais une vid�o", "�crit du code", "cherche sur le web"), utilise-le sans poser de question.

�tape 2 -- D�composition en taches (2-6 max) :
---
{task}
---
R�ponds UNIQUEMENT par un JSON :
{{"decompose": true, "style": "texte|voix|video_h|video_v|code|recherche|autre",
 "titre": "titre court", "objectif": "livrable attendu en une phrase",
 "taches": [{{"titre": "sous-tache 1", "detail": "ce qu'il faut faire", "type": "generer|rechercher"}}],
 "question": "optionnelle question � l'utilisateur ou vide si aucun doute",
 "style_confidence": 0.8}}

Regles :
- "decompose": false si la tache est d�j� simple et directe (une seule tache alors) ;
- 2 � 6 sous-taches maximum, ordre logique, chacune r�alisable en une reponse ;
- "rechercher" uniquement si l'information doit �tre trouv�e sur le web, sinon "generer" ;
- Si style = "voix", au moins une sous-tache doit contenir "enregistrer la voix off" ou "TTS" ;
- Si style = "video_h" ou "video_v", au moins une sous-tache doit contenir "exporter vid�o" ou "montage" ;
- Si style = "code", au moins une sous-tache doit contenir "�crire le code" ou "commenter"."""

_EXEC_PROMPT = """Tu realises la sous-tache {index}/{total} d'une grande tache.
Grande tache : {task}
Livrable attendu : {goal}
Sous-tache : {title}
Detail : {detail}
Resultats deja obtenus :
{done}
Reponds en Markdown (francais), faits et chiffres uniquement, concis (max 400 mots).
Si la tache demande une liste, un tableau ou du code, fournis-le directement."""

_EXEC_WEB_PROMPT = """Tu realises la sous-tache {index}/{total} d'une grande tache en t'appuyant sur des pages web.
Grande tache : {task}
Sous-tache : {title}
Extraits de sources (numerotes) :
{digest}
Resultats deja obtenus :
{done}
Reponds en Markdown (francais), concis (max 400 mots), cite les sources entre crochets [n].
N'ecris rien qui ne soit dans les extraits."""

_REVISE_PROMPT = """Tu orchestres une grande tache ({done_count}/{total} sous-taches realisees).
Grande tache : {task}
Dernier resultat obtenu :
{last}
Reponds UNIQUEMENT par un objet JSON :
{{"note": "resume en une phrase de ce qui est acquis",
  "ajouter": ["sous-tache supplementaire si quelque chose d'essentiel manque"],
  "ignorer": [numero (1-based) d'une sous-tache restante a abandonner]}}
Regles : "ajouter" au maximum 2 elements et seulement si vraiment necessaire,
sinon tableau vide ; "ignorer" pour couper court a une piste inutile."""

_FINAL_PROMPT = """Redige la synthese finale (Markdown, francais) de cette grande tache.
Tache : {task}
Objectif : {goal}
Deroule (resultats par sous-tache) :
{steps}
Rubriques : ## Resultat final, ## Points cles, ## Limites et suites possibles.
Factuel uniquement : n'ecris que ce qui a ete obtenu ci-dessus."""


# --------------------------------------------------------------------------- #
# Etat
# --------------------------------------------------------------------------- #
class TaskFlow:
    """Une session d'execution de grande tache : plan, taches, synthese."""

    def __init__(self, task: str, *, llm: LLM | None, web: WEB | None = None,
                 max_tasks: int = MAX_TASKS_DEFAULT, budget: float = BUDGET_DEFAULT) -> None:
        self.id = f"task-{int(time.time() * 1000)}"
        self.task = str(task or "").strip()[:800]
        self.llm = llm
        self.web = web
        self.max_tasks = max(1, min(10, int(max_tasks)))
        self.budget = max(60.0, min(900.0, float(budget)))
        self.cancel = threading.Event()
        self.lock = threading.Lock()
        self.events: list[dict[str, Any]] = []
        self.tasks: list[dict[str, Any]] = []
        self.state: dict[str, Any] = {
            "id": self.id,
            "task": self.task,
            "titre": "",
            "objectif": "",
            "mode": "",          # "direct" ou "planifie"
            "status": "pending",
            "current": "",
            "partial": False,
            "report": "",
            "error": "",
            "started": datetime.now(timezone.utc).isoformat(),
            "elapsed": 0.0,
        }
        self._started = time.monotonic()

    # -- evenements ------------------------------------------------------- #
    def emit(self, kind: str, **payload: Any) -> None:
        event = {"type": kind, "at": datetime.now(timezone.utc).isoformat(), **payload}
        with self.lock:
            self.events.append(event)
            if len(self.events) > 300:
                del self.events[:100]

    def checkpoint(self) -> None:
        if self.cancel.is_set():
            raise _Stop("cancelled")
        if time.monotonic() - self._started > self.budget:
            raise _Stop("budget")

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            state = dict(self.state)
            state["events"] = list(self.events)
            state["tasks"] = [dict(t) for t in self.tasks]
            state["elapsed"] = round(time.monotonic() - self._started, 1)
            state["done_count"] = sum(1 for t in self.tasks if t.get("status") == "done")
            state["total"] = len(self.tasks)
            return state

    def _llm(self, prompt: str, timeout: float) -> str:
        if self.llm is None:
            return ""
        try:
            return str(self.llm(prompt, timeout) or "")
        except Exception as exc:
            self.emit("warn", message=web_search._error_text(exc))
            return ""

    # -- etape 1 : plan --------------------------------------------------- #
    def _plan(self) -> None:
        self.checkpoint()
        self.emit("step", label="Analyse de la tache")
        data = _safe_json(self._llm(_PLAN_PROMPT.format(task=self.task, max_tasks=self.max_tasks),
                                    30.0)) or {}
        items = data.get("taches") if isinstance(data.get("taches"), list) else []
        for item in items:
            if not isinstance(item, dict) or len(self.tasks) >= self.max_tasks:
                continue
            title = re.sub(r"\s+", " ", str(item.get("titre") or item.get("title") or "")).strip()
            if not 2 <= len(title) <= 200:
                continue
            self.tasks.append({
                "id": len(self.tasks) + 1,
                "title": title,
                "detail": re.sub(r"\s+", " ", str(item.get("detail") or ""))[:300],
                "type": "rechercher" if str(item.get("type") or "").lower().startswith("rech")
                        else "generer",
                "status": "todo",
                "result": "",
            })
        if self.tasks:
            self.state["mode"] = "planifie" if bool(data.get("decompose", True)) else "direct"
        else:  # repli sans modele : tache directe
            self.state["mode"] = "direct"
            self.tasks.append({"id": 1, "title": self.task[:200], "detail": self.task,
                               "type": "rechercher" if self.web else "generer",
                               "status": "todo", "result": ""})
        self.state["titre"] = str(data.get("titre") or self.task)[:200]
        self.state["objectif"] = str(data.get("objectif") or "")[:300]
        self.emit("plan", mode=self.state["mode"], tasks=[t["title"] for t in self.tasks])

    # -- etape 2 : execution d'une tache ---------------------------------- #
    def _context(self) -> str:
        done = [f"- [{t['title']}] {(t.get('result') or '')[:600]}" for t in self.tasks
                if t.get("status") == "done"]
        return "\n".join(done) or "(aucun resultat precedent)"

    def _web_digest(self, query: str) -> tuple[str, list[dict[str, Any]]]:
        """Recherche web pour une sous-tache : (digest numerote, sources)."""
        if self.web is None:
            return "", []
        try:
            payload = self.web(query)
        except Exception as exc:
            self.emit("warn", message=web_search._error_text(exc))
            return "", []
        sources = list(payload.get("sources") or [])[:MAX_RESULTS_PER_TASK]
        lines: list[str] = []
        for index, source in enumerate(sources, 1):
            body = source.get("text") or source.get("excerpt") or source.get("snippet") or ""
            body = re.sub(r"\s+", " ", str(body))[:500]
            lines.append(f"[{index}] {source.get('title') or source.get('domain')} "
                         f"({source.get('domain', '')}) — {body}")
        return "\n".join(lines), sources

    def _execute(self, task: dict[str, Any], index: int, total: int) -> str:
        self.checkpoint()
        done = self._context()
        digest = ""
        sources: list[dict[str, Any]] = []
        if task.get("type") == "rechercher":
            query = f"{task['title']} {task.get('detail') or ''}".strip()[:300]
            digest, sources = self._web_digest(query)
            self.emit("web", index=index, query=query, sources=len(sources))
        if digest:
            text = self._llm(_EXEC_WEB_PROMPT.format(
                task=self.task, index=index, total=total, title=task["title"],
                digest=digest, done=done,
            ), 40.0)
            if not text:
                text = "## Extraits de sources\n\n" + digest
        else:
            text = self._llm(_EXEC_PROMPT.format(
                task=self.task, index=index, total=total, goal=self.state["objectif"],
                title=task["title"], detail=task.get("detail") or "", done=done,
            ), 45.0)
            if not text:
                text = (f"*(Sous-tache « {task['title']} » non developpee : modele ou recherche "
                        f"indisponibles.)*")
        task["sources"] = [{"title": s.get("title") or "", "url": s.get("url") or "",
                            "domain": s.get("domain") or ""} for s in sources]
        return text.strip()[:8000]

    # -- etape 3 : revision vivante du plan -------------------------------- #
    def _revise(self, done_count: int) -> None:
        self.checkpoint()
        if len(self.tasks) >= self.max_tasks:
            return
        last = (self.tasks[done_count - 1].get("result") or "")[:800] if done_count else ""
        data = _safe_json(self._llm(_REVISE_PROMPT.format(
            task=self.task, done_count=done_count, total=len(self.tasks), last=last or "(aucun)",
        ), 25.0)) or {}
        added = 0
        for item in (data.get("ajouter") or []) if isinstance(data.get("ajouter"), list) else []:
            if not isinstance(item, str) or len(self.tasks) >= self.max_tasks:
                continue
            title = re.sub(r"\s+", " ", item).strip()
            if not 4 <= len(title) <= 200:
                continue
            self.tasks.append({"id": len(self.tasks) + 1, "title": title,
                               "detail": "Sous-tache ajoutee en cours de route.",
                               "type": "generer", "status": "todo", "result": ""})
            added += 1
        skipped = 0
        for num in (data.get("ignorer") or []) if isinstance(data.get("ignorer"), list) else []:
            if isinstance(num, int) and 1 <= num <= len(self.tasks):
                target = self.tasks[num - 1]
                if target.get("status") == "todo":
                    target["status"] = "skip"
                    skipped += 1
        note = re.sub(r"\s+", " ", str(data.get("note") or "")).strip()[:300]
        if added or skipped or note:
            self.emit("revised", added=added, skipped=skipped, note=note,
                      total=len(self.tasks))

    # -- etape 4 : synthese finale ----------------------------------------- #
    def _finalize(self, force: bool = False) -> None:
        if not force:
            self.checkpoint()
        self.emit("step", label="Synthese finale")
        steps = "\n\n".join(
            f"### {index}. {task['title']} [{task['status']}]\n{task.get('result') or '(rien)'}"
            for index, task in enumerate(self.tasks, 1)
        )
        report = self._llm(_FINAL_PROMPT.format(
            task=self.task, goal=self.state["objectif"] or self.task, steps=steps[:9000],
        ), 50.0)
        if not report:  # repli : compilation des etapes
            lines = [f"# {self.state['titre'] or self.task}", "", "## Deroule", ""]
            for index, task in enumerate(self.tasks, 1):
                if task.get("status") != "done":
                    continue
                lines.append(f"### {index}. {task['title']}")
                lines.append(task.get("result") or "")
                lines.append("")
            report = "\n".join(lines)
        self.state["report"] = report.strip()

    # -- boucle ----------------------------------------------------------- #
    def run(self) -> dict[str, Any]:
        self.state["status"] = "running"
        try:
            try:
                self._plan()
                index = 0
                while index < len(self.tasks):
                    task = self.tasks[index]
                    if task.get("status") != "todo":
                        index += 1
                        continue
                    self.checkpoint()
                    task["status"] = "running"
                    self.state["current"] = task["title"]
                    self.emit("task_start", index=index + 1, total=len(self.tasks),
                              title=task["title"])
                    result = self._execute(task, index + 1, len(self.tasks))
                    task["status"] = "done"
                    task["result"] = result
                    self.emit("task_done", index=index + 1, title=task["title"],
                              chars=len(result))
                    index += 1
                    self._revise(index)
            except _Stop as stop:
                if stop.reason == "budget" and any(t.get("status") == "done" for t in self.tasks):
                    self.state["partial"] = True
                    self.emit("step", label="Budget epuise : synthese partielle")
                elif stop.reason == "budget":
                    raise RuntimeError("Budget de temps epuise avant toute sous-tache.") from None
                else:
                    raise  # annulation explicite
            self._finalize(force=bool(self.state.get("partial")))
            self.state["status"] = "done"
            self.emit("done", tasks=len(self.tasks),
                      done_count=sum(1 for t in self.tasks if t.get("status") == "done"),
                      partial=bool(self.state.get("partial")))
        except _Stop:
            self.state["status"] = "cancelled"
            self.emit("cancelled")
        except Exception as exc:
            self.state["status"] = "error"
            self.state["error"] = web_search._error_text(exc)
            self.emit("error", message=self.state["error"])
        self.state["current"] = ""
        self.state["elapsed"] = round(time.monotonic() - self._started, 1)
        return self.snapshot()


def public_state(state: dict[str, Any]) -> dict[str, Any]:
    """Etat public : evenements limites et resultats tronques (affichage UI)."""
    events = [dict(e) for e in (state.get("events") or [])][-60:]
    tasks = []
    for task in state.get("tasks") or []:
        tasks.append({**task, "result": str(task.get("result") or "")[:600]})
    return {**state, "events": events, "tasks": tasks}
