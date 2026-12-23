# -*- coding: utf-8 -*-
"""Contrôleur autonome persistant : objectif, plan, exécution, évaluation.

La base SQLite agent.db est la source de vérité. Ce module ne simule jamais un
résultat : il exécute les outils réels, inspecte les fichiers produits et
bloque la mission quand les critères ne sont pas démontrés.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional, Sequence

from gateway.agent import store
from gateway.agent.skills import SkillEngine
from gateway.agent.memory import MemoryService
from gateway.agent.missions import MissionService

ERROR_PREFIXES = ("erreur", "error", "refusé", "refuse", "failed", "échec", "echec")


def _now() -> float:
    return time.time()


def _slug(text: str, limit: int = 42) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return (base[:limit].strip("-") or "mission")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _loads(value: Any, default: Any) -> Any:
    try:
        if isinstance(value, (dict, list)):
            return value
        return json.loads(str(value or ""))
    except Exception:
        return default


def _is_error(text: str) -> bool:
    low = str(text or "").strip().lower()
    return not low or low.startswith(ERROR_PREFIXES)


def _ffprobe(path: Path) -> dict:
    exe = shutil.which("ffprobe")
    if not exe:
        return {"ok": False, "error": "ffprobe introuvable"}
    try:
        proc = subprocess.run(
            [exe, "-v", "error", "-print_format", "json", "-show_format",
             "-show_streams", str(path)],
            capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            return {"ok": False, "error": (proc.stderr or "ffprobe a echoue")[:400]}
        return {"ok": True, "data": json.loads(proc.stdout or "{}")}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _paths_in(text: str) -> list[Path]:
    """Chemins existants cités par une sortie d'outil."""
    found: list[Path] = []
    patterns = [
        r"(?:[A-Za-z]:[\\/][^\n\r\"']+?\.(?:pdf|mp4|mov|png|jpe?g|webp|wav|mp3|md|zip|json|docx|xlsx|pptx|py|js|ts|tsx|html|css|exe|apk))",
        r"(?:shared[\\/][^\n\r\"']+?\.(?:pdf|mp4|mov|png|jpe?g|webp|wav|mp3|md|zip|json|docx|xlsx|pptx|py|js|ts|tsx|html|css|exe|apk))",
    ]
    for pattern in patterns:
        for match in re.findall(pattern, str(text or ""), flags=re.I):
            try:
                p = Path(match.strip().strip("\"'"))
            except Exception:
                continue
            if p.exists() and p.is_file() and p not in found:
                found.append(p)
    return found


def _deliverable_kind(objective: str, tool: str = "") -> str:
    low = f"{objective} {tool}".lower()
    if any(w in low for w in ("vidéo", "video", "film", "documentaire", "clip", "mp4")):
        return "video"
    if any(w in low for w in ("pdf", "document", "rapport")):
        return "pdf"
    if any(w in low for w in ("application", "app ", "logiciel", "site web", "api", "code")):
        return "software"
    if any(w in low for w in ("recherche", "enquête", "etude", "étude", "research",
                              "source", "sources", "actualite", "actualité", "veille",
                              "news")):
        return "research"
    return "generic"


class ArtifactStore:
    """Livrables copiés dans shared/missions/<run>/artifacts + manifeste."""

    def __init__(self, db_path: Optional[Path | str] = None,
                 root: Optional[Path | str] = None) -> None:
        self.db_path = Path(db_path) if db_path else store.default_db_path()
        self.root = Path(root or "shared/missions")
        store.init_schema(self.db_path)

    def _conn(self):
        return store.connect(self.db_path)

    def add(self, run_id: str, path: Path | str, *, kind: str = "file",
            producer: str = "", step_id: str = "", metadata: Optional[dict] = None) -> dict:
        src = Path(path)
        if not src.exists() or not src.is_file():
            raise FileNotFoundError(str(src))
        data = src.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        aid = f"art-{uuid.uuid4().hex[:12]}"
        dest_dir = self.root / run_id / "artifacts"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"{aid}{src.suffix.lower()}"
        if src.resolve() != dest.resolve():
            shutil.copy2(src, dest)
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO autonomy_artifacts(id, run_id, kind, path, source_path, producer, "
                "step_id, status, sha256, size, metadata_json, created) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (aid, run_id, kind or src.suffix.lstrip(".") or "file", str(dest), str(src),
                 producer, step_id, "verified", digest, len(data), _json(metadata or {}), _now()))
            conn.commit()
        finally:
            conn.close()
        return {"id": aid, "kind": kind, "path": str(dest), "source": str(src),
                "sha256": digest, "size": len(data), "producer": producer, "step_id": step_id}

    def list(self, run_id: str) -> list[dict]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM autonomy_artifacts WHERE run_id=? ORDER BY created",
                (str(run_id),)).fetchall()
            return [{**dict(r), "metadata": _loads(r["metadata_json"], {})} for r in rows]
        finally:
            conn.close()



