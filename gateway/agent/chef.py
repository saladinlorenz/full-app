# -*- coding: utf-8 -*-
"""Chef d'orchestre unique (directives 1, 8, 9).

Il relie les pièces sans en dupliquer la logique :
  registre unique -> planificateur -> moteur de workflow -> vrais outils HTTP
  -> mémoire persistante (workflows.db) -> réponse finale cohérente.

Un seul point d'entrée pour le portail et l'API : `/chef/*`. Le chef ne
prétend jamais qu'une action a réussi : il rapporte le statut réel, les
artefacts réellement écrits et les erreurs réelles.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence

import httpx

from gateway.agent import planner
from gateway.agent import module_usage
from gateway.agent.capabilities import REGISTRY
from gateway.agent import http_caps
from gateway.agent.workflow import WorkflowEngine
from gateway.agent import trace

ROOT = Path(__file__).resolve().parents[2]
FAILED = ("failed", "cancelled", "blocked", "interrupted", "completed_with_errors")
FILL_QUERY = ("query", "topic", "text", "content", "script", "request", "task",
              "prompt", "goal", "message", "q")
FILL_FILE = ("file", "files", "path", "image", "audio")

_SMALLTALK = {
    "bonjour", "salut", "hello", "hi", "hey", "bonsoir", "coucou", "مرحبا", "اهلا",
    "أهلا", "سلام", "السلام عليكم", "merci", "thanks", "thank you", "شكرا", "شكراً",
    "ca va", "ça va", "how are you", "كيف حالك",
}


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\u0600-\u06ff ]+", " ", str(text).lower()).split())


# ---------------------------------------------------------------- digest sortie
# Les outils repondent en JSON (status, registres, apps tierces). Cette couche
# n'est PAS un prompt : c'est du code qui transforme la sortie en phrase, pour
# que le chat ne montre jamais de JSON brut. Le brut reste visible dans le
# panneau Execution (details d'etape), pas dans la reponse.
_MESSAGE_KEYS = ("message", "answer", "reply", "response", "report", "summary",
                 "detail", "error", "output", "stdout", "text", "content",
                 "result", "status", "raison", "reason")
_NOISY_KEYS = {"pid", "mmproj", "threads", "context", "flash_attn", "disable_thinking",
               "load_s", "uptime_s", "cpu", "ram_mb", "duration", "ts", "at",
               "created", "updated", "raw", "logview", "id", "session", "trace"}
_ARG_KEYS = ("command", "query", "path", "file", "files", "url", "topic", "text",
             "message", "objective", "script", "prompt")


def _scalar(value: Any, limit: int = 90) -> str:
    if isinstance(value, bool):
        return "oui" if value else "non"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value).replace("\n", " ").strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def _find_json(text: str) -> tuple[str, Any]:
    """Separe un eventuel prefixe lisible du premier objet/tableau JSON."""
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char not in "{[":
            continue
        try:
            obj, _end = decoder.raw_decode(text[index:])
        except ValueError:
            continue
        return text[:index].strip(), obj
    return "", None


def _digest_value(obj: Any, depth: int = 0) -> str:
    """Phrase courte, sans accolades, pour une sortie d'outil."""
    if obj is None:
        return ""
    if isinstance(obj, str):
        return obj.strip()[:4000]
    if isinstance(obj, bool):
        return "oui" if obj else "non"
    if isinstance(obj, (int, float)):
        return str(obj)
    if isinstance(obj, list):
        if not obj:
            return "aucun element"
        head = "; ".join(_digest_value(item, depth + 1) for item in obj[:3]
                         if isinstance(item, (dict, list)) or item is not None)[:300]
        more = f" (+{len(obj) - 3} autre(s))" if len(obj) > 3 else ""
        return f"{len(obj)} resultat(s)" + (f" : {head}{more}" if head.strip() else "")
    if not isinstance(obj, dict):
        return _scalar(obj)

    # Cas 1 : l'outil n'a fait que renvoyer un appel d'outil brut.
    if "tool" in obj and "args" in obj and len(obj) <= 4:
        args = obj.get("args") if isinstance(obj.get("args"), dict) else {}
        shown = "; ".join(f"{key}={_scalar(args[key], 70)}" for key in _ARG_KEYS
                          if args.get(key) not in (None, "", [], {}))
        if not shown and args:
            shown = "; ".join(f"{k}={_scalar(v, 40)}" for k, v in list(args.items())[:3])
        return f"a demande l'outil {obj.get('tool')}" + (f" ({shown})" if shown else "")

    # Cas 2 : dictionnaire d'etat — message d'abord, champs utiles ensuite.
    parts: List[str] = []
    if "ok" in obj:
        parts.append("reussi" if obj.get("ok") else "echoue")
    for key in _MESSAGE_KEYS:
        value = obj.get(key)
        if isinstance(value, (str, int, float, bool)) and str(value).strip():
            if _find_json(str(value))[1] is not None:
                continue
            phrase = _digest_value(value, depth + 1)
            if phrase and phrase not in parts:
                parts.append(phrase[:1200])
            break
    skips = set(_NOISY_KEYS) | set(_MESSAGE_KEYS)
    if "ok" in obj:
        skips.add("ok")
    fields = [f"{k}={_scalar(v, 70)}" for k, v in obj.items()
              if k not in skips and isinstance(v, (str, int, float, bool)) and str(v).strip()]
    if fields:
        parts.append(", ".join(fields[:6]))
    if not parts:
        nested = [f"{k}: {_digest_value(v, depth + 1)}"
                  for k, v in obj.items() if isinstance(v, (dict, list)) and k not in _NOISY_KEYS]
        parts = [n for n in nested[:2] if n.strip()]
    return " — ".join(p for p in parts if p)[:4000] or "sortie sans texte exploitable"


