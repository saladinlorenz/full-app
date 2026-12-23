# -*- coding: utf-8 -*-
"""capacity — escaliers de capacités + compteurs de carburant.

Philosophie (validée avec l'utilisateur) : l'agent ne choisit JAMAIS une clé.
Il demande une CAPACITÉ ; le routeur applique trois étages, dans l'ordre :

    étage 0 — LOCAL      gratuit, illimité, hors-ligne  (llama, Piper, pdf_extract,
                         FTS5, searxng, stock déjà téléchargé)
    étage 1 — QUOTA      gratuit avec limites           (gemini ×4, groq ×3, glm,
                         openrouter, jina, llamaparse 10k crédits, owm 1000/j)
    étage 2 — BUDGET     payant, piloté par plafond     (moondream 5 $/mois,
                         elevenlabs, stability, replicate) — réservé aux tâches
                         marquées premium.

Garde-fous appliqués PAR LE CODE (pas des promesses de prompt) :
  * compteur mensuel persisté dans agent.db (table capacity_usage) ;
  * plafond mensuel par capacité : au-delà, l'escalier SAUTE l'étage et le
    message l'explique (« LlamaParse : 9 500 crédits ce mois -> mode fast ») ;
  * si toutes les routes d'une capacité sont mortes : réponse explicite avec
    diagnostic + suggestion de contournement — jamais de hang, jamais de faux.

Les capacités LLM pures sont déjà gérées par FreeLLMAPI (cooldowns/quotas par
clé) : capacity.py ne fait PAS doublon — il arbitre au-dessus (quelle
capacité pour quelle tâche) et suit ce que FreeLLMAPI ne voit pas.
"""
from __future__ import annotations

import datetime
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------- budgets
# Plafonds mensuels : choisis pour rester SOUS les quotas réels, afin que
# le système survive tout un mois sans surprise. Modifiables via config.yaml
# (section capacity_budgets) — chargés au runtime.
DEFAULT_BUDGETS: Dict[str, Dict[str, float]] = {
    "llamaparse":   {"credits": 9500},          # 10 000 crédits gratuits/mois — marge
    "moondream":    {"usd_cents": 90},          # CRÉDITS D'ESSAI gratuits (~1 $) — marge 90 ¢
    "elevenlabs":   {"chars": 9500},            # plan FREE : 10 000 caractères/mois (≈10 min)
    "openweathermap": {"calls": 950},           # 1 000/j gratuit -> par jour ci-dessous
    "google_maps":  {"calls": 5000},            # quota projet Google Cloud (crédit gratuit)
    "jina":         {"calls": 1500},            # forfait dev gratuit : compteurs prudents
    "newsapi":      {"calls": 90},              # 100 requêtes/jour gratuit — marge
    "stability":    {"calls": 25},              # crédits d'essai gratuits (~25 images)
    "replicate":    {"calls": 50},              # heures d'essai gratuites, très limité
}

# Licences des plans GRATUITS — appliqué par le code (route_allowed), pas par
# la bonne volonté du prompt. commercial=True (mission marquée commerciale)
# interdit toute route dont le palier free n'autorise pas l'usage commercial.
FREE_TIER_LICENSE: Dict[str, Dict[str, object]] = {
    "elevenlabs": {"commercial_ok": False, "note": "Free plan = licence NON commerciale (attributed)"},
    "stability":  {"commercial_ok": False, "note": "crédits d'essai : non commercial"},
    "replicate":  {"commercial_ok": False, "note": "essai gratuit : vérifier modèle par modèle"},
    "moondream":  {"commercial_ok": False, "note": "crédits d'essai hébergés"},
    "jina":       {"commercial_ok": False, "note": "clé dev gratuite : évaluation, pas production vendue"},
    "llamaparse": {"commercial_ok": True,  "note": "10k crédits gratuits, usage pro autorisé (vérif. ToS au passage payant)"},
    "openweathermap": {"commercial_ok": False, "note": "plan free: un seul endpoint OneCall, non commercial"},
}