_RESEARCH_STOP = {
    "trouve", "cherche", "recherche", "recherches", "sources", "source", "articles",
    "article", "recentes", "recente", "recents", "recent", "fiables", "fiable",
    "resume", "resumes", "analyse", "compare", "explique", "donne", "trois", "deux",
    "plusieurs", "quelques", "avec", "pour", "dans", "cette", "these", "open",
    "about", "find", "search", "research", "sources", "summary", "recent",
}


def _key_terms(text: str) -> set[str]:
    low = str(text or "").lower()
    low = "".join(c for c in __import__("unicodedata").normalize("NFKD", low)
                  if not __import__("unicodedata").combining(c))
    return {w for w in re.findall(r"[a-z0-9]{4,}", low)
            if w not in _RESEARCH_STOP}



def _synthesis_stats(text: str) -> dict:
    """Distingue une synthese redigee d'une simple liste de resultats bruts."""
    prose: list[str] = []
    for line in str(text or "").splitlines():
        clean = line.strip()
        if not clean or clean.startswith(("#", "|", "http", "URL", "Source")):
            continue
        if re.match(r"^\d+[\.\)]\s", clean):
            continue
        if " | http" in clean or clean.count("http") >= 1 and len(clean) < 260:
            continue
        if len(clean) >= 90:
            prose.append(clean)
    joined = " ".join(prose)
    sentences = len(re.findall(r"[.!?](?:\s|$)", joined))
    return {"chars": len(joined), "blocks": len(prose), "sentences": sentences,
            "ok": len(joined) >= 600 and len(prose) >= 3 and sentences >= 4}


def _research_relevance(objective: str, output: str) -> dict:
    terms = _key_terms(objective)
    body = "\n".join(line for line in str(output or "").splitlines()
                     if not line.strip().lower().startswith(("recherche ", "search ",
                                                             "results for", "query:")))
    low = body.lower()
    hits = sorted(t for t in terms
                  if t in low or (len(t) >= 5 and t[:5] in low))
    needed = 1 if terms else 0
    return {"ok": len(hits) >= needed, "hits": hits, "terms": sorted(terms),
            "needed": needed}