def digest_output(raw: Any) -> str:
    """Rend une sortie d'outil lisible dans le chat (jamais de JSON brut)."""
    text = str(raw or "").strip()
    if not text:
        return "aucune sortie"
    # Retirer les blocs ```json ... ``` pour que _find_json puisse les digerer
    text_unwrapped = re.sub(r"```(?:json)?\s*([\s\S]*?)```", lambda m: m.group(1).strip(), text, flags=re.IGNORECASE)
    prefix, obj = _find_json(text_unwrapped)
    if obj is None:
        return text[:6000]
    body = _digest_value(obj)
    clean_prefix = re.sub(r"[:\-–]\s*$", "", prefix).strip()
    if clean_prefix and clean_prefix.lower() not in body.lower():
        return f"{clean_prefix} : {body}"[:6000]
    return body[:6000]


def _wants_json(request: str) -> bool:
    return bool(re.search(r"\bjson\b", str(request or ""), re.IGNORECASE))


def sanitize_chat_text(text: str, request: str = "") -> str:
    """Supprime ou resume tout JSON brut dans une reponse si l'utilisateur n'a pas demande de JSON."""
    raw = str(text or "").strip()
    if not raw or _wants_json(request):
        return raw
    # Remplacer d'abord les blocs ```json ... ```
    def _repl_fence(match: re.Match) -> str:
        inner = match.group(1).strip()
        if inner.startswith(("{", "[")):
            return digest_output(inner)
        return inner

    cleaned = re.sub(r"```(?:json)?\s*([\s\S]*?)```", _repl_fence, raw, flags=re.IGNORECASE)
    # Si la reponse entiere ou un paragraphe contient un objet/tableau JSON brut, le resumer
    prefix, obj = _find_json(cleaned)
    if obj is not None:
        return digest_output(cleaned)
    return cleaned


