# -*- coding: utf-8 -*-
"""Boucle revenu : mandat, opportunités, propositions, pipeline, encaissements.

Ce module ne « fait » pas d'argent : il outille une boucle mesurable.

    1. un mandat (objectif, canaux, budget, délai, contraintes) ;
    2. des opportunités réelles (saisies ou extraites d'une page publique) ;
    3. un score déterministe (compétences réelles, budget, risque) ;
    4. des propositions rédigées à partir du profil VÉRIFIÉ (aucune invention :
       les champs manquants restent des emplacements explicites) ;
    5. un pipeline (repéré → qualifié → proposition → envoyé → réponse → gagné) ;
    6. des encaissements enregistrés et un rapport calculé, jamais estimé.

L'envoi d'une proposition et la publication d'un article restent des actes
déclenchés explicitement (le module n'a aucune API d'envoi de message).
"""
from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from gateway.agent import env_scope

_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_DIR = _ROOT / "runtime" / "revenue"
REVENUE_DIR = Path(os.getenv("REVENUE_DIR", str(_DEFAULT_DIR)))
DB_PATH = Path(os.getenv("REVENUE_DB", str(REVENUE_DIR / "revenue.db")))

STATUSES = ("new", "qualified", "proposal", "sent", "replied", "interview",
            "won", "lost", "ignored")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ventures (
    id TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '',
    objective TEXT NOT NULL DEFAULT '', channels TEXT NOT NULL DEFAULT '',
    deadline TEXT NOT NULL DEFAULT '', constraints TEXT NOT NULL DEFAULT '',
    budget REAL NOT NULL DEFAULT 0, currency TEXT NOT NULL DEFAULT 'EUR',
    status TEXT NOT NULL DEFAULT 'active', env TEXT NOT NULL DEFAULT 'prod',
    created REAL NOT NULL, updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS profile (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    data TEXT NOT NULL DEFAULT '{}', updated REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS opportunities (
    id TEXT PRIMARY KEY, venture_id TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '', client TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '', budget_text TEXT NOT NULL DEFAULT '',
    budget_min REAL NOT NULL DEFAULT 0, budget_max REAL NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT '', budget_kind TEXT NOT NULL DEFAULT 'unknown',
    deadline TEXT NOT NULL DEFAULT '', score REAL NOT NULL DEFAULT 0,
    reasons TEXT NOT NULL DEFAULT '[]', risk TEXT NOT NULL DEFAULT 'unknown',
    status TEXT NOT NULL DEFAULT 'new', notes TEXT NOT NULL DEFAULT '',
    env TEXT NOT NULL DEFAULT 'prod',
    created REAL NOT NULL, updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_opp_status ON opportunities(status, score DESC);
CREATE INDEX IF NOT EXISTS idx_opp_url ON opportunities(url);
CREATE TABLE IF NOT EXISTS proposals (
    id TEXT PRIMARY KEY, opportunity_id TEXT NOT NULL DEFAULT '',
    venture_id TEXT NOT NULL DEFAULT '', language TEXT NOT NULL DEFAULT 'fr',
    content TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'draft',
    env TEXT NOT NULL DEFAULT 'prod',
    created REAL NOT NULL, sent REAL NOT NULL DEFAULT 0,
    outcome TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS revenues (
    id TEXT PRIMARY KEY, venture_id TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '', amount REAL NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'EUR', label TEXT NOT NULL DEFAULT '',
    ref TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'declared',
    env TEXT NOT NULL DEFAULT 'prod',
    occurred REAL NOT NULL, created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS scans (
    id TEXT PRIMARY KEY, venture_id TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '', candidates INTEGER NOT NULL DEFAULT 0,
    imported INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
    env TEXT NOT NULL DEFAULT 'prod', created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS publications (
    id TEXT PRIMARY KEY, env TEXT NOT NULL DEFAULT 'prod',
    provider TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'draft', external_id TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '', meta TEXT NOT NULL DEFAULT '{}',
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_publications_env ON publications(env, created DESC);
"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now() -> float:
    return time.time()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts or 0), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _uid(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def _norm(text: Any) -> str:
    value = unicodedata.normalize("NFKD", str(text or "")).lower()
    return "".join(ch for ch in value if not unicodedata.combining(ch))


def _tokens(text: Any, min_len: int = 3) -> List[str]:
    return [t for t in re.split(r"[^a-z0-9]+", _norm(text)) if len(t) >= min_len]


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _clean(text: Any, limit: int = 4000) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def _num(value: str, k: bool = False) -> float:
    raw = str(value or "").replace(" ", "").replace("\u202f", "").replace(",", ".")
    try:
        number = float(raw)
    except ValueError:
        return 0.0
    return number * 1000.0 if k else number


_CURRENCY = [("€", "EUR"), ("eur", "EUR"), ("$", "USD"), ("usd", "USD"),
             ("£", "GBP"), ("gbp", "GBP"), ("mad", "MAD"), ("dh", "MAD")]

_RISK_PATTERNS = [
    (r"\b(gratuit|non paye|non payé|test non paye|test non payé|sans remuneration|"
     r"sans rémunération)\b", "travail non rémunéré"),
    (r"\b(frais de dossier|frais d.inscription|avance|caution|investissement initial)\b",
     "avance/frais demandés"),
    (r"\b(crypto|bitcoin|usdt|wallet)\b", "paiement crypto"),
    (r"\b(telegram|whatsapp)\b", "contact hors plateforme"),
    (r"\b(formation payante|revenus? passifs? garantis?|argent facile|"
     r"gains? garantis?)\b", "promesse de gains"),
]


def parse_budget(text: str) -> Dict[str, Any]:
    """Extrait un budget réel d'un texte libre. Ne devine rien d'absent."""
    raw = _clean(text, 200)
    low = _norm(raw)
    out: Dict[str, Any] = {"min": 0.0, "max": 0.0, "currency": "", "kind": "unknown",
                           "text": raw}
    if not raw:
        return out
    for token, currency in _CURRENCY:
        if token in low:
            out["currency"] = currency
            break
    if re.search(r"(/\s*h\b|par heure|hourly|/heure|de l.?heure)", low):
        out["kind"] = "hourly"
    elif re.search(r"(/\s*j\b|par jour|/day|daily|par journee|par journée)", low):
        out["kind"] = "daily"
    elif re.search(r"(/ ?mois|par mois|monthly|mensuel)", low):
        out["kind"] = "monthly"
    else:
        out["kind"] = "fixed"
    numbers = re.findall(r"(\d+(?:[.,]\d+)?)\s*(k)?", low)
    values: List[float] = []
    for value, thousand in numbers:
        number = _num(value, bool(thousand))
        if number > 0:
            values.append(number)
    if not values:
        return out
    out["min"] = min(values)
    out["max"] = max(values)
    return out


def _risk_of(text: str) -> Tuple[str, List[str]]:
    low = _norm(text)
    hits: List[str] = []
    for pattern, label in _RISK_PATTERNS:
        if re.search(pattern, low):
            hits.append(label)
    if not hits:
        return "low", []
    return ("high" if len(hits) >= 2 else "medium"), hits


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

class RevenueService:
    def __init__(self, db_path: Optional[Path | str] = None) -> None:
        self.db_path = Path(db_path or DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=20)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init(self) -> None:
        conn = self._conn()
        try:
            conn.executescript(_SCHEMA)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(revenues)")}
            if "status" not in columns:
                conn.execute("ALTER TABLE revenues ADD COLUMN status TEXT NOT NULL DEFAULT 'declared'")
            env_scope.ensure_env_columns(conn, env_scope.REVENUE_TABLES)
            conn.commit()
        finally:
            conn.close()
        # Migration idempotente : les anciennes données de démonstration sont
        # marquées `proof`, jamais supprimées.
        try:
            env_scope.migrate_revenue_proof_rows(self.db_path)
        except Exception:  # noqa: BLE001 — la migration ne bloque jamais le service
            pass

    # -- mandat / profil ---------------------------------------------------

    def create_venture(self, name: str, objective: str, channels: str = "",
                       deadline: str = "", constraints: str = "",
                       budget: float = 0.0, currency: str = "EUR",
                       env: str = "prod") -> Dict[str, Any]:
        goal = _clean(objective, 4000)
        if not goal:
            raise ValueError("objectif obligatoire")
        now = _now()
        scope = env_scope.normalize_env(env)
        venture = {
            "id": _uid("ven"),
            "name": _clean(name, 160) or goal[:60],
            "objective": goal,
            "channels": _clean(channels, 500),
            "deadline": _clean(deadline, 40),
            "constraints": _clean(constraints, 2000),
            "budget": float(budget or 0),
            "currency": _clean(currency, 8) or "EUR",
            "status": "active",
            "env": scope,
            "created": now,
            "updated": now,
        }
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO ventures(id,name,objective,channels,deadline,constraints,"
                "budget,currency,status,env,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (venture["id"], venture["name"], venture["objective"],
                 venture["channels"], venture["deadline"], venture["constraints"],
                 venture["budget"], venture["currency"], venture["status"], scope,
                 now, now))
            conn.commit()
        finally:
            conn.close()
        return venture

    def ventures(self, env: str = "prod") -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM ventures WHERE env=? ORDER BY created DESC",
                (env_scope.normalize_env(env),)).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    def venture(self, venture_id: str) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM ventures WHERE id=?", (str(venture_id),)).fetchone()
        finally:
            conn.close()
        return dict(row) if row else None

    def set_profile(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        data = self.profile()
        for key, value in (patch or {}).items():
            if value is None:
                continue
            if key in ("skills", "services", "portfolio", "languages"):
                if isinstance(value, str):
                    value = [v.strip() for v in re.split(r"[,;\n]", value) if v.strip()]
                data[key] = list(value)
            else:
                data[key] = value
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO profile(id,data,updated) VALUES(1,?,?) "
                "ON CONFLICT(id) DO UPDATE SET data=excluded.data, updated=excluded.updated",
                (_json(data), _now()))
            conn.commit()
        finally:
            conn.close()
        return data

    def profile(self) -> Dict[str, Any]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT data FROM profile WHERE id=1").fetchone()
        finally:
            conn.close()
        if not row:
            return {"name": "", "skills": [], "services": [], "portfolio": [],
                    "hourly_rate": 0, "languages": ["fr"], "bio": "", "site": "",
                    "location": ""}
        try:
            data = json.loads(row["data"] or "{}")
        except Exception:
            data = {}
        base = {"name": "", "skills": [], "services": [], "portfolio": [],
                "hourly_rate": 0, "languages": ["fr"], "bio": "", "site": "",
                "location": ""}
        base.update(data)
        return base

    # -- opportunités ------------------------------------------------------

    def add_opportunity(self, venture_id: str, title: str, url: str = "",
                        source: str = "", description: str = "", client: str = "",
                        budget_text: str = "", deadline: str = "", notes: str = "",
                        skills_text: str = "", env: str = "") -> Dict[str, Any]:
        name = _clean(title, 300)
        if not name:
            raise ValueError("titre obligatoire")
        link = _clean(url, 1000)
        scope = env_scope.normalize_env(env) if env else ""
        if not scope and venture_id:
            parent = self.venture(venture_id)
            scope = env_scope.normalize_env((parent or {}).get("env"))
        scope = scope or "prod"
        conn = self._conn()
        try:
            if link:
                row = conn.execute("SELECT * FROM opportunities WHERE url=?",
                                   (link,)).fetchone()
                if row:
                    return {"existing": True, **dict(row)}
        finally:
            conn.close()
        profile = self.profile()
        opportunity = {
            "id": _uid("opp"),
            "venture_id": str(venture_id or ""),
            "source": _clean(source, 200) or (re.sub(r"^https?://(www\.)?", "", link).split("/")[0]
                                              if link else "manuel"),
            "url": link,
            "title": name,
            "client": _clean(client, 200),
            "description": _clean(description, 8000),
            "budget_text": _clean(budget_text, 300),
            "deadline": _clean(deadline, 60),
            "notes": _clean(notes, 2000),
            "env": scope,
        }
        parsed = parse_budget(opportunity["budget_text"])
        opportunity.update({
            "budget_min": parsed["min"], "budget_max": parsed["max"],
            "currency": parsed["currency"], "budget_kind": parsed["kind"],
        })
        score, reasons, risk = self._score(profile, opportunity,
                                           skills_text=skills_text)
        opportunity["score"] = score
        opportunity["reasons"] = _json(reasons)
        opportunity["risk"] = risk
        now = _now()
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO opportunities(id,venture_id,source,url,title,client,"
                "description,budget_text,budget_min,budget_max,currency,budget_kind,"
                "deadline,score,reasons,risk,status,notes,env,created,updated) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (opportunity["id"], opportunity["venture_id"], opportunity["source"],
                 opportunity["url"], opportunity["title"], opportunity["client"],
                 opportunity["description"], opportunity["budget_text"],
                 opportunity["budget_min"], opportunity["budget_max"],
                 opportunity["currency"], opportunity["budget_kind"],
                 opportunity["deadline"], score, opportunity["reasons"], risk,
                 "new", opportunity["notes"], scope, now, now))
            conn.commit()
        finally:
            conn.close()
        opportunity["reasons"] = reasons
        opportunity["status"] = "new"
        opportunity["created"] = now
        opportunity["updated"] = now
        return opportunity

    def _score(self, profile: Dict[str, Any], opportunity: Dict[str, Any],
               skills_text: str = "") -> Tuple[float, List[str], str]:
        reasons: List[str] = []
        blob = " ".join([str(opportunity.get("title") or ""),
                         str(opportunity.get("description") or ""),
                         str(opportunity.get("notes") or ""), str(skills_text or "")])
        text_tokens = set(_tokens(blob))
        skills = [str(s) for s in (profile.get("skills") or [])]
        hits = [s for s in skills
                if _norm(s) in _norm(blob)
                or any(t in text_tokens for t in _tokens(s, 4))]
        score = 30.0
        if skills:
            ratio = min(1.0, len(hits) / max(1.0, min(2.0, len(skills) / 2.0)))
            score += 40.0 * ratio
            reasons.append(f"compétences: {len(hits)}/{len(skills)}"
                           + (f" ({', '.join(hits[:4])})" if hits else ""))
            if not hits:
                score -= 15.0
                reasons.append("aucune compétence du profil ne correspond")
        rate = float(profile.get("hourly_rate") or 0)
        budget_min = float(opportunity.get("budget_min") or 0)
        budget_max = float(opportunity.get("budget_max") or 0)
        kind = str(opportunity.get("budget_kind") or "unknown")
        if budget_max > 0:
            if kind == "hourly" and rate > 0:
                ratio = min(1.0, budget_max / rate)
                score += 20.0 * ratio
                reasons.append(f"taux horaire {budget_max:g} vs {rate:g}")
            elif kind == "hourly":
                score += 10.0
                reasons.append(f"taux horaire {budget_max:g}")
            elif rate > 0:
                ratio = min(1.0, budget_max / (rate * 16.0))
                score += 20.0 * ratio
                reasons.append(f"budget {budget_max:g} vs ~{rate * 16:g} (2 j)")
            else:
                score += 8.0
                reasons.append(f"budget {budget_max:g}")
        else:
            reasons.append("budget non chiffré")
        risk, risk_hits = _risk_of(blob)
        if risk_hits:
            score -= 25.0
            reasons.append("risque: " + ", ".join(risk_hits))
        if re.search(r"\b(urgent|immédiat|immediat|asap|dès que possible|des que possible)\b",
                     _norm(blob)):
            score += 5.0
            reasons.append("délai court (prime)")
        if len(str(opportunity.get("description") or "")) > 150:
            score += 5.0
            reasons.append("besoin détaillé")
        if opportunity.get("deadline"):
            reasons.append(f"échéance {opportunity['deadline']}")
        score = max(0.0, min(100.0, round(score, 1)))
        return score, reasons, risk

    def rescore(self, opportunity_id: str) -> Dict[str, Any]:
        opportunity = self.get_opportunity(opportunity_id)
        if not opportunity:
            return {"ok": False, "error": f"opportunité inconnue : {opportunity_id}"}
        score, reasons, risk = self._score(self.profile(), opportunity)
        conn = self._conn()
        try:
            conn.execute("UPDATE opportunities SET score=?, reasons=?, risk=?, updated=? "
                         "WHERE id=?", (score, _json(reasons), risk, _now(),
                                        opportunity_id))
            conn.commit()
        finally:
            conn.close()
        return {"ok": True, "id": opportunity_id, "score": score,
                "reasons": reasons, "risk": risk}

    def get_opportunity(self, opportunity_id: str) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM opportunities WHERE id=?",
                               (str(opportunity_id),)).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        item = dict(row)
        item["reasons"] = json.loads(item.get("reasons") or "[]")
        return item

    def list_opportunities(self, venture_id: str = "", status: str = "",
                           limit: int = 50, env: str = "prod") -> List[Dict[str, Any]]:
        query = "SELECT * FROM opportunities WHERE env=?"
        params: List[Any] = [env_scope.normalize_env(env)]
        if venture_id:
            query += " AND venture_id=?"
            params.append(str(venture_id))
        if status:
            query += " AND status=?"
            params.append(str(status))
        query += " ORDER BY score DESC, created DESC LIMIT ?"
        params.append(max(1, min(500, int(limit))))
        conn = self._conn()
        try:
            rows = conn.execute(query, params).fetchall()
        finally:
            conn.close()
        out = []
        for row in rows:
            item = dict(row)
            item["reasons"] = json.loads(item.get("reasons") or "[]")
            out.append(item)
        return out

    def update_opportunity(self, opportunity_id: str, status: str = "",
                           notes: str = "") -> Dict[str, Any]:
        if status and status not in STATUSES:
            raise ValueError(f"statut inconnu : {status} (attendu : {', '.join(STATUSES)})")
        sets = ["updated=?"]
        params: List[Any] = [_now()]
        if status:
            sets.append("status=?")
            params.append(status)
        if notes:
            sets.append("notes=?")
            params.append(_clean(notes, 2000))
        params.append(str(opportunity_id))
        conn = self._conn()
        try:
            cur = conn.execute(f"UPDATE opportunities SET {', '.join(sets)} WHERE id=?",
                               params)
            conn.commit()
        finally:
            conn.close()
        if cur.rowcount == 0:
            return {"ok": False, "error": f"opportunité inconnue : {opportunity_id}"}
        return {"ok": True, "id": opportunity_id, "status": status or None}

    # -- propositions ------------------------------------------------------

    def draft_proposal(self, opportunity_id: str, language: str = "",
                       tone: str = "", price_hint: str = "") -> Dict[str, Any]:
        opportunity = self.get_opportunity(opportunity_id)
        if not opportunity:
            return {"ok": False, "error": f"opportunité inconnue : {opportunity_id}"}
        profile = self.profile()
        lang = (language or (profile.get("languages") or ["fr"])[0] or "fr").lower()
        content = _proposal_text(profile, opportunity, "en" if lang.startswith("en") else "fr",
                                 tone=tone, price_hint=price_hint)
        proposal = {"id": _uid("prop"), "opportunity_id": opportunity_id,
                    "venture_id": opportunity.get("venture_id") or "",
                    "language": lang, "content": content, "status": "draft",
                    "env": env_scope.normalize_env(opportunity.get("env")),
                    "created": _now()}
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO proposals(id,opportunity_id,venture_id,language,content,"
                "status,env,created) VALUES(?,?,?,?,?,?,?,?)",
                (proposal["id"], opportunity_id, proposal["venture_id"], lang,
                 content, "draft", proposal["env"], proposal["created"]))
            conn.execute("UPDATE opportunities SET status='proposal', updated=? WHERE id=?",
                         (_now(), opportunity_id))
            conn.commit()
        finally:
            conn.close()
        proposal["missing"] = _missing_profile(profile)
        return {"ok": True, **proposal}

    def list_proposals(self, opportunity_id: str = "", limit: int = 30,
                       env: str = "prod") -> List[Dict[str, Any]]:
        query = "SELECT * FROM proposals WHERE env=?"
        params: List[Any] = [env_scope.normalize_env(env)]
        if opportunity_id:
            query += " AND opportunity_id=?"
            params.append(str(opportunity_id))
        query += " ORDER BY created DESC LIMIT ?"
        params.append(max(1, min(200, int(limit))))
        conn = self._conn()
        try:
            rows = conn.execute(query, params).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    def mark_sent(self, proposal_id: str) -> Dict[str, Any]:
        now = _now()
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM proposals WHERE id=?",
                               (str(proposal_id),)).fetchone()
            if not row:
                return {"ok": False, "error": f"proposition inconnue : {proposal_id}"}
            conn.execute("UPDATE proposals SET status='sent', sent=? WHERE id=?",
                         (now, str(proposal_id)))
            conn.execute("UPDATE opportunities SET status='sent', updated=? WHERE id=?",
                         (now, row["opportunity_id"]))
            conn.commit()
        finally:
            conn.close()
        return {"ok": True, "id": proposal_id, "status": "sent", "sent_at": _iso(now)}

    # -- revenus -----------------------------------------------------------

    def record_revenue(self, amount: float, source: str = "", label: str = "",
                       venture_id: str = "", currency: str = "EUR",
                       ref: str = "", occurred: str = "", env: str = "prod",
                       status: str = "declared") -> Dict[str, Any]:
        """Enregistre un encaissement DÉCLARÉ (jamais « confirmé » d'office).

        Exige une référence de preuve (plateforme, facture, transaction), un
        montant strictement positif, une devise et une date. La confirmation
        est un acte séparé (`confirm_revenue`).
        """
        try:
            value = float(amount)
        except (TypeError, ValueError):
            return {"ok": False, "error": "montant numérique requis"}
        if value <= 0:
            return {"ok": False, "error": "montant nul ou négatif : rien à enregistrer"}
        reference = _clean(ref, 300)
        if not reference:
            return {"ok": False, "error": "référence de preuve obligatoire "
                                          "(plateforme, facture ou transaction)"}
        currency_code = _clean(currency, 8).upper()
        if not currency_code:
            return {"ok": False, "error": "devise obligatoire (ex. EUR, USD, MAD)"}
        occurred_text = _clean(occurred, 40)
        if not occurred_text:
            return {"ok": False, "error": "date de l'encaissement obligatoire (AAAA-MM-JJ)"}
        ts = _now()
        for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%SZ", "%d/%m/%Y"):
            try:
                ts = datetime.strptime(occurred_text, fmt).replace(tzinfo=timezone.utc).timestamp()
                break
            except ValueError:
                continue
        else:
            return {"ok": False, "error": f"date illisible : {occurred_text} (AAAA-MM-JJ)"}
        scope = env_scope.normalize_env(env)
        if not venture_id:
            scope = "prod" if env_scope.normalize_env(env) == "prod" else scope
        revenue = {"id": _uid("rev"), "venture_id": str(venture_id or ""),
                   "source": _clean(source, 160) or "manuel",
                   "amount": value, "currency": currency_code,
                   "label": _clean(label, 300), "ref": reference,
                   "status": "confirmed" if status == "confirmed" else "declared",
                   "env": scope, "occurred": ts, "created": _now()}
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO revenues(id,venture_id,source,amount,currency,label,ref,"
                "status,env,occurred,created) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (revenue["id"], revenue["venture_id"], revenue["source"], value,
                 revenue["currency"], revenue["label"], revenue["ref"],
                 revenue["status"], scope, ts, revenue["created"]))
            conn.commit()
        finally:
            conn.close()
        revenue["occurred_iso"] = _iso(ts)
        return {"ok": True, **revenue}

    def confirm_revenue(self, revenue_id: str) -> Dict[str, Any]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM revenues WHERE id=?",
                               (str(revenue_id),)).fetchone()
            if not row:
                return {"ok": False, "error": f"encaissement inconnu : {revenue_id}"}
            conn.execute("UPDATE revenues SET status='confirmed' WHERE id=?",
                         (str(revenue_id),))
            conn.commit()
        finally:
            conn.close()
        return {"ok": True, "id": revenue_id, "status": "confirmed",
                "amount": row["amount"], "currency": row["currency"],
                "ref": row["ref"]}

    def record_publication(self, provider: str, title: str, status: str,
                           external_id: str = "", url: str = "",
                           meta: Dict[str, Any] | None = None,
                           env: str = "prod") -> Dict[str, Any]:
        now = _now()
        item = {"id": _uid("pub"), "env": env_scope.normalize_env(env),
                "provider": _clean(provider, 60), "title": _clean(title, 300),
                "status": _clean(status, 30) or "draft",
                "external_id": _clean(external_id, 200), "url": _clean(url, 1000),
                "meta": meta or {}, "created": now}
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO publications(id,env,provider,title,status,external_id,url,"
                "meta,created) VALUES(?,?,?,?,?,?,?,?,?)",
                (item["id"], item["env"], item["provider"], item["title"],
                 item["status"], item["external_id"], item["url"],
                 _json(item["meta"]), now))
            conn.commit()
        finally:
            conn.close()
        item["created_iso"] = _iso(now)
        return {"ok": True, **item}

    def list_publications(self, env: str = "prod", limit: int = 30) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM publications WHERE env=? ORDER BY created DESC LIMIT ?",
                (env_scope.normalize_env(env), max(1, min(200, int(limit))))).fetchall()
        finally:
            conn.close()
        out = []
        for row in rows:
            item = dict(row)
            try:
                item["meta"] = json.loads(item.get("meta") or "{}")
            except Exception:
                item["meta"] = {}
            out.append(item)
        return out

    def report(self, days: int = 30, venture_id: str = "",
               env: str = "prod") -> Dict[str, Any]:
        since = _now() - max(1, int(days)) * 86400
        scope = env_scope.normalize_env(env)
        conn = self._conn()
        try:
            params: List[Any] = [since, scope]
            where = "occurred>=? AND env=?"
            if venture_id:
                where += " AND venture_id=?"
                params.append(str(venture_id))
            rows = conn.execute(
                f"SELECT source, currency, amount, label, occurred, venture_id, status "
                f"FROM revenues WHERE {where} ORDER BY occurred DESC", params).fetchall()
            vfilter = " AND venture_id=?" if venture_id else ""
            vparams: List[Any] = [scope] + ([venture_id] if venture_id else [])
            pipeline = conn.execute(
                "SELECT status, COUNT(*) AS n FROM opportunities WHERE env=?"
                + vfilter + " GROUP BY status", vparams).fetchall()
            sent = conn.execute(
                "SELECT COUNT(*) AS n FROM proposals WHERE env=? AND status IN "
                "('sent','replied','interview','won','lost')" + vfilter,
                vparams).fetchall()
            replies = conn.execute(
                "SELECT COUNT(*) AS n FROM opportunities WHERE env=? AND status IN "
                "('replied','interview','won')" + vfilter, vparams).fetchall()
            confirmed = conn.execute(
                f"SELECT COUNT(*) AS n FROM revenues WHERE {where} AND status='confirmed'",
                params).fetchall()
        finally:
            conn.close()
        by_source: Dict[str, float] = {}
        by_currency: Dict[str, float] = {}
        total = 0.0
        for row in rows:
            amount = float(row["amount"] or 0)
            total += amount
            by_source[str(row["source"])] = by_source.get(str(row["source"]), 0.0) + amount
            by_currency[str(row["currency"])] = by_currency.get(str(row["currency"]), 0.0) + amount
        sent_n = int(sent[0]["n"]) if sent else 0
        replies_n = int(replies[0]["n"]) if replies else 0
        confirmed_n = int(confirmed[0]["n"]) if confirmed else 0
        return {
            "ok": True,
            "env": scope,
            "period_days": int(days),
            "revenue_total": round(total, 2),
            "by_source": {k: round(v, 2) for k, v in by_source.items()},
            "by_currency": {k: round(v, 2) for k, v in by_currency.items()},
            "entries": len(rows),
            "confirmed_entries": confirmed_n,
            "declared_entries": max(0, len(rows) - confirmed_n),
            "pipeline": {str(r["status"]): int(r["n"]) for r in pipeline},
            "proposals_sent": sent_n,
            "replies": replies_n,
            "reply_rate": round(replies_n / sent_n, 3) if sent_n else 0.0,
            "latest": [
                {"source": r["source"], "amount": r["amount"], "currency": r["currency"],
                 "label": r["label"], "status": r["status"], "at": _iso(r["occurred"])}
                for r in rows[:10]
            ],
        }

    def review(self, venture_id: str = "", env: str = "prod") -> Dict[str, Any]:
        report = self.report(days=90, venture_id=venture_id, env=env)
        opportunities = self.list_opportunities(venture_id=venture_id, limit=500, env=env)
        sent = report.get("proposals_sent", 0)
        replies = report.get("replies", 0)
        revenue = report.get("revenue_total", 0.0)
        advice: List[str] = []
        stop = False
        if not opportunities:
            advice.append("aucune opportunité : lancer un scan ou en ajouter une")
        if sent == 0 and opportunities:
            advice.append("des opportunités existent mais aucune proposition envoyée")
        if sent >= 10 and replies == 0:
            advice.append("10+ propositions sans réponse : changer l'offre ou le ciblage, "
                          "pas augmenter le volume")
        if sent >= 20 and replies == 0:
            stop = True
            advice.append("règle d'arrêt atteinte (20 envois, 0 réponse) : revue obligatoire")
        if replies and revenue == 0:
            advice.append("des réponses mais aucun revenu enregistré : qualifier le budget "
                          "avant de produire, puis enregistrer l'encaissement réel")
        if revenue > 0:
            advice.append(f"revenu mesuré : {revenue:g} — rattacher chaque euro à sa source")
        return {
            "ok": True,
            "venture_id": venture_id or "(toutes)",
            "report": report,
            "opportunities": len(opportunities),
            "advice": advice,
            "stop_rule_triggered": stop,
            "next_actions": _next_actions(report, opportunities),
        }

    def summary(self, venture_id: str = "", env: str = "prod") -> Dict[str, Any]:
        ventures = ([self.venture(venture_id)] if venture_id else self.ventures(env=env))
        ventures = [v for v in ventures if v]
        opportunities = self.list_opportunities(venture_id=venture_id, limit=500, env=env)
        counts: Dict[str, int] = {}
        for item in opportunities:
            counts[str(item["status"])] = counts.get(str(item["status"]), 0) + 1
        return {
            "ok": True,
            "ventures": ventures,
            "profile_complete": not _missing_profile(self.profile()),
            "pipeline": counts,
            "opportunities": len(opportunities),
            "top": [
                {"id": o["id"], "title": o["title"], "score": o["score"],
                 "risk": o["risk"], "status": o["status"], "url": o.get("url", "")}
                for o in sorted(opportunities, key=lambda x: -float(x["score"] or 0))[:8]
            ],
            "snapshot": self.report(days=30, venture_id=venture_id, env=env),
        }

    # -- scan --------------------------------------------------------------

    def scan(self, url: str, venture_id: str = "", allow_private: bool = False,
             limit: int = 40, timeout: float = 45.0, storage_state: str = "",
             headless: bool = True, env: str = "prod") -> Dict[str, Any]:
        """Extrait des liens candidats d'une page publique et les importe.

        Ne remplit pas le contenu à la place du site : titre = texte du lien,
        description = contexte visible autour du lien. Aucune valeur inventée.

        ``storage_state`` permet de réutiliser une session déjà connectée
        (fichier JSON exporté par le moteur navigateur du Harness) pour voir les
        pages qui exigent un compte, sans redemander les identifiants.
        """
        link = str(url or "").strip()
        if not re.match(r"^https?://", link, re.I):
            return {"ok": False, "error": "URL http(s) requise"}
        if not allow_private:
            from gateway.harness import policies as harness_policies
            blocked, reason = harness_policies.is_host_blocked(link)
            if blocked:
                return {"ok": False, "error": f"page refusée : {reason}"}
        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"Playwright indisponible : {exc}"}
        candidates: List[Dict[str, str]] = []
        page_title = ""
        state_path = Path(storage_state) if str(storage_state or "").strip() else None
        if state_path is not None and not state_path.is_file():
            return {"ok": False, "error": f"storage_state introuvable : {state_path}"}
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(headless=bool(headless))
                try:
                    context = browser.new_context(
                        user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                                    "Chrome/145.0 Safari/537.36"),
                        storage_state=str(state_path) if state_path else None)
                    page = context.new_page()
                    page.set_default_timeout(int(timeout * 1000))
                    page.goto(link, wait_until="domcontentloaded",
                              timeout=int(timeout * 1000))
                    try:
                        page.wait_for_load_state("networkidle", timeout=8000)
                    except Exception:
                        pass
                    page_title = page.title()
                    candidates = page.evaluate(
                        """() => {
                          const out = [];
                          const seen = new Set();
                          for (const a of document.querySelectorAll('a[href]')) {
                            const text = (a.innerText || a.textContent || '')
                              .replace(/\\s+/g, ' ').trim();
                            const href = a.href || '';
                            if (!href || !/^https?:/i.test(href)) continue;
                            if (href.includes('#') || text.length < 15 || text.length > 180)
                              continue;
                            if (seen.has(href)) continue;
                            seen.add(href);
                            const box = a.closest('article, li, tr, section, div');
                            const ctx = (box ? (box.innerText || '') : '')
                              .replace(/\\s+/g, ' ').trim().slice(0, 500);
                            out.push({text, href, ctx});
                            if (out.length >= 300) break;
                          }
                          return out;
                        }""")
                finally:
                    browser.close()
        except Exception as exc:  # noqa: BLE001
            self._record_scan(venture_id, link, 0, 0, f"{type(exc).__name__}: {exc}", env=env)
            return {"ok": False, "error": f"chargement impossible : {type(exc).__name__}: {exc}"}

        skip_words = ("connexion", "login", "s'inscrire", "inscription", "accueil",
                      "contact", "mentions", "cgu", "cgv", "confidentialité",
                      "cookies", "paramètres", "aide", "support", "à propos",
                      "toutes les", "voir plus", "suivant", "précédent", "page")
        imported: List[Dict[str, Any]] = []
        skipped = 0
        for item in candidates[: max(1, min(200, int(limit) * 5))]:
            text = _clean(item.get("text"), 180)
            href = str(item.get("href") or "")
            low = _norm(text)
            if any(word in low for word in skip_words):
                skipped += 1
                continue
            if href.rstrip("/") == link.rstrip("/"):
                skipped += 1
                continue
            try:
                record = self.add_opportunity(
                    venture_id=venture_id, title=text, url=href,
                    description=item.get("ctx") or "", source=link, env=env)
            except Exception:
                skipped += 1
                continue
            if record.get("existing"):
                skipped += 1
                continue
            imported.append(record)
            if len(imported) >= max(1, min(200, int(limit))):
                break
        imported.sort(key=lambda x: -float(x.get("score") or 0))
        self._record_scan(venture_id, link, len(candidates), len(imported), env=env)
        return {
            "ok": True,
            "source": link,
            "page_title": page_title,
            "candidates": len(candidates),
            "imported": len(imported),
            "skipped": skipped,
            "top": [
                {"id": o["id"], "title": o["title"], "score": o["score"],
                 "url": o.get("url"), "risk": o.get("risk")}
                for o in imported[:10]
            ],
        }

    def _record_scan(self, venture_id: str, url: str, candidates: int,
                     imported: int, error: str = "", env: str = "prod") -> None:
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO scans(id,venture_id,url,candidates,imported,error,env,created) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (_uid("scan"), str(venture_id or ""), _clean(url, 1000),
                 int(candidates), int(imported), _clean(error, 1000),
                 env_scope.normalize_env(env), _now()))
            conn.commit()
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Rédaction de proposition
# ---------------------------------------------------------------------------