class MissionEvaluator:
    """Contrôle les preuves : sortie, fichier, métadonnées et sources."""

    def __init__(self, artifacts: ArtifactStore) -> None:
        self.artifacts = artifacts

    def evaluate_step(self, objective: str, step: dict, output: str,
                      artifacts: Sequence[dict], *, compose_later: bool = False) -> dict:
        tool = str(step.get("tool") or "")
        raw = str(output or "")
        checks: list[dict] = []
        defects: list[str] = []
        evidence: list[str] = []
        ok_output = bool(raw.strip()) and not _is_error(raw)
        checks.append({"name": "sortie_non_vide", "ok": ok_output})
        if not ok_output:
            defects.append("sortie vide ou erreur explicite")
        else:
            evidence.append(raw.strip()[:300])
        kind = _deliverable_kind(objective, tool)
        files = [Path(a["path"]) for a in artifacts if Path(a.get("path") or "").exists()]
        if kind == "video":
            mp4s = [p for p in files if p.suffix.lower() in (".mp4", ".mov")]
            checks.append({"name": "mp4_existe", "ok": bool(mp4s)})
            if not mp4s:
                defects.append("aucun MP4 reel produit")
            else:
                probe = _ffprobe(mp4s[0])
                checks.append({"name": "ffprobe", "ok": bool(probe.get("ok")),
                               "detail": probe.get("error", "metadonnees lues")})
                if not probe.get("ok"):
                    defects.append(f"MP4 invalide : {probe.get('error')}")
                else:
                    streams = (probe.get("data") or {}).get("streams") or []
                    has_audio = any(s.get("codec_type") == "audio" for s in streams)
                    has_video = any(s.get("codec_type") == "video" for s in streams)
                    checks.append({"name": "piste_video", "ok": has_video})
                    checks.append({"name": "piste_audio", "ok": has_audio})
                    if not has_video:
                        defects.append("MP4 sans piste video")
                    if not has_audio:
                        defects.append("MP4 sans piste audio")
                    evidence.append(f"MP4 {mp4s[0].name} valide par ffprobe")
        elif kind == "pdf":
            pdfs = [p for p in files if p.suffix.lower() == ".pdf"]
            checks.append({"name": "pdf_existe", "ok": bool(pdfs)})
            if not pdfs:
                defects.append("aucun PDF reel produit")
            else:
                valid = pdfs[0].read_bytes()[:5] == b"%PDF-"
                checks.append({"name": "pdf_entete", "ok": valid})
                if not valid:
                    defects.append("fichier PDF sans en-tete valide")
                else:
                    evidence.append(f"PDF {pdfs[0].name} ({pdfs[0].stat().st_size} octets)")
        elif kind == "research":
            source_count = len(re.findall(r"https?://", raw))
            checks.append({"name": "sources", "ok": source_count >= 2,
                           "detail": f"{source_count} URL"})
            checks.append({"name": "contenu_suffisant", "ok": len(raw) >= 300})
            if source_count < 2:
                defects.append("moins de deux sources verifiables")
            if len(raw) < 300:
                defects.append("contenu de recherche trop court")
            relevance = _research_relevance(objective, raw)
            checks.append({"name": "pertinence", "ok": relevance["ok"],
                           "detail": ", ".join(relevance["hits"]) or "aucun terme de l objectif"})
            if not relevance["ok"]:
                defects.append("sources sans lien identifiable avec l objectif")
            # Une etape de collecte suivie d'une etape de redaction n'a pas a
            # contenir la synthese : c'est le livrable final qui est juge.
            if (not compose_later and any(
                    w in objective.lower() for w in ("resume", "résume", "synthese",
                                                     "synthèse", "rapport", "analyse"))):
                synthesis = _synthesis_stats(raw)
                checks.append({"name": "synthese", "ok": synthesis["ok"],
                               "detail": f"{synthesis['chars']} caracteres rediges"})
                if not synthesis["ok"]:
                    defects.append("pas de synthese redigee : seulement des resultats bruts")
        elif kind == "software":
            code_files = [p for p in files if p.suffix.lower() in
                          (".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".rs", ".go",
                           ".java", ".cs", ".sql", ".json", ".md")]
            checks.append({"name": "fichiers_projet", "ok": bool(code_files),
                           "detail": f"{len(code_files)} fichier(s)"})
            if not code_files:
                defects.append("aucun fichier de projet livre")
        score = sum(1 for c in checks if c.get("ok")) / max(1, len(checks))
        return {"passed": not defects, "score": round(score, 3), "checks": checks,
                "defects": defects, "evidence": evidence, "kind": kind}

    def evaluate_final(self, objective: str, acceptance: Sequence[str],
                       outputs: Sequence[str], artifacts: Sequence[dict]) -> dict:
        kind = _deliverable_kind(objective)
        files = [Path(a["path"]) for a in artifacts if Path(a.get("path") or "").exists()]
        defects: list[str] = []
        checks: list[dict] = []
        evidence: list[str] = []
        if kind == "video":
            mp4s = [p for p in files if p.suffix.lower() in (".mp4", ".mov")]
            checks.append({"name": "livrable_video", "ok": bool(mp4s)})
            if not mp4s:
                defects.append("aucun MP4 dans les livrables")
            else:
                probe = _ffprobe(mp4s[0])
                checks.append({"name": "video_lisible", "ok": bool(probe.get("ok"))})
                if not probe.get("ok"):
                    defects.append(f"MP4 illisible : {probe.get('error')}")
                else:
                    evidence.append(f"{mp4s[0]} valide ffprobe")
        elif kind == "pdf":
            pdfs = [p for p in files if p.suffix.lower() == ".pdf"]
            checks.append({"name": "livrable_pdf", "ok": bool(pdfs)})
            if not pdfs:
                defects.append("aucun PDF dans les livrables")
        elif kind == "software":
            code_files = [p for p in files if p.suffix.lower() in
                          (".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".sql", ".md",
                           ".json", ".apk", ".exe")]
            checks.append({"name": "livrable_logiciel", "ok": bool(code_files)})
            if not code_files:
                defects.append("aucun fichier de projet dans les livrables")
        elif kind == "research":
            joined = "\n".join(str(x) for x in outputs)
            sources = len(re.findall(r"https?://", joined))
            checks.append({"name": "sources", "ok": sources >= 2, "detail": f"{sources} URL"})
            checks.append({"name": "rapport", "ok": len(joined) >= 500})
            if sources < 2:
                defects.append("recherche sans deux sources verifiables")
            if len(joined) < 500:
                defects.append("rapport trop court")
            relevance = _research_relevance(objective, joined)
            checks.append({"name": "pertinence", "ok": relevance["ok"],
                           "detail": ", ".join(relevance["hits"]) or "aucun terme de l objectif"})
            if not relevance["ok"]:
                defects.append("rapport sans lien identifiable avec l objectif")
            if any(w in objective.lower() for w in ("resume", "résume", "synthese",
                                                     "synthèse", "rapport", "analyse")):
                synthesis = _synthesis_stats(joined)
                checks.append({"name": "synthese", "ok": synthesis["ok"],
                               "detail": f"{synthesis['chars']} caracteres rediges"})
                if not synthesis["ok"]:
                    defects.append("pas de synthese redigee : seulement des resultats bruts")
        manual: list[str] = []
        for criterion in acceptance or []:
            text = str(criterion or "").strip()
            if not text:
                continue
            low = text.lower()
            if "mp4" in low or "vidéo" in low or "video" in low:
                ok = bool([p for p in files if p.suffix.lower() in (".mp4", ".mov")])
            elif "pdf" in low:
                ok = bool([p for p in files if p.suffix.lower() == ".pdf"])
            elif any(ext in low for ext in (".py", ".js", ".html", ".apk", ".exe")):
                ok = bool(files)
            else:
                ok = None
                manual.append(text)
            if ok is not None:
                checks.append({"name": f"critere:{text[:80]}", "ok": bool(ok)})
                if not ok:
                    defects.append(f"critere non satisfait : {text}")
        score = sum(1 for c in checks if c.get("ok")) / max(1, len(checks))
        return {"passed": not defects, "score": round(score, 3), "checks": checks,
                "defects": defects, "manual_review": manual, "evidence": evidence,
                "kind": kind, "artifact_count": len(files)}