# Drapeau « tâche commerciale » du moment : posé par l'orchestrateur/le
# scheduler quand la mission est marquée commerciale (métadonnée mission),
# lu par route_allowed(). Contextvar => parallèle-safe.
import contextvars
_comm_ctx: contextvars.ContextVar[bool] = contextvars.ContextVar("commercial", default=False)


def set_commercial(active: bool):
    return _comm_ctx.set(bool(active))


def clear_commercial(token=None):
    if token is not None:
        _comm_ctx.reset(token)


def is_commercial() -> bool:
    return bool(_comm_ctx.get())


def route_allowed(cap: str) -> tuple:
    """(autorisé, raison). Refus SI mission commerciale ET palier free
    non-commercial. La voie payante/commerciale légitime (ex: Gemini paid,
    ElevenLabs payant) reste ouverte quand elle existe."""
    if not is_commercial():
        return True, ""
    lic = FREE_TIER_LICENSE.get(cap)
    if lic and not lic.get("commercial_ok", False):
        return False, (f"mission COMMERCIALE : '{cap}' est un palier gratuit "
                       f"sous licence non commerciale ({lic['note']}). "
                       "Utiliser une route commercial_ok ou local, ou passer "
                       "le plan payant (décision humaine).")
    return True, ""
# Unités « par jour » (quotas journaliers réels) :
PER_DAY = {"openweathermap", "newsapi"}


class CapacityExhausted(RuntimeError):
    """Budget mensuel (ou journalier) atteint pour cette capacité."""

    def __init__(self, cap: str, spent: float, limit: float, unit: str):
        self.cap, self.spent, self.limit, self.unit = cap, spent, limit, unit
        super().__init__(f"capacité '{cap}': {spent:g}/{limit:g} {unit} consommés — "
                        f"étage saturé, passer à l'étage inférieur")


from contextlib import closing