def _missing_profile(profile: Dict[str, Any]) -> List[str]:
    missing = []
    if not str(profile.get("name") or "").strip():
        missing.append("nom")
    if not profile.get("skills"):
        missing.append("compétences")
    if not profile.get("portfolio"):
        missing.append("références/portfolio")
    if not float(profile.get("hourly_rate") or 0):
        missing.append("tarif horaire")
    return missing


def _proposal_text(profile: Dict[str, Any], opportunity: Dict[str, Any],
                   lang: str, tone: str = "", price_hint: str = "") -> str:
    name = str(profile.get("name") or "").strip() or "[À COMPLÉTER : votre nom]"
    site = str(profile.get("site") or "").strip()
    skills = [str(s) for s in (profile.get("skills") or [])][:8]
    portfolio = profile.get("portfolio") or []
    rate = float(profile.get("hourly_rate") or 0)
    title = str(opportunity.get("title") or "").strip()
    client = str(opportunity.get("client") or "").strip()
    description = _clean(opportunity.get("description") or "", 700)
    budget = str(opportunity.get("budget_text") or "").strip()
    need = description or title
    refs = []
    for item in portfolio[:3]:
        if isinstance(item, dict):
            label = str(item.get("label") or item.get("title") or "").strip()
            url = str(item.get("url") or "").strip()
            if label or url:
                refs.append(f"- {label or 'référence'} : {url}".strip())
        elif str(item).strip():
            refs.append(f"- {str(item).strip()}")
    price_line = price_hint.strip()
    if not price_line and rate:
        price_line = (f"{rate:g} €/h" if lang == "fr" else f"€{rate:g}/h")
    if lang == "en":
        lines = [
            f"Subject: {title} — proposal from {name}",
            "",
            f"Hello {client or 'there'},",
            "",
            f"You are looking for: {need[:300]}",
            "",
            "What I can deliver:",
            f"- Skills: {', '.join(skills) if skills else '[TO COMPLETE: your skills]'}",
            "- A first concrete version, then adjustments based on your feedback.",
            "",
        ]
        if refs:
            lines += ["Recent work:", *refs, ""]
        if price_line or budget:
            lines += [f"Rate: {price_line or budget}", ""]
        lines += ["Two questions so the estimate is exact:",
                  "1. What is the final format you need?",
                  "2. What is your deadline?",
                  "",
                  f"Best regards,\n{name}" + (f"\n{site}" if site else "")]
    else:
        lines = [
            f"Objet : {title} — proposition de {name}",
            "",
            f"Bonjour {client or 'à l’équipe'},",
            "",
            f"Votre besoin : {need[:300]}",
            "",
            "Ce que je peux livrer :",
            f"- Compétences : {', '.join(skills) if skills else '[À COMPLÉTER : vos compétences]'}",
            "- Une première version concrète, puis des ajustements selon vos retours.",
            "",
        ]
        if refs:
            lines += ["Références :", *refs, ""]
        if price_line or budget:
            lines += [f"Tarif : {price_line or budget}", ""]
        lines += ["Deux questions pour chiffrer exactement :",
                  "1. Quel est le format final attendu ?",
                  "2. Quelle est votre échéance ?",
                  "",
                  f"Cordialement,\n{name}" + (f"\n{site}" if site else "")]
    text = "\n".join(lines)
    if tone == "court":
        text = "\n".join([line for line in lines if line.strip()][:12])
    return text


def _next_actions(report: Dict[str, Any], opportunities: List[Dict[str, Any]]) -> List[str]:
    actions = []
    new = [o for o in opportunities if o.get("status") == "new"]
    if new:
        actions.append(f"qualifier {min(5, len(new))} opportunité(s) la/les mieux notée(s)")
    if report.get("proposals_sent", 0) == 0 and opportunities:
        actions.append("rédiger puis envoyer une proposition réelle")
    if report.get("replies", 0) == 0 and report.get("proposals_sent", 0) >= 5:
        actions.append("relancer une fois les propositions sans réponse")
    if report.get("revenue_total", 0) == 0:
        actions.append("enregistrer tout encaissement réel dans revenue_record")
    actions.append("refaire un point dans 7 jours")
    return actions


_SERVICE: Optional[RevenueService] = None


def get_service() -> RevenueService:
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = RevenueService()
    return _SERVICE


def configure(service: RevenueService) -> None:
    global _SERVICE
    _SERVICE = service