class SkillFactory(SkillEngine):
    """Alias historique : le registre des compétences vit dans ``skills.py``.

    Conservé pour les appelants existants ; aucune logique dupliquée ici.
    """


class AutonomousMissionController:
    """Boucle persistante : objectif -> plan -> execution -> evaluation -> suite."""

    def __init__(
        self,
        executor: Callable[[str, dict], Awaitable[Any]],
        plan_fn: Callable[[str, Sequence[str]], dict],
        db_path: Optional[Path | str] = None,
        missions: Optional[MissionService] = None,
        memory: Optional[MemoryService] = None,
        interval: float = 15.0,
        max_step_seconds: float = 3600.0,
        max_replans: int = 3,
        max_step_attempts: int = 2,
    ) -> None:
        self.executor = executor
        self.plan_fn = plan_fn
        self.db_path = Path(db_path) if db_path else store.default_db_path()
        self.missions = missions or MissionService(db_path=self.db_path, memory=memory)
        self.memory = memory or self.missions.memory
        self.artifacts = ArtifactStore(self.db_path)
        self.evaluator = MissionEvaluator(self.artifacts)
        self.skills = SkillEngine(self.db_path)
        self.interval = max(3.0, float(interval))
        self.max_step_seconds = max(30.0, float(max_step_seconds))
        self.max_replans = max(0, int(max_replans))
        self.max_step_attempts = max(1, int(max_step_attempts))
        self._lock = asyncio.Lock()
        self._task: Optional[asyncio.Task] = None
        self._stop = False
        store.init_schema(self.db_path)

    def _conn(self):
        return store.connect(self.db_path)

    def _get_run(self, run_id: str) -> Optional[dict]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM autonomy_runs WHERE id=?", (str(run_id),)).fetchone()
            if not row:
                return None
            data = dict(row)
            data["state"] = _loads(data.pop("state_json", "{}"), {})
            data["acceptance"] = _loads(data.pop("acceptance_json", "[]"), [])
            return data
        finally:
            conn.close()

    def _save_run(self, run: dict, *, state: Optional[dict] = None,
                  status: Optional[str] = None, **fields: Any) -> dict:
        state = state if state is not None else run.get("state") or {}
        status = status or run.get("status") or "active"
        now = _now()
        conn = self._conn()
        try:
            conn.execute(
                "UPDATE autonomy_runs SET state_json=?, status=?, cycle=?, next_run=?, "
                "last_error=?, updated=?, finished=? WHERE id=?",
                (_json(state), status, int(fields.get("cycle", run.get("cycle") or 0)),
                 float(fields.get("next_run", run.get("next_run") or 0)),
                 str(fields.get("last_error", run.get("last_error") or ""))[:2000],
                 now, float(fields.get("finished", run.get("finished") or 0)), str(run["id"])))
            conn.commit()
        finally:
            conn.close()
        try:
            self.memory.checkpoint(f"autonomy:{run['id']}", {
                "objective": run.get("objective"), "status": status,
                "cycle": fields.get("cycle", run.get("cycle")),
                "plan": [{"tool": s.get("tool"), "status": s.get("status")}
                         for s in state.get("queue", [])],
                "completed": state.get("completed", []),
                "failed": state.get("failed", []),
                "last_eval": state.get("last_eval", {}),
                "next_run": state.get("next_run", 0)})
        except Exception:
            pass
        return self._get_run(str(run["id"])) or run

    def _event(self, run_id: str, kind: str, detail: str = "",
               step_id: str = "", payload: Optional[dict] = None) -> None:
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO autonomy_events(run_id, ts, kind, step_id, detail, payload_json) "
                "VALUES (?,?,?,?,?,?)",
                (str(run_id), _now(), str(kind), str(step_id), str(detail)[:4000],
                 _json(payload or {})))
            conn.commit()
        finally:
            conn.close()

    def events(self, run_id: str, after: int = 0, limit: int = 200) -> list[dict]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM autonomy_events WHERE run_id=? AND id>? ORDER BY id LIMIT ?",
                (str(run_id), int(after), int(limit))).fetchall()
            return [{**dict(r), "payload": _loads(r["payload_json"], {})} for r in rows]
        finally:
            conn.close()

    def create(self, objective: str, *, name: str = "", files: Optional[Sequence[str]] = None,
               acceptance: Optional[Sequence[str]] = None, constraints: str = "",
               budgets: Optional[dict] = None, max_cycles: int = 200,
               max_hours: float = 24.0) -> dict:
        objective = str(objective or "").strip()
        if not objective:
            raise ValueError("objectif obligatoire")
        files = [str(f) for f in (files or []) if str(f).strip()]
        acceptance = [str(a).strip() for a in (acceptance or []) if str(a).strip()]
        mission_id = f"auto-{time.strftime('%Y%m%d-%H%M%S')}-{_slug(objective)}"
        self.missions.create_mission(
            objective, name=name or objective[:80], constraints=constraints,
            autonomy="auto", budgets=budgets or {"max_steps": max(50, max_cycles * 2),
                                                 "max_seconds": max_hours * 3600},
            schedule={"autonomy": True}, mission_id=mission_id)
        plan = self.plan_fn(objective, files)
        if not isinstance(plan, dict):
            plan = {}
        steps = []
        for index, raw in enumerate(plan.get("steps") or []):
            step = dict(raw)
            step["id"] = str(step.get("id") or f"s{index + 1}")
            step["status"] = "todo"
            step["attempts"] = 0
            step["timeout"] = float(step.get("timeout") or 0)
            steps.append(step)
        question = str(plan.get("question") or "")
        needs_input = any(s.get("needs_input") for s in steps)
        state = {
            "original_request": objective, "objective": objective, "acceptance": acceptance,
            "constraints": constraints, "files": files, "queue": steps, "completed": [],
            "failed": [], "outputs": {}, "replans": 0, "corrections": 0,
            "deliverables": [], "last_eval": {}, "question": question,
            "needs_input": bool(needs_input), "started": _now(),
            "deadline": _now() + max_hours * 3600, "next_run": _now(),
            "max_replans": self.max_replans, "history": [],
        }
        status = "needs_input" if needs_input and not steps else "active"
        if not steps and not needs_input:
            status = "blocked"
            state["blocked_reason"] = "le planificateur n'a produit aucune etape"
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO autonomy_runs(id, mission_id, objective, acceptance_json, "
                "state_json, status, cycle, max_cycles, deadline, next_run, last_error, "
                "created, updated, finished) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mission_id, mission_id, objective, _json(acceptance), _json(state), status,
                 0, int(max_cycles), state["deadline"], state["next_run"],
                 state.get("blocked_reason", ""), _now(), _now(),
                 _now() if status == "blocked" else 0))
            conn.commit()
        finally:
            conn.close()
        self._event(mission_id, "created", objective[:1000],
                    payload={"steps": [s.get("tool") for s in steps], "status": status})
        return self.status(mission_id)

    def _resolve(self, value: Any, outputs: dict) -> Any:
        if isinstance(value, str):
            def repl(match):
                sid = match.group(1)
                field = match.group(2)
                item = outputs.get(sid)
                if isinstance(item, dict):
                    return str(item.get(field) or item.get("output") or "")
                return str(item or "")
            return re.sub(r"[$]steps[.]([A-Za-z0-9_]+)[.](output|result|project)", repl, value)
        if isinstance(value, list):
            return [self._resolve(v, outputs) for v in value]
        if isinstance(value, dict):
            return {k: self._resolve(v, outputs) for k, v in value.items()}
        return value

    async def _execute_step(self, objective: str, step: dict, outputs: dict) -> dict:
        tool = str(step.get("tool") or "")
        args = self._resolve(step.get("args") or {}, outputs)
        timeout = min(float(step.get("timeout") or self.max_step_seconds), self.max_step_seconds)
        attempts = [{"tool": tool, "args": args}]
        for fallback in (step.get("fallback") or []):
            if isinstance(fallback, dict) and fallback.get("tool"):
                attempts.append({"tool": fallback["tool"], "args": self._resolve(
                    fallback.get("args") or {}, outputs)})
        last = ""
        errors: list[str] = []
        for attempt in attempts:
            try:
                result = await asyncio.wait_for(
                    self.executor(str(attempt["tool"]), attempt.get("args") or {}), timeout=timeout)
                output = result if isinstance(result, str) else _json(result)
                if not _is_error(output):
                    return {"ok": True, "output": output, "tool": attempt["tool"],
                            "args": attempt.get("args") or {}, "errors": errors}
                last = output
                errors.append(f"{attempt['tool']}: {output[:400]}")
            except asyncio.TimeoutError:
                last = f"Erreur: delai depasse ({timeout:.0f}s) pour {attempt['tool']}"
                errors.append(last)
            except Exception as exc:
                last = f"Erreur: {type(exc).__name__}: {exc}"
                errors.append(f"{attempt['tool']}: {last}")
        return {"ok": False, "output": last or "Erreur: aucune sortie", "tool": tool,
                "args": args, "errors": errors}

    async def _advance(self, run_id: str, force: bool = False) -> dict:
        run = self._get_run(run_id)
        if not run:
            return {"ok": False, "error": "mission autonome introuvable"}
        if run["status"] != "active" and not force:
            return self.status(run_id)
        mission = self.missions.get_mission(run["mission_id"]) or {}
        if mission.get("status") in ("paused", "stopped", "blocked", "done"):
            target = {"paused": "paused", "stopped": "cancelled", "blocked": "blocked",
                      "done": "done"}.get(str(mission.get("status")), "paused")
            self._save_run(run, status=target)
            return self.status(run_id)
        state = run["state"]
        now = _now()
        if not force and float(state.get("next_run") or 0) > now:
            return {"ok": True, "skipped": "pas encore du", "run": self._public(run)}
        if now > float(run.get("deadline") or state.get("deadline") or 0):
            return self._finalize(run, blocked_reason="delai de mission depasse")
        if int(run.get("cycle") or 0) >= int(run.get("max_cycles") or 200):
            return self._finalize(run, blocked_reason="nombre maximal de cycles atteint")
        try:
            budget = self.missions.budget_ok(run["mission_id"])
            if not budget.get("ok"):
                return self._finalize(run, blocked_reason=str(budget.get("reason") or "budget depasse"))
        except Exception:
            pass
        step = next((s for s in state.get("queue", []) if s.get("status") == "todo"), None)
        if step is None:
            if state.get("needs_replan"):
                return await self._replan(run)
            return self._finalize(run)
        for dep in step.get("depends_on") or []:
            dep_step = next((s for s in state.get("queue", []) if s.get("id") == dep), None)
            if dep_step and dep_step.get("status") != "done":
                return {"ok": True, "waiting": f"dependance {dep}", "run": self._public(run)}
        step["status"] = "running"
        run["cycle"] = int(run.get("cycle") or 0) + 1
        state["next_run"] = now + self.interval
        state["current_step"] = step.get("id")
        self._save_run(run, state=state, cycle=run["cycle"], next_run=state["next_run"])
        self._event(run_id, "step_start", f"{step.get('tool')} ({step.get('id')})",
                    str(step.get("id") or ""), {"args": step.get("args") or {}})
        execution = await self._execute_step(run["objective"], step, state.get("outputs") or {})
        output = str(execution.get("output") or "")
        if execution.get("errors") and execution.get("ok"):
            step["failed_tool"] = step.get("tool")
            step["fallback_used"] = True
            self._event(run_id, "step_fallback",
                        f"{step.get('failed_tool')} en erreur, bascule vers {execution.get('tool')}",
                        str(step.get("id") or ""),
                        {"errors": execution.get("errors")})
        for path in _paths_in(output)[:20]:
            try:
                self.artifacts.add(
                    run_id, path, kind=path.suffix.lstrip("."),
                    producer=str(execution.get("tool") or ""),
                    step_id=str(step.get("id") or ""), metadata={"source": "tool_output"})
            except Exception as exc:
                self._event(run_id, "artifact_error", f"{path}: {exc}", str(step.get("id") or ""))
        existing = self.artifacts.list(run_id)
        compose_later = any(
            str(other.get("id")) != str(step.get("id"))
            and str(step.get("id")) in (other.get("depends_on") or [])
            for other in (state.get("queue") or []))
        evaluation = self.evaluator.evaluate_step(
            run["objective"], step, output, existing, compose_later=compose_later)
        step["attempts"] = int(step.get("attempts") or 0) + 1
        step["output"] = output[:12000]
        step["used_tool"] = execution.get("tool")
        step["evaluation"] = evaluation
        step["finished"] = _now()
        if evaluation.get("passed") and execution.get("ok"):
            step["status"] = "done"
            state.setdefault("completed", []).append({
                "id": step.get("id"), "tool": step.get("used_tool") or step.get("tool"),
                "args": step.get("args") or {}, "output": output[:6000],
                "evaluation": evaluation, "ts": _now()})
            state.setdefault("outputs", {})[str(step.get("id"))] = {
                "output": output, "project": "", "result": output}
            state["deliverables"] = [a.get("id") for a in existing]
            self._event(run_id, "step_done", f"{step.get('tool')} termine",
                        str(step.get("id") or ""), {"score": evaluation.get("score")})
        else:
            step["defects"] = evaluation.get("defects") or []
            fallbacks = [f for f in (step.get("fallback") or [])
                         if isinstance(f, dict) and f.get("tool")
                         and str(f.get("tool")) != str(step.get("tool"))]
            if fallbacks and not step.get("fallback_used"):
                nxt = fallbacks[0]
                step["fallback_used"] = True
                step["failed_tool"] = step.get("tool")
                step["tool"] = str(nxt.get("tool"))
                step["args"] = self._resolve(nxt.get("args") or {}, state.get("outputs") or {})
                step["attempts"] = 0
                step["status"] = "todo"
                self._event(run_id, "step_fallback",
                            f"{step.get('failed_tool')} defectueux, bascule vers {step.get('tool')}",
                            str(step.get("id") or ""),
                            {"defects": evaluation.get("defects") or []})
            elif int(step.get("attempts") or 0) < self.max_step_attempts:
                step["status"] = "todo"
                self._event(run_id, "step_retry",
                            f"{step.get('tool')} : {'; '.join(evaluation.get('defects') or ['sortie invalide'])[:600]}",
                            str(step.get("id") or ""))
            else:
                step["status"] = "failed"
                state.setdefault("failed", []).append({
                    "id": step.get("id"), "tool": step.get("tool"),
                    "defects": evaluation.get("defects") or [], "output": output[:4000]})
                state["needs_replan"] = True
                self._event(run_id, "step_failed",
                            f"{step.get('tool')} : {'; '.join(evaluation.get('defects') or ['echec'])[:600]}",
                            str(step.get("id") or ""))
        state["last_eval"] = evaluation
        state["current_step"] = ""
        state["next_run"] = _now() + self.interval
        self._save_run(run, state=state, cycle=run["cycle"], next_run=state["next_run"])
        return self.status(run_id)

    async def _replan(self, run: dict) -> dict:
        state = run["state"]
        replans = int(state.get("replans") or 0)
        if replans >= int(state.get("max_replans") or self.max_replans):
            return self._finalize(run, blocked_reason="replanification impossible apres plusieurs echecs")
        done = ", ".join(str(c.get("tool")) for c in state.get("completed", [])) or "aucune"
        failed = "; ".join("; ".join(str(d) for d in f.get("defects", []))
                           for f in state.get("failed", []))[:1000]
        try:
            plan = self.plan_fn(run["objective"], state.get("files") or [])
        except Exception as exc:
            return self._finalize(run, blocked_reason=f"replanification en erreur : {exc}")
        completed_tools = {str(c.get("tool")) for c in state.get("completed", [])}
        failed_tools = {str(f.get("tool")) for f in state.get("failed", [])}
        new_steps = []
        for index, raw in enumerate(plan.get("steps") or []):
            step = dict(raw)
            tool = str(step.get("tool") or "")
            if not tool or tool in completed_tools:
                continue
            if tool in failed_tools:
                fallback = next((f for f in (step.get("fallback") or [])
                                 if isinstance(f, dict) and f.get("tool")
                                 and str(f.get("tool")) not in failed_tools
                                 and str(f.get("tool")) not in completed_tools), None)
                if not fallback:
                    continue
                step["failed_tool"] = tool
                step["tool"] = str(fallback.get("tool"))
                step["args"] = fallback.get("args") or {}
                step["fallback_used"] = True
            step["id"] = f"r{replans + 1}-{step.get('id') or index + 1}"
            step["status"] = "todo"
            step["attempts"] = 0
            step["timeout"] = float(step.get("timeout") or 0)
            new_steps.append(step)
        if not new_steps:
            return self._finalize(run, blocked_reason="aucune nouvelle etape exploitable apres echec")
        state["queue"] = new_steps
        state["replans"] = replans + 1
        state["needs_replan"] = False
        state["next_run"] = _now()
        state["history"] = (state.get("history") or [])[-20:] + [{
            "ts": _now(), "event": "replan", "steps": [s.get("tool") for s in new_steps],
            "reason": failed[:800]}]
        self._save_run(run, state=state, status="active", next_run=state["next_run"])
        self._event(run["id"], "replanned", f"{len(new_steps)} etape(s) corrective(s)",
                    payload={"reason": failed[:1000]})
        return {"ok": True, "replanned": len(new_steps),
                "run": self._public(self._get_run(run["id"]))}

    def _finalize(self, run: dict, blocked_reason: str = "") -> dict:
        state = run["state"]
        artifacts = self.artifacts.list(run["id"])
        outputs = [str(c.get("output") or "") for c in state.get("completed", [])]
        evaluation = self.evaluator.evaluate_final(
            run["objective"], run.get("acceptance") or [], outputs, artifacts)
        passed = bool(evaluation.get("passed")) and not blocked_reason
        status = "done" if passed else "blocked"
        state["final"] = evaluation
        state["blocked_reason"] = "" if passed else (blocked_reason or "; ".join(evaluation.get("defects") or []))
        state["deliverables"] = [a["id"] for a in artifacts]
        state["next_run"] = 0
        if passed:
            try:
                skill = self.skills.record(run["id"], run["objective"], state.get("completed", []),
                                           artifacts, evaluation)
                state["skill_id"] = skill.get("id")
            except Exception as exc:
                self._event(run["id"], "skill_error", str(exc))
        self._save_run(run, state=state, status=status, next_run=0,
                       last_error="" if passed else state["blocked_reason"],
                       finished=_now())
        try:
            self.missions.set_status(run["mission_id"], "done" if passed else "blocked")
            self.missions.append_journal(
                run["mission_id"],
                "Mission autonome terminee" if passed else f"Mission autonome bloquee : {state['blocked_reason']}")
        except Exception:
            pass
        self._event(run["id"], "finished",
                    "objectif atteint" if passed else state["blocked_reason"],
                    payload=evaluation)
        return self.status(run["id"])

    def _public(self, run: dict) -> dict:
        state = run.get("state") or {}
        return {
            "id": run["id"], "mission_id": run.get("mission_id"),
            "objective": run.get("objective"), "status": run.get("status"),
            "cycle": run.get("cycle"), "max_cycles": run.get("max_cycles"),
            "deadline": state.get("deadline"), "next_run": state.get("next_run"),
            "current_step": state.get("current_step", ""),
            "completed": len(state.get("completed", [])),
            "remaining": len([s for s in state.get("queue", []) if s.get("status") == "todo"]),
            "failed": len(state.get("failed", [])), "replans": state.get("replans", 0),
            "last_eval": state.get("last_eval") or {},
            "blocked_reason": state.get("blocked_reason", ""),
            "skill_id": state.get("skill_id", ""),
            "needs_input": state.get("needs_input", False),
            "question": state.get("question", ""),
        }

    def status(self, run_id: str) -> dict:
        run = self._get_run(run_id)
        if not run:
            return {"ok": False, "error": "mission autonome introuvable"}
        mission = self.missions.get_mission(run["mission_id"]) or {}
        return {"ok": True, "run": self._public(run), "state": run["state"],
                "acceptance": run.get("acceptance") or [], "mission": mission,
                "artifacts": self.artifacts.list(run_id),
                "events": self.events(run_id, limit=50)}

    def list(self, status: str = "", limit: int = 50) -> list[dict]:
        conn = self._conn()
        try:
            if status:
                rows = conn.execute("SELECT * FROM autonomy_runs WHERE status=? "
                                    "ORDER BY updated DESC LIMIT ?",
                                    (status, int(limit))).fetchall()
            else:
                rows = conn.execute("SELECT * FROM autonomy_runs ORDER BY updated DESC LIMIT ?",
                                    (int(limit),)).fetchall()
            return [self._public({**dict(r), "state": _loads(r["state_json"], {})}) for r in rows]
        finally:
            conn.close()

    async def tick(self, run_id: str = "", force: bool = False) -> dict:
        async with self._lock:
            if run_id:
                return await self._advance(run_id, force=force)
            conn = self._conn()
            try:
                rows = conn.execute(
                    "SELECT id FROM autonomy_runs WHERE status='active' AND next_run<=? "
                    "ORDER BY next_run LIMIT 5", (_now(),)).fetchall()
            finally:
                conn.close()
            results = []
            for row in rows:
                try:
                    results.append(await self._advance(str(row["id"])))
                except Exception as exc:
                    self._event(str(row["id"]), "cycle_error", f"{type(exc).__name__}: {exc}")
                    results.append({"ok": False, "error": str(exc)})
            return {"ok": True, "advanced": len(results), "results": results}

    def start_background(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop = False
        self._task = asyncio.create_task(self._run_forever(), name="autonomy-controller")

    async def stop_background(self) -> None:
        self._stop = True
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _run_forever(self) -> None:
        while not self._stop:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print(f"[autonomy] tick: {type(exc).__name__}: {exc}", flush=True)
            await asyncio.sleep(self.interval)

    def pause(self, run_id: str) -> dict:
        run = self._get_run(run_id)
        if not run:
            return {"ok": False, "error": "mission autonome introuvable"}
        self._save_run(run, status="paused")
        try:
            self.missions.set_status(run["mission_id"], "paused")
        except Exception:
            pass
        self._event(run_id, "paused", "pause demandee")
        return self.status(run_id)

    def resume(self, run_id: str) -> dict:
        run = self._get_run(run_id)
        if not run:
            return {"ok": False, "error": "mission autonome introuvable"}
        state = run["state"]
        state["next_run"] = _now()
        self._save_run(run, state=state, status="active", next_run=state["next_run"],
                       last_error="", finished=0)
        try:
            self.missions.set_status(run["mission_id"], "active")
        except Exception:
            pass
        self._event(run_id, "resumed", "reprise demandee")
        return self.status(run_id)

    def cancel(self, run_id: str) -> dict:
        run = self._get_run(run_id)
        if not run:
            return {"ok": False, "error": "mission autonome introuvable"}
        self._save_run(run, status="cancelled", next_run=0, finished=_now())
        try:
            self.missions.set_status(run["mission_id"], "stopped")
        except Exception:
            pass
        self._event(run_id, "cancelled", "annulation demandee")
        return self.status(run_id)

    def answer(self, run_id: str) -> str:
        data = self.status(run_id)
        if not data.get("ok"):
            return data.get("error") or "mission introuvable"
        run = data["run"]
        lines = [f"Objectif : {run.get('objective')}",
                 f"Statut : {run.get('status')} - cycle {run.get('cycle')} - "
                 f"{run.get('completed')} etape(s) terminee(s) - {run.get('remaining')} restante(s)"]
        if run.get("blocked_reason"):
            lines.append(f"Blocage : {run['blocked_reason']}")
        if run.get("last_eval"):
            ev = run["last_eval"]
            lines.append(f"Evaluation : score {ev.get('score')} - "
                         f"{len(ev.get('defects') or [])} defaut(s)")
        arts = data.get("artifacts") or []
        if arts:
            lines.append("Livrables :")
            for art in arts[:20]:
                lines.append(f"- {art.get('kind')} : {art.get('path')}")
        return "\n".join(lines)