class _DB:
    """Petite DB dédiée aux compteurs (à côté d'agent.db : les miroirs sont
    séparés pour ne pas corrompre la source de vérité des missions)."""

    def __init__(self, path: str = ""):
        self.path = path or str(Path(__file__).resolve().parent.parent.parent
                                / "gateway" / "capacity.db")

    def conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=10)
        c.execute("CREATE TABLE IF NOT EXISTS capacity_usage("
                  "cap TEXT, period TEXT, unit TEXT, amount REAL, "
                  "PRIMARY KEY(cap, period, unit))")
        c.execute("CREATE TABLE IF NOT EXISTS capacity_events("
                  "ts REAL, cap TEXT, kind TEXT, detail TEXT)")
        return c

    @staticmethod
    def _period(daily: bool) -> str:
        n = datetime.datetime.now()
        return n.strftime("%Y-%m-%d") if daily else n.strftime("%Y-%m")

    def spend(self, cap: str, amount: float, unit: str, daily: bool) -> float:
        p = self._period(daily)
        with closing(self.conn()) as raw, raw:
            cur = raw.execute("UPDATE capacity_usage SET amount=amount+? "
                              "WHERE cap=? AND period=? AND unit=?", (amount, cap, p, unit))
            if cur.rowcount == 0:
                raw.execute("INSERT INTO capacity_usage(cap,period,unit,amount) VALUES(?,?,?,?)",
                          (cap, p, unit, amount))
            raw.execute("INSERT INTO capacity_events(ts, cap, kind, detail) VALUES(?,?,?,?)",
                      (time.time(), cap, "spend", json.dumps({"amount": amount, "unit": unit, "period": p})))
            row = raw.execute("SELECT amount FROM capacity_usage WHERE cap=? AND period=? AND unit=?",
                            (cap, p, unit)).fetchone()
            return float(row[0]) if row else amount

    def spent(self, cap: str, unit: str, daily: bool) -> float:
        p = self._period(daily)
        with closing(self.conn()) as raw:
            row = raw.execute("SELECT amount FROM capacity_usage WHERE cap=? AND period=? AND unit=?",
                            (cap, p, unit)).fetchone()
        return float(row[0]) if row else 0.0

    def recent_events(self, limit: int = 12) -> List[dict]:
        with closing(self.conn()) as raw:
            rows = raw.execute("SELECT ts,cap,kind,detail FROM capacity_events "
                             "ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
        return [{"ts": r[0], "cap": r[1], "kind": r[2], "detail": r[3]} for r in rows]


_DBX = _DB()


def budgets() -> Dict[str, Dict[str, float]]:
    """Budgets : config.yaml section capacity_budgets > DEFAULT_BUDGETS."""
    try:
        import yaml
        cfg_path = Path(__file__).resolve().parent.parent.parent / "config.yaml"
        cfg = yaml.safe_load(open(cfg_path, encoding="utf-8")) or {}
        merged = {k: dict(v) for k, v in DEFAULT_BUDGETS.items()}
        for cap, limits in (cfg.get("capacity_budgets") or {}).items():
            merged.setdefault(cap, {}).update(limits or {})
        return merged
    except Exception:
        return {k: dict(v) for k, v in DEFAULT_BUDGETS.items()}


def charge(cap: str, amount: float = 1.0, unit: Optional[str] = None) -> float:
    """Débit simple (post-succès) pour les capacités sans concurrence de budget.
    Pour le payant, préférer reserve()/settle()/release() — atomiques."""
    b = budgets().get(cap) or {}
    unit = unit or next(iter(b), "calls")
    spent = _DBX.spend(cap, amount, unit, daily=cap in PER_DAY)
    limit = float(b.get(unit, 0) or 0)
    if limit and spent > limit:
        raise CapacityExhausted(cap, spent, limit, unit)
    return spent


# ------------------------------------------------------------ réservation atomique
# P0 concurrence : deux missions qui vérifient le solde en parallèle ne
# peuvent plus toutes deux passer. reserve() fait TEST+DÉBIT dans la MÊME
# transaction IMMEDIATE ; settle() régularise au coût réel ; release() rend.
def reserve(cap: str, amount: float, unit: Optional[str] = None) -> str:
    import uuid as _uuid
    b = budgets().get(cap) or {}
    unit = unit or next(iter(b), "calls")
    limit = float(b.get(unit, 0) or 0)
    res_id = _uuid.uuid4().hex
    daily = cap in PER_DAY
    period = _DB._period(daily)
    conn = _DBX.conn()
    try:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute("SELECT amount FROM capacity_usage WHERE cap=? AND period=? AND unit=?",
                               (cap, period, unit)).fetchone()
            cur_amt = float(row[0]) if row else 0.0
            if limit and cur_amt + float(amount) > limit:
                conn.execute("ROLLBACK")
                raise CapacityExhausted(cap, cur_amt, limit, unit)
            if row:
                conn.execute("UPDATE capacity_usage SET amount=amount+? WHERE cap=? AND period=? AND unit=?",
                             (amount, cap, period, unit))
            else:
                conn.execute("INSERT INTO capacity_usage(cap,period,unit,amount) VALUES(?,?,?,?)",
                             (cap, period, unit, amount))
            conn.execute("CREATE TABLE IF NOT EXISTS capacity_reservations("
                         "id TEXT PRIMARY KEY, cap TEXT, unit TEXT, period TEXT,"
                         " amount REAL, status TEXT, ts REAL)")
            conn.execute("INSERT INTO capacity_reservations VALUES(?,?,?,?,?,'held',?)",
                         (res_id, cap, unit, period, amount, time.time()))
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
    finally:
        conn.close()
    return res_id


def _reservation(res_id: str) -> tuple:
    with closing(_DBX.conn()) as c:
        c.execute("CREATE TABLE IF NOT EXISTS capacity_reservations("
                  "id TEXT PRIMARY KEY, cap TEXT, unit TEXT, period TEXT,"
                  " amount REAL, status TEXT, ts REAL)")
        row = c.execute("SELECT cap,unit,period,amount,status FROM capacity_reservations WHERE id=?",
                        (res_id,)).fetchone()
    return row


def settle(res_id: str, actual: float) -> None:
    """Régularise au coût réel (delta = actual - réservé)."""
    row = _reservation(res_id)
    if not row or row[4] != "held":
        return
    cap, unit, period, held, _ = row
    delta = float(actual) - float(held)
    with closing(_DBX.conn()) as c, c:
        c.execute("UPDATE capacity_usage SET amount=amount+? WHERE cap=? AND period=? AND unit=?",
                  (delta, cap, period, unit))
        c.execute("UPDATE capacity_reservations SET status='settled' WHERE id=?", (res_id,))


def release(res_id: str) -> None:
    """L'appel a échoué : on rend la réservation intégralement."""
    row = _reservation(res_id)
    if not row or row[4] != "held":
        return
    cap, unit, period, held, _ = row
    with closing(_DBX.conn()) as c, c:
        c.execute("UPDATE capacity_usage SET amount=amount-? WHERE cap=? AND period=? AND unit=?",
                  (held, cap, period, unit))
        c.execute("UPDATE capacity_reservations SET status='released' WHERE id=?", (res_id,))


def remaining(cap: str) -> List[str]:
    b = budgets().get(cap) or {}
    out = []
    for unit, limit in b.items():
        spent = _DBX.spent(cap, unit, daily=cap in PER_DAY)
        out.append(f"{cap}: {spent:g}/{limit:g} {unit}"
                   f"{' /jour' if cap in PER_DAY else ' /mois'}")
    return out or [f"{cap}: budget non défini"]


# ---------------------------------------------------------------- escaliers
# Chaque capacité = liste ordonnée (etage, nom-route, fonction-check).
# Les routes LLM/VLM/STT sont déléguées à FreeLLMAPI (elle a déjà ses
# cooldowns) ; ici on arbitre le « quoi », plus le budget global.
LADDERS: Dict[str, List[dict]] = {
    "chat_tools":     [{"tier": 0, "via": "llama-local", "note": "moteur :8900 (FreeLLMAPI prio 1)"},
                       {"tier": 1, "via": "freellm:auto", "note": "cloud gratuit en secours"}],
    "vision":         [{"tier": 1, "via": "z-ai:glm-4v-flash", "note": "gratuit (si Z.ai réactive le modèle)"},
                       {"tier": 2, "via": "moondream3", "budget": "moondream", "unit_per_call": {"usd_cents": 0.15}},
                       {"tier": 1, "via": "google:gemini-3.6-flash"}],
    "stt":            [{"tier": 1, "via": "groq:whisper-large-v3 ×3", "note": "délégué à l'escalier freellmapi"}],
    "tts":            [{"tier": 0, "via": "piper (studio)"},
                       {"tier": 1, "via": "google tts (10 RPD)"},
                       {"tier": 2, "via": "elevenlabs FREE (10k chars/mois, NON commercial)", "budget": "elevenlabs", "unit_per_call": {"chars": "len(texte)"}}],
    "doc_parse":      [{"tier": 0, "via": "pdf_extract + local"},
                       {"tier": 1, "via": "llamaparse-fast", "budget": "llamaparse", "unit_per_call": {"credits": 1},
                        "guard": "mode agentic = 10 crédits/page — refusé si < 500 crédits restants"},
                       {"tier": 1, "via": "llamaparse-agentic", "budget": "llamaparse", "unit_per_call": {"credits": 10}}],
    "web_read":       [{"tier": 0, "via": "pc_app scrape"},
                       {"tier": 1, "via": "jina reader r.jina.ai", "budget": "jina", "unit_per_call": {"calls": 1}}],
    "web_search":     [{"tier": 0, "via": "searxng pc_app"},
                       {"tier": 1, "via": "newsapi (actualité fraîche)"}],
    "stock_image":    [{"tier": 1, "via": "pexels/unsplash/coverr/nasa (gratuit)"},
                       {"tier": 2, "via": "stability/replicate", "budget": "stability"}],
    "weather":        [{"tier": 1, "via": "openweathermap (1000/jour)", "budget": "openweathermap",
                        "unit_per_call": {"calls": 1}}],
    "rerank":         [{"tier": 1, "via": "jina-reranker", "budget": "jina", "unit_per_call": {"calls": 1}}],
    "embeddings":     [{"tier": 0, "via": "FTS5 (déjà 20/20)"},
                       {"tier": 1, "via": "jina-embeddings-v3", "budget": "jina", "unit_per_call": {"calls": 1}}],
    "social_publish": [{"tier": 0, "via": "postiz: DRAFTS uniquement (code force draft=True)"},
                       {"tier": "human", "via": "publication = clic humain dans :8002"}],
}


def plan(capability: str) -> List[dict]:
    """Escalier ordonné d'une capacité, avec état du carburant par étage."""
    steps = []
    for st in LADDERS.get(capability, []):
        s = dict(st)
        if s.get("budget"):
            try:
                s["fuel"] = remaining(s["budget"])
            except Exception as exc:  # noqa: BLE001
                s["fuel"] = [f"compteur indisponible: {exc}"]
        steps.append(s)
    return steps


# ---------------------------------------------------------------- route policy
DB_FREELLM_PATH = Path(os.environ.get(
    "FREEAPI_DB_PATH", str(Path(__file__).resolve().parent.parent.parent
                          / "freellmapi" / "data" / "freeapi.db")))


def apply_multi_account_policy(allow: bool, dry: bool = False) -> List[str]:
    """Réveil/endormissement des comptes secondaires (compte-2+) selon la
    politique ASSUMÉE de config.yaml (allow_multi_account). Les CGU de
    plusieurs providers interdisent les comptes multiples pour contourner
    les limites : par défaut compte-1 seul est actif, les autres restent
    au coffre mais dormants (enabled=0) pour ne pas être tirés au sort.
    Réversible à tout moment."""
    msgs: List[str] = []
    if not DB_FREELLM_PATH.exists():
        return [f"coffre introuvable : {DB_FREELLM_PATH}"]
    db = sqlite3.connect(DB_FREELLM_PATH)
    try:
        rows = db.execute(
            "SELECT id, label, enabled FROM api_keys "
            "WHERE label LIKE '%-compte-%' AND label NOT LIKE '%-compte-1'").fetchall()
        for kid, label, en in rows:
            want = 1 if allow else 0
            if en != want:
                if not dry:
                    db.execute("UPDATE api_keys SET enabled=? WHERE id=?", (want, kid))
                msgs.append(f"{label} -> {'actif' if allow else 'DORMANT (politique ToS)'}")
        if not dry:
            db.commit()
    finally:
        db.close()
    return msgs or ["politique déjà appliquée"]


def ladder_win(task_type: str) -> Optional[str]:
    with closing(_DBX.conn()) as c:
        c.execute("CREATE TABLE IF NOT EXISTS ladder_wins("
                  "task_type TEXT PRIMARY KEY, tier TEXT, wins INTEGER DEFAULT 1)")
        row = c.execute("SELECT tier FROM ladder_wins WHERE task_type=?",
                        (task_type,)).fetchone()
    return row[0] if row else None


def ladder_record(task_type: str, tier: str) -> None:
    with closing(_DBX.conn()) as c, c:
        c.execute("CREATE TABLE IF NOT EXISTS ladder_wins("
                  "task_type TEXT PRIMARY KEY, tier TEXT, wins INTEGER DEFAULT 1)")
        cur = c.execute("UPDATE ladder_wins SET tier=?, wins=wins+1 WHERE task_type=?",
                        (tier, task_type))
        if cur.rowcount == 0:
            c.execute("INSERT INTO ladder_wins(task_type,tier,wins) VALUES(?,?,1)",
                      (task_type, tier))


def all_status() -> str:
    """Rapport complet pour l'agent (outil capacity_status)."""
    lines = ["CARBURANT (période courante) :"]
    seen = set()
    for _, steps in LADDERS.items():
        for st in steps:
            if st.get("budget"):
                seen.add(st["budget"])
    for cap in sorted(seen | set(budgets())):
        for msg in remaining(cap):
            lines.append("  " + msg)
    lines.append("")
    lines.append("ESCALIERS PAR CAPACITÉ :")
    for cap in sorted(LADDERS):
        route = " -> ".join(f"[étape {s['tier']}] {s['via']}" for s in plan(cap))
        lines.append(f"  {cap}: {route}")
    return "\n".join(lines)