class Chef:
    def __init__(self, executor: Callable[[str, Dict[str, Any]], Awaitable[Any]],
                 synthesize_fn: Optional[Callable[[str, str, str], Awaitable[str]]] = None,
                 db_path: Optional[Path] = None,
                 direct_fn: Optional[Callable[[str, str], Awaitable[str]]] = None) -> None:
        self.engine = WorkflowEngine(executor, db_path=db_path)
        self.synthesize_fn = synthesize_fn
        # Reponse sans outil (demande de texte pur) : meme routage LLM que le
        # reste du systeme, injecte par la gateway.
        self.direct_fn = direct_fn
        self._answers: Dict[str, str] = {}
        self._health: Dict[str, str] = {}
        self._health_at = 0.0
        self._probe_lock = asyncio.Lock()
        self.brain = None
        self.memory = None
        # recover() est appelé au démarrage du serveur, une fois le verrou
        # d'instance acquis : une seconde gateway qui échoue à démarrer ne doit
        # pas interrompre les workflows de l'instance active.
        http_caps.register()  # idempotent

    def attach_brain(self, brain: Any) -> None:
        """Branche le cerveau avancé comme pré-vol du chef.

        Le Chef reste l'unique exécuteur persistant ; Brain apporte uniquement
        la compréhension multi-passes et ses signaux de qualité. Cela évite une
        seconde boucle d'exécution tout en faisant bénéficier le portail du
        cerveau avancé.
        """
        self.brain = brain

    def attach_memory(self, memory: Any) -> None:
        """Branche la mémoire cognitive sur les workflows du portail."""
        self.memory = memory

    @staticmethod
    def _needs_brain(message: str, files: Sequence[str]) -> bool:
        text = _norm(message)
        if len(text.split()) >= 18 or files:
            return True
        markers = (
            "video", "vidéo", "documentaire", "comparatif", "tutoriel", "automatisation",
            "recherche", "sources", "rapport", "workflow", "professionnel", "pro",
            "script", "analyse", "analyze", "research", "documentary", "compare",
        )
        return any(marker in text for marker in markers)

    async def _brain_preflight(self, message: str, files: Sequence[str],
                               options: Dict[str, Any]) -> None:
        """Ajoute une compréhension avancée sans empêcher le planificateur de secours."""
        if self.brain is None or not self._needs_brain(message, files):
            return
        try:
            context = json.dumps({
                "portal_context": options.get("portal_context") or {},
                "profile": options.get("user_profile") or {},
            }, ensure_ascii=False, default=str)[:5000]
            # La préanalyse doit rester légère par défaut. Un audit plus
            # profond reste disponible quand l'appelant demande explicitement
            # `equilibre` ou `max`.
            mode = str(options.get("quality") or "rapide")
            result = await asyncio.wait_for(self.brain.understand(
                message, files=list(files), mode=mode, context=context),
                timeout=30.0 if mode == "rapide" else 90.0)
            if result.brief is not None:
                options["brain_brief"] = result.brief.public()
            options["brain_preflight"] = {
                "status": result.status, "ok": result.ok,
                "degraded": result.degraded, "quality": result.quality,
                "calls": result.calls,
            }
        except Exception as exc:  # noqa: BLE001 — le Chef garde son repli réel
            options["brain_preflight"] = {
                "status": "unavailable", "ok": False,
                "error": f"{type(exc).__name__}: {str(exc)[:180]}",
            }

    # ------------------------------------------------------------ capacités
    def capabilities(self) -> Dict[str, Any]:
        return {"ok": True, "registry": REGISTRY.stats(),
                "providers": REGISTRY.providers(),
                "capabilities": REGISTRY.public_all()}

    async def probe(self) -> Dict[str, str]:
        async with self._probe_lock:
            if self._health and time.monotonic() - self._health_at < 15:
                return dict(self._health)
            self._health = await self._probe_services()
            self._health_at = time.monotonic()
            return dict(self._health)

    async def _probe_services(self) -> Dict[str, str]:
        # Vérification HTTP réelle (pas seulement un port ouvert) : un service
        # qui écoute mais répond 500 ne doit jamais être annoncé « ready ».
        targets = {
            "pc_app": (os.environ.get("PC_APP_URL", "http://127.0.0.1:8080"), "/health"),
            "pdfsurgeon": (os.environ.get("PDFSURGEON_URL", "http://127.0.0.1:5100"), "/api/health"),
            "coderr": (os.environ.get("CODERR_URL", "http://127.0.0.1:8787"), "/api/status"),
            "postiz": (os.environ.get("POSTIZ_URL", "http://127.0.0.1:8002"), "/api/health"),
            "youtube_clipper": (os.environ.get("STUDIO_URL", "http://127.0.0.1:3000"), "/api/health"),
        }
        health: Dict[str, str] = {}
        async with httpx.AsyncClient(timeout=4.0) as client:
            async def check(base: str, path: str) -> str:
                try:
                    r = await client.get(base.rstrip("/") + path)
                    return "up" if r.status_code == 200 else f"http {r.status_code}"
                except Exception as exc:
                    return "down" if not str(exc) else f"down ({type(exc).__name__})"
            states = await asyncio.gather(*(check(*target) for target in targets.values()))
            health.update(zip(targets, states))
        # Les fournisseurs externes n'ont pas de service local à sonder : on
        # reprend l'état réel des clés (valide/dormante/morte) au lieu de les
        # annoncer « ready » sur la seule présence d'une variable d'environnement.
        try:
            import sqlite3
            db = ROOT / "gateway" / "capacity.db"
            if db.exists():
                conn = sqlite3.connect(db)
                try:
                    rows = conn.execute("SELECT name, state FROM key_status").fetchall()
                finally:
                    conn.close()
                for name, state in rows:
                    if name in health:
                        continue
                    if state == "valide":
                        health[name] = "up"
                    elif state == "dormante":
                        health[name] = "dormante"
                    elif state == "morte":
                        health[name] = "morte"
        except Exception:
            pass
        REGISTRY.set_health(health)
        return health

    # ------------------------------------------------------------- planifier
    @module_usage.instrument("chef", "plan")
    def plan(self, message: str, files: Optional[Sequence[str]] = None,
             options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        # A reference to the previous document is scoped to this chat's workflow.
        # Never concatenate prior assistant replies or reuse files for a new task.
        context_id = str((options or {}).get("context_workflow") or "")
        candidates = (options or {}).get("context_workflows")
        candidates = candidates[:6] if isinstance(candidates, list) else []
        if not files and planner.request_contract.refers_to_document(message):
            for previous_id in dict.fromkeys([context_id, *[c for c in candidates if isinstance(c, str)]]):
                previous = self.engine.get(previous_id) if previous_id else None
                if previous:
                    files = (previous.get("metadata") or {}).get("files") or []
                    if files:
                        context_id = previous_id
                        break
        plan = planner.plan(message, files, options)
        if context_id and files:
            plan.setdefault("request_context", {})["context_workflow"] = context_id
        plan["question"] = plan.get("question") or ""
        return plan

    def _smalltalk(self, message: str) -> str:
        text = _norm(message)
        if text in _SMALLTALK or (len(text.split()) <= 3 and text in _SMALLTALK):
            if re.search(r"[\u0600-\u06ff]", message):
                return ("مرحباً. أنا المنسق: أستطيع البحث، تحرير PDF، توليد فيديو، كتابة "
                        "الشيفرة وتشغيل التطبيقات. ما المهمة؟")
            if planner.detect_language(message) == "en":
                return ("Hello. I am the orchestrator: I can search, edit PDFs, produce "
                        "videos, write code and run the local apps. What do you need?")
            return ("Bonjour. Je suis le chef d'orchestre : recherche, PDF, vidéo, code, "
                    "mémoire et apps locales. Quelle est la tâche ?")
        return ""

    # ------------------------------------------------------------ préparation
    def _fill_args(self, plan: Dict[str, Any], message: str,
                   files: Sequence[str]) -> None:
        lang = (plan.get("intent") or {}).get("language") or planner.detect_language(message)
        for step in plan.get("steps") or []:
            cap = REGISTRY.get(str(step.get("tool") or ""))
            if cap is None:
                continue
            args = step.setdefault("args", {})
            required = (cap.schema or {}).get("required") or []
            for key in required:
                empty = key not in args or args[key] in (None, "", [], {})
                if not empty:
                    continue
                if key in FILL_FILE:
                    if files:
                        args[key] = list(files) if key == "files" else files[0]
                elif key in FILL_QUERY:
                    args[key] = message[:2000]
                elif key == "language":
                    args[key] = lang
            # Valeurs vides facultatives : le tool doit recevoir une valeur honnête.
            for key, value in list(args.items()):
                if value is None:
                    args.pop(key, None)
        plan["missing"] = planner._missing_required(plan.get("steps") or [], REGISTRY)

    # ---------------------------------------------------------------- démarrage
    @module_usage.instrument("chef", "start")
    async def start(self, message: str, files: Optional[Sequence[str]] = None,
                    options: Optional[Dict[str, Any]] = None,
                    force: bool = False, *, prepare_only: bool = False) -> Dict[str, Any]:
        message = str(message or "").strip()
        files = [str(f) for f in (files or []) if str(f).strip()]
        if not message and not files:
            return {"ok": False, "error": "demande vide", "question": ""}
        options = dict(options or {})
        trace_id = trace.ensure(options.get("trace_id") or options.get("request_id"))
        options["trace_id"] = trace_id
        request_key = str(options.get("request_id") or "").strip()[:200]
        source_message = message
        reply = "" if (options or {}).get("clarification") else self._smalltalk(message)
        if reply:
            return {"ok": True, "id": "", "status": "answered", "reply": reply,
                    "question": "", "plan": None, "capabilities": []}
        resolved = planner.request_contract.resolve_request(message, files, options)
        await asyncio.gather(
            self._brain_preflight(resolved["effective_request"], resolved["files"], options),
            self.probe())
        plan = await asyncio.to_thread(self.plan, message, files, options)
        if not plan.get("ok"):
            return plan
        if ((plan.get("understanding") or {}).get("policy") or {}).get("no_execution"):
            prepare_only = True
        context = plan.get("request_context") or {}
        message = context.get("effective_request", message)
        files = context.get("files", files)
        self._fill_args(plan, message, files)
        plan["question"] = plan.get("question") or ""
        if plan.get("direct_answer") and not files:
            if prepare_only:
                return {"ok": True, "status": "direct_answer", "plan": plan}
            # Du texte sans artefact : repondu direct, JAMAIS code_agent/PDF.
            langue = str((plan.get("intent") or {}).get("language") or "fr")
            if self.direct_fn is None:
                return {"ok": False, "id": "", "status": "error", "reply": "",
                        "question": "", "plan": plan,
                        "error": "reponse directe impossible : aucun LLM branche"}
            texte = ""
            erreur = ""
            try:
                turns = (options or {}).get("conversation")
                context = []
                if isinstance(turns, list):
                    for turn in turns[-6:]:
                        if isinstance(turn, dict) and turn.get("role") in ("user", "assistant"):
                            content = str(turn.get("content") or "").strip()[:400]
                            if content:
                                context.append({"role": turn["role"], "content": content})
                prompt = message
                if context and len(message) < 2200:
                    prompt = ("Demande actuelle :\n" + message
                              + "\n\nÉchanges précédents, à utiliser comme contexte seulement :\n"
                              + json.dumps(context, ensure_ascii=False))
                texte = str(await self.direct_fn(prompt, langue) or "").strip()
            except Exception as exc:  # noqa: BLE001 - erreur reelle, pas un faux OK
                erreur = f"{type(exc).__name__}: {str(exc)[:200]}"
            if not texte:
                return {"ok": False, "id": "", "status": "error", "reply": "",
                        "question": "", "plan": plan,
                        "error": erreur or "le LLM n'a rien rendu (moteur muet)"}
            return {"ok": True, "id": "", "status": "answered",
                    "reply": sanitize_chat_text(texte, message)[:6000],
                    "question": "", "plan": plan, "capabilities": []}
        low_confidence = float((plan.get("intent") or {}).get("confidence") or 0) < 0.30
        needs_answer = any(s.get("needs_input") for s in (plan.get("steps") or []))
        if (plan.get("contract_errors")
                or (plan.get("needs_clarification") and not plan.get("steps"))
                or (not force and plan.get("question") and (
                    not plan.get("steps") or plan.get("missing") or low_confidence or needs_answer))):
            return {"ok": True, "id": "", "status": "needs_input",
                    "reply": plan["question"], "question": plan["question"],
                    "plan": plan, "capabilities": plan.get("candidates"),
                    "clarification": {"request": context.get("request", message),
                                      "replies": context.get("replies", []), "files": files}}
        if not plan.get("steps"):
            # Aucune capacite fiable : proposer une creation SOUMISE A APPROBATION,
            # jamais inventer une execution ni repondre « fait ».
            try:
                from gateway.agent import self_model as _self_model
                missing = _self_model.detect_missing(message)
            except Exception:
                missing = {"query": message, "matched": [], "approval_required": True,
                           "proposal": "Aucune capacite fiable ne correspond."}
            return {"ok": False, "status": "needs_approval",
                    "reply": (missing.get("proposal") or "Aucune capacite fiable ne correspond.")
                             + " Validation humaine requise avant toute creation.",
                    "question": "", "plan": plan, "missing": missing}
        title = re.sub(r"\s+", " ", message)[:80] or (Path(files[0]).name if files else "workflow")
        metadata = {"files": files, "inputs": {"message": message, "files": files},
                    "source_message": source_message, "request_context": context,
                    "understanding": plan.get("understanding"), "trace_id": trace_id,
                    "idempotency_key": request_key,
                    "brain_preflight": options.get("brain_preflight"),
                    "brain_brief": options.get("brain_brief")}
        if prepare_only:
            metadata["prepared"] = True
            wf_id = self.engine.create(plan, title=title, request=message,
                                       metadata=metadata, draft=True,
                                       idempotency_key=request_key)
        else:
            wf_id = self.engine.start(plan, title=title, request=message, metadata=metadata,
                                      idempotency_key=request_key)
        persisted = self.engine.get(wf_id) or {}
        return {"ok": True, "id": wf_id, "status": persisted.get("status", "pending"),
                "plan": persisted.get("plan", plan),
                "question": "", "capabilities": plan.get("candidates")}

    @module_usage.instrument("chef", "run")
    async def run(self, message: str, files: Optional[Sequence[str]] = None,
                  options: Optional[Dict[str, Any]] = None, timeout: float = 90.0,
                  force: bool = False) -> Dict[str, Any]:
        started = await self.start(message, files, options, force=force)
        if not started.get("id"):
            return started
        data = await self.engine.wait(started["id"], timeout=timeout)
        data["answer"] = await self.answer(started["id"])
        return {"ok": True, "id": started["id"], "status": data.get("status"),
                # `reply` = meme texte que `answer` : le portail et les clients
                # lisent l'un ou l'autre. Sans cette cle, un run « completed »
                # renvoyait une reponse vide pendant que la reponse existait.
                "reply": data["answer"], "answer": data["answer"],
                "question": "", "workflow": data, "plan": started.get("plan")}

    # ------------------------------------------------------------------ suivi
    async def status(self, wf_id: str, with_answer: bool = True,
                     *, summary: bool = False) -> Dict[str, Any]:
        data = self.engine.get(wf_id)
        if data is None:
            return {"ok": False, "error": "workflow introuvable"}
        if summary and data["status"] not in ("draft", "pending", "running"):
            data["answer"] = sanitize_chat_text(self._compose(data), data.get("request") or "")
        elif with_answer and data["status"] != "draft":
            data["answer"] = await self.answer(wf_id)
        data["ok"] = True
        return data

    def events(self, wf_id: str, after: int = 0) -> Dict[str, Any]:
        return {"ok": True, "events": self.engine.events(wf_id, after=after)}

    def history(self, limit: int = 30) -> Dict[str, Any]:
        return {"ok": True, "workflows": self.engine.list(limit)}

    async def cancel(self, wf_id: str) -> Dict[str, Any]:
        self._answers.pop(wf_id, None)
        return await self.engine.cancel(wf_id)

    def resume(self, wf_id: str) -> Dict[str, Any]:
        result = self.engine.resume(wf_id)
        if result.get("ok"):
            self._answers.pop(wf_id, None)
        return result

    # ------------------------------------------------------------ réponse finale
    async def answer(self, wf_id: str) -> str:
        if wf_id in self._answers:
            return self._answers[wf_id]
        data = self.engine.get(wf_id)
        if data is None:
            return "Workflow introuvable."
        if data.get("status") in ("running", "pending"):
            return self._progress_text(data)
        text = self._compose(data)
        await self._remember_workflow(data, text)
        category = ((data.get("plan") or {}).get("intent") or {}).get("category") or ""
        if (self.synthesize_fn and len(text) > 1500
                and category in ("recherche", "documents", "developpement", "autre")):
            try:
                lang = ((data.get("plan") or {}).get("intent") or {}).get("language") or "fr"
                synthesized = await self.synthesize_fn(
                    data.get("request") or "", text, lang)
                if synthesized and len(synthesized.strip()) > 40:
                    text = synthesized.strip()
            except Exception:
                pass
        text = sanitize_chat_text(text, data.get("request") or "")
        self._answers[wf_id] = text
        return text

    async def _remember_workflow(self, data: Dict[str, Any], summary: str) -> None:
        if self.memory is None or data.get("status") in ("draft", "pending", "running"):
            return
        metadata = data.get("metadata") or {}
        if metadata.get("memory_recorded"):
            return
        try:
            steps = data.get("steps") or []
            tools = [str(step.get("tool") or "") for step in steps if step.get("tool")]
            errors = [str(step.get("error") or "") for step in steps if step.get("error")]
            result = await asyncio.to_thread(
                self.memory.record_outcome,
                request=str(data.get("request") or "")[:400],
                status=str(data.get("status") or ""),
                summary=str(summary or "")[:1000],
                mission_id=str(data.get("id") or ""),
                tools=tools, errors=errors,
                seconds=max(0.0, float(data.get("updated") or 0) - float(data.get("created") or 0)),
                calls=sum(int(step.get("attempts") or 0) for step in steps),
                success=data.get("status") == "completed",
            )
            if isinstance(result, dict) and result.get("ok"):
                self.engine.update_metadata(str(data.get("id") or ""), {
                    "memory_recorded": True, "memory_layers": [
                        item.get("layer") for item in (result.get("written") or [])
                        if isinstance(item, dict) and item.get("layer")
                    ],
                })
        except Exception:
            # La mémoire ne doit jamais masquer le résultat réel du workflow.
            return

    def _progress_text(self, data: Dict[str, Any]) -> str:
        steps = data.get("steps") or []
        done = sum(1 for s in steps if s.get("status") == "completed")
        current = next((s for s in steps if s.get("status") == "running"), None)
        label = f" en cours : {current['tool']}" if current else ""
        return f"Workflow {data.get('id')} — {done}/{len(steps)} étape(s) terminée(s){label}."

    def _compose(self, data: Dict[str, Any]) -> str:
        status = data.get("status") or ""
        steps = data.get("steps") or []
        lines: List[str] = []
        errors = [s for s in steps if s.get("status") == "failed"]
        if status in ("failed",) and not steps:
            return f"Échec du workflow : {data.get('error') or 'erreur inconnue'}"
        for step in steps:
            st = step.get("status")
            if st == "completed":
                out = digest_output(step.get("output"))
                lines.append(f"**{step.get('tool')}** — {out}")
            elif st == "failed":
                err = digest_output(step.get("error") or "")
                lines.append(f"**{step.get('tool')} — échec**\n{err}")
            elif st in ("skipped", "blocked"):
                err = digest_output(step.get("error") or "") if step.get("error") else ""
                lines.append(f"**{step.get('tool')} — {st}** {err}")
        artifacts = data.get("artifacts") or []
        if artifacts:
            lines.append("**Fichiers produits**\n" + "\n".join(f"- {a}" for a in artifacts))
        if status == "cancelled":
            lines.insert(0, "Workflow annulé par l'utilisateur. Les étapes terminées sont conservées.")
        elif errors and status == "completed_with_errors":
            lines.insert(0, "Workflow terminé avec des erreurs : voir les étapes en échec ci-dessous.")
        if not lines:
            return f"Workflow {status} : aucun résultat exploitable."
        return "\n\n".join(lines)
