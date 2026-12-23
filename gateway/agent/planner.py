# -*- coding: utf-8 -*-
"""Planificateur unique (directive 7) : comprendre, scorer, composer.

Ce module ne dépend d'aucun mot-clé rigide : il combine
  * normalisation FR / EN / AR (diacritiques, variantes arabes),
  * expansion sémantique (synonymes multilingues),
  * recouvrement pondéré avec l'identifiant, la description, les termes de
    sélection, la catégorie et le groupe de chaque capacité du registre,
  * signaux de contexte : extensions de fichiers, verbes d'action, sortie
    attendue, disponibilité (clé absente / service DOWN), risque, coût ;
  * composition en graphe de tâches avec dépendances, alternatives et
    parallélisme.

Le résultat est un plan exécutable par `workflow.py`, pas une intention
décorative. Toute étape référence un outil réellement présent dans le registre.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from gateway.agent.capabilities import REGISTRY, Capability
from gateway.agent.video_evidence import historical_video, requested_seconds
from gateway.agent.video_cashcow import TRIGGER_RE, detect_structure
from gateway.agent import request_contract

# --------------------------------------------------------------------------
# Normalisation multilingue
# --------------------------------------------------------------------------

_AR_DIACRITICS = re.compile(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed]")
_STOP = {
    "le", "la", "les", "un", "une", "des", "de", "du", "et", "ou", "a", "au",
    "aux", "en", "dans", "sur", "pour", "par", "avec", "sans", "ce", "cette",
    "ces", "mon", "ma", "mes", "ton", "ta", "tes", "son", "sa", "ses", "je",
    "tu", "il", "elle", "nous", "vous", "ils", "elles", "que", "qui", "quoi",
    "dont", "est", "sont", "etre", "avoir", "fait", "faire", "peux", "veux",
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with",
    "this", "that", "these", "those", "my", "your", "his", "her", "is", "are",
    "be", "do", "does", "can", "want", "please", "make", "create", "me",
    "في", "من", "على", "الى", "إلى", "عن", "مع", "هذا", "هذه", "ذلك", "التي",
    "الذي", "و", "او", "أو", "ثم", "ان", "أن", "كان", "يكون", "لي", "لك",
}

_SYNONYMS: Dict[str, Tuple[str, ...]] = {
    "video": ("video", "vidéo", "film", "clip", "reel", "tiktok", "mp4",
              "montage", "remotion", "documentaire", "mini doc", "فيديو", "مقطع", "فيلم"),
    "audio": ("audio", "voix", "vocal", "tts", "transcription", "transcrire",
              "sous-titre", "subtitle", "narration", "صوت", "تعليق", "نسخ"),
    "pdf": ("pdf", "document", "rapport", "facture", "brochure", "livret", "مستند", "ملف", "تقرير"),
    "recherche": ("recherche", "rechercher", "cherche", "trouve", "web", "internet",
                  "actualite", "actualité", "news", "source", "enquete", "enquête",
                  "search", "research", "osint", "بحث", "ابحث", "أخبار", "مصدر"),
    "code": ("code", "coder", "python", "script", "programme", "bug", "fonction",
             "function", "test", "refactor", "debug", "api", "كود", "برمجة", "دالة"),
    "image": ("image", "photo", "vision", "ocr", "capture", "illustration",
              "stock", "صورة", "تصوير"),
    "social": ("publie", "publication", "post", "reseau", "réseau", "linkedin",
               "twitter", "instagram", "facebook", "social", "نشر", "تواصل"),
    "automatisation": ("planifie", "planifier", "tache", "tâche", "workflow", "lot",
                       "batch", "mission", "recurrent", "récurrent", "مهمة", "جدولة"),
    # Concepts d'OPÉRATION : ils distinguent « supprimer » de « remplacer » ou
    # « tourner », au lieu de fondre tous les verbes d'édition en un seul sac.
    "rotation": ("tourne", "tourner", "pivote", "pivoter", "rotation", "rotate"),
    "suppression": ("supprime", "supprimer", "efface", "effacer", "delete", "remove",
                    "حذف"),
    "extraction": ("decoupe", "découpe", "decouper", "découper", "extrait", "extraire",
                   "extraction", "split", "extract"),
    "optimisation": ("optimise", "optimiser", "compresse", "compresser", "reduis",
                     "réduis", "reduire", "réduire", "optimize", "compress"),
    "reprogrammation": ("replanifie", "replanifier", "reprogramme", "reprogrammer",
                        "reschedule", "reporte", "reporter"),
    "publication_immediate": ("publie", "publier", "publication", "publish"),
}

_ACTION_SETS = {
    # Les actions destructives / d'exploitation passent AVANT « edit » : sans
    # cela « supprime la conversation » était classé comme édition de document.
    "delete": ("supprime", "supprimer", "efface", "effacer", "delete", "remove", "حذف"),
    "stop": ("arrete", "arrête", "arreter", "arrêter", "stop", "stoppe", "coupe"),
    "start": ("demarre", "démarre", "demarrer", "démarrer", "lance", "lancer", "start"),
    "publish": ("publie", "publier", "publication", "publish", "نشر"),
    "edit": ("modifie", "modifier", "change", "changer", "remplace", "remplacer",
             "edite", "éditer", "annote", "supprime", "fusionne", "decoupe",
             "découpe", "tourne", "corrige", "corriger", "refactorise", "ameliore",
             "amliore", "optimise", "perfectionne", "repare", "improve", "optimize", "fix", "عدل", "حذف"),
    "create": ("cree", "crée", "creer", "créer", "genere", "génère", "fais",
               "fabrique", "ecris", "écris", "produis", "monte", "exporte",
               "render", "generate", "انشئ", "اكتب"),
    "analyze": ("cherche", "recherche", "trouve", "analyse", "resume", "résume",
                "explique", "compare", "verifie", "vérifie", "lis", "decris",
                "décris", "search", "research", "summarize", "explain", "ابحث", "لخص"),
    "transcribe": ("transcris", "transcrire", "transcription", "sous-titre", "نسخ"),
}

_AR_MAP = {"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"}


def normalize(text: str) -> str:
    text = str(text or "")
    text = _AR_DIACRITICS.sub("", text)
    text = "".join(_AR_MAP.get(ch, ch) for ch in text)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    text = re.sub(r"[^a-z0-9\u0600-\u06ff]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def tokens(text: str) -> List[str]:
    out: List[str] = []
    for tok in normalize(text).split():
        if len(tok) >= 2 and tok not in _STOP:
            out.append(tok)
    return out


def _same_form(a: str, b: str) -> bool:
    """Deux formes du même mot, sans confondre « photo » et « photosynthese ».

    L'ancien test `tok in f or f in tok` gonflait « capitale » en « api » et
    « mer » en « reprogrammer » : le planificateur choisissait alors un outil
    absurde. Ici : égalité, pluriel simple, ou racine commune de 6 lettres.
    """
    if a == b:
        return True
    if min(len(a), len(b)) >= 3 and a.rstrip("s") == b.rstrip("s"):
        return True
    return len(a) >= 6 and len(b) >= 6 and a[:6] == b[:6]


_NORMALIZED_SYNONYMS = tuple(
    frozenset(filter(None, map(normalize, forms))) for forms in _SYNONYMS.values()
)


@lru_cache(maxsize=1024)
def _expanded_token(tok: str) -> frozenset[str]:
    """Synonymes multilingues d'un token (FR/EN/AR), sans dépendre d'un mot exact."""
    found = {tok}
    for forms in _NORMALIZED_SYNONYMS:
        if any(_same_form(tok, form) for form in forms):
            found.update(forms)
    found.discard("")
    return frozenset(found)


def expand_token(tok: str) -> set[str]:
    return set(_expanded_token(tok))


@lru_cache(maxsize=2048)
def _capability_tokens(text: str) -> frozenset[str]:
    return frozenset(tokens(text))


def has_term(text: str, terms: Iterable[str]) -> bool:
    """Présence d'un terme en mot/phrase entière (pas au milieu d'un autre mot)."""
    norm = normalize(text)
    for term in terms:
        needle = normalize(term)
        if not needle:
            continue
        if re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", norm):
            return True
    return False


def is_ai_tools_niche(text: str) -> bool:
    """Recognise the AI-tools/software/automation editorial vertical.

    This is deliberately a two-axis check: an isolated word such as ``AI`` or
    ``tool`` is not enough to change a user's video recipe, but a product,
    software or automation subject should use the evidence-led tech treatment.
    """
    norm = normalize(text)
    ai_axis = re.search(
        r"\b(?:ai|artificial intelligence|machine learning|llm|chatgpt|openai|claude|gemini|copilot|perplexity|generative ai)\b",
        norm,
    )
    product_axis = re.search(
        r"\b(?:tool|tools|software|app|apps|saas|automation|automate|workflow|api|agent|platform|product hunt|github|zapier|make|n8n|notion|cursor|tutorial|comparison|compare|review)\b",
        norm,
    )
    return bool(ai_axis and product_axis)


def detect_language(text: str) -> str:
    raw = str(text or "")
    if re.search(r"[\u0600-\u06ff]", raw):
        return "ar"
    fr = {"le", "la", "les", "des", "une", "avec", "pour", "dans", "sur", "est",
          "je", "veux", "fais", "cree", "crée", "recherche", "fichier",
          "bonjour", "salut", "bonsoir", "merci", "coucou", "svp", "stp"}
    en = {"the", "and", "with", "for", "make", "create", "search", "file", "please",
          "hello", "hi", "hey", "thanks", "want", "need"}
    words = set(normalize(raw).split())
    if words & {normalize(w) for w in en} and not words & {normalize(w) for w in fr}:
        return "en"
    return "fr"


def detect_action(text: str) -> str:
    norm = request_contract._norm(request_contract.instruction_text(text))
    matches = []
    for action, forms in _ACTION_SETS.items():
        for form in forms:
            f = normalize(form)
            if not f:
                continue
            # Mot entier (ou flexion courte), jamais « coupe » dans « decoupe ».
            for match in re.finditer(rf"(?<!\w){re.escape(f)}\w{{0,3}}(?!\w)", norm):
                if not request_contract.negated_at(norm, match.start(), match.end()):
                    matches.append((match.start(), action))
    if matches:
        return min(matches, key=lambda item: item[0])[1]
    return "analyze"


def _file_kinds(files: Sequence[str]) -> Dict[str, int]:
    kinds: Dict[str, int] = {}
    for f in files or []:
        ext = Path(str(f)).suffix.lower().lstrip(".")
        kinds[ext] = kinds.get(ext, 0) + 1
    return kinds


def _cap_text(cap: Capability) -> str:
    return normalize(" ".join([cap.id.replace("_", " "), cap.description,
                               cap.terms, cap.category, cap.group]))


# --------------------------------------------------------------------------
# Scoring d'une capacité
# --------------------------------------------------------------------------

# --- Garde-fous de sélection (en CODE, pas en prompt) ----------------------
# Regle du projet : une decision de securite ne se demande pas au modele.
# Mesures 2026-11-28 (`POST /chef/plan`) :
#   « redige un poeme sur la mer      » -> file_delete en tete (8.4) puis pdf_extract_text
#   « ecris une phrase sur la pluie   » -> categorie developpement -> code_agent (delai 600 s)
#   « combien de fichiers dans shared/ » -> pdf_extract_text avec file:"" (needs_input)
DESTRUCTIF_TERMS = ("supprim", "effac", "delete", "destruct", "purge", "vider",
                    "annule et suppr", "unlink", "remplace le fichier")
DESTRUCTIF_AR = ("حذف", "مسح", "تفريغ")
FILE_ARG_NAMES = ("file", "pdf", "path", "filename", "input", "doc", "document",
                  "project", "video", "audio", "image", "url", "image_path",
                  "folder", "directory")
TEXT_ASK_TERMS = ("phrase", "poeme", "haiku", "titre", "slogan", "idee", "blague",
                  "recette", "histoire", "conseil", "resume", "synthese",
                  "explication", "definition", "c est quoi", "qu est ce que",
                  "a quoi sert", "signifie", "traduis", "traduction", "mail",
                  "message", "texte", "paragraphe", "reponds", "question",
                  "decris", "explique", "pense", "presenter", "ecri",
                  "redige", "formule", "invent", "prose", "parler de")
ARTIFACT_TERMS = ("pdf", "video", "audio", "musique", "image", "photo", "fichier",
                  "dossier", "repertoire", "projet", "code", "script", "fonction",
                  "programme", "api", "csv", "xlsx", "docx", "pptx", "sous-titre",
                  "sous titres", "chaine", "shared/", "racine", "depot", "document",
                  "page", "url", "http", "proposition de stage", "contrat",
                  "facture", "rapport", "presentation")


def _wants_destruction(text: str) -> bool:
    norm = normalize(text)
    return any(t in norm for t in DESTRUCTIF_TERMS) or any(t in str(text) for t in DESTRUCTIF_AR)


def _required_args_missing(cap: Capability, files: Optional[Sequence[str]],
                           text: str) -> List[str]:
    """Arguments requis que la demande ne permet pas de remplir maintenant."""
    schema = cap.schema or {}
    required = [str(k) for k in (schema.get("required") or [])]
    if not required:
        return []
    candidats = [str(f) for f in (files or []) if str(f).strip()] + [_message_file(text)]
    a_un_chemin = any(candidats)
    manquants: List[str] = []
    for nom in required:
        cle = nom.lower()
        if cle in FILE_ARG_NAMES:
            if not a_un_chemin:
                manquants.append(nom)
        elif cle in ("topic", "query", "request", "objective", "prompt", "texte", "text"):
            if len([w for w in normalize(text).split() if w]) < 2:
                manquants.append(nom)
    return manquants


_QUESTION_RE = re.compile(
    r"^(?:quel(?:le|les|s)?|qui|combien|pourquoi|comment|quand|ou|"
    r"est ce que|what|who|why|how|when|where|which)\b")
_FILE_REF_RE = re.compile(
    r"(?<!\w)[\w/\\-]+\.(?:pdf|docx?|xlsx?|pptx?|csv|txt|md|json|html?|"
    r"py|js|ts|png|jpe?g|webp|mp[34]|wav|m4a)(?!\w)", re.IGNORECASE)


def _is_ideation(norm: str) -> bool:
    """« 3 idées de vidéo » est une demande de conseil, pas un rendu vidéo."""
    return bool(re.search(r"\b(?:idees?|sujets?|conseils?|exemples?|inspirations?)\b", norm)) \
        and not re.search(r"\b(?:fichier|pdf|dossier|shared/)\b", norm)


def _has_code_task(norm: str) -> bool:
    code_terms = ("code", "python", "script", "fonction", "function", "programme",
                  "bug", "debug", "refactor", "test", "api")
    verbs = ("cree", "creer", "ecris", "ecrire", "genere", "generer", "corrige",
             "corriger", "debug", "execute", "executer", "lance", "lancer", "teste",
             "tester", "refactorise", "refactoriser", "modifie", "modifier", "ajoute")
    return has_term(norm, code_terms) and has_term(norm, verbs)


def _has_news_task(norm: str) -> bool:
    """Actualité fraîche : exige le web même sans verbe « cherche »."""
    return bool(re.search(r"\b(?:actualites?|news)\b", norm)
                or re.search(r"\b(?:derniere|dernieres|recentes?|aujourd hui|"
                             r"cette semaine|ce mois)\b.{0,30}\b"
                             r"(?:nouvelles?|infos?|actualites?|news)\b", norm)
                or re.search(r"\b(?:nouvelles?|infos?)\b.{0,30}\b"
                             r"(?:derniere|dernieres|recentes?|aujourd hui)\b", norm))


def _has_web_task(norm: str) -> bool:
    # Une demande d'actualité fraîche ne doit jamais être répondue de mémoire.
    if _has_news_task(norm):
        return True
    if not re.search(r"\b(?:cherche|chercher|recherche|rechercher|trouve|trouver)\b", norm):
        return False
    return has_term(norm, ("actualite", "actualites", "news", "source", "sources", "web",
                           "internet", "derniere", "dernieres", "nouvelle", "nouvelles",
                           "presse", "marche", "prix", "meteo"))


def _is_self_model_question(norm: str) -> bool:
    """Question sur l'etat/les capacites reelles du systeme, pas une tache."""
    return has_term(norm, ("que peux tu", "qu est ce que tu peux", "tes capacites",
                           "tes fonctions", "what can you do", "self model", "self-model",
                           "etat du systeme", "sante du systeme", "combien de capacites",
                           "quelles capacites", "capacites disponibles", "ce que tu sais faire"))


def _is_setup_question(norm: str) -> bool:
    """Diagnostic de configuration : Postiz/Freellmapi/email, jamais une définition."""
    if not has_term(norm, ("freellmapi", "postiz", "email", "mail", "smtp", "imap")):
        return False
    return has_term(norm, ("configur", "configuration", "configure", "connect", "connecte",
                           "identifiant", "marche pas", "fonctionne pas", "erreur", "panne",
                           "pourquoi", "aide", "install"))


def _has_task_signal(norm: str) -> bool:
    """Signaux qui interdisent une réponse directe : un vrai outil est requis."""
    if _FILE_REF_RE.search(norm):
        return True
    if has_term(norm, ("fichier", "fichiers", "dossier", "repertoire", "docx", "xlsx",
                       "pptx", "csv")):
        return True
    if has_term(norm, ("meteo", "weather", "temperature", "previsions", "forecast",
                       "quel temps", "temps fait")):
        return True
    if has_term(norm, ("geocode", "itineraire", "trajet", "distance", "directions",
                       "coordonnees", "ou se trouve", "adresse")):
        return True
    if re.search(r"\b(?:genere|generer|cree|creer|fais|faire|produis|produire|monte|"
                 r"monter|render)\b.{0,50}\b(?:video|film|clip|reel|audio|musique|"
                 r"image|photo|illustration)\b", norm):
        return True
    if re.search(r"\b(?:video|film|clip|reel)\b.{0,50}\b(?:genere|generer|cree|"
                 r"creer|fais|faire|produis|produire|monte|monter|render)\b", norm):
        return True
    if _has_code_task(norm):
        return True
    if _has_web_task(norm):
        return True
    if _is_setup_question(norm):
        return True
    if _is_self_model_question(norm):
        return True
    if has_term(norm, ("demarre", "demarrer", "arrete", "arreter", "stoppe", "service",
                       "application", "app", "logs", "journal", "quota", "modele",
                       "modeles", "cle", "cles", "api key")):
        return True
    if has_term(norm, ("publie", "publier", "publication", "post", "linkedin", "twitter",
                       "instagram", "facebook", "planifie", "planifier", "workflow",
                       "mission", "souviens", "retiens", "memorise")):
        return True
    if has_term(norm, ("ce pdf", "ce document", "ce fichier", "cette image", "ci-joint")):
        return True
    # PDF : seulement quand une opération est demandée (pas « c'est quoi un PDF ? »).
    if has_term(norm, ("pdf",)) and has_term(norm, (
            "cree", "creer", "fais", "faire", "genere", "generer", "analyse", "analyser",
            "lis", "lire", "extrait", "extraire", "modifie", "modifier", "fusionne",
            "decoupe", "decouper", "exporte", "exporter", "resume", "resumer")):
        return True
    return False


def _demande_texte_nue(message: str, files: Optional[Sequence[str]],
                       intent: Dict[str, Any]) -> bool:
    """Vrai quand la demande est du texte pur : ni fichier, ni artefact, ni capacité citée.

    Corrigé le 2026-11-29 : l'ancien test par sous-chaîne lisait « photo » dans
    « photosynthèse » et « api » dans « capitale », d'où des routages absurdes
    (vision_analyze, code_agent, app_status). Les termes sont maintenant
    comparés en mots entiers et les vrais tâches (web, PDF, code, météo) ont
    priorité.
    """
    if files:
        return False
    norm = normalize(message)
    if _cited_capability(message) is not None:
        return False
    if len(norm.split()) < 2:
        return False
    if _is_ideation(norm):
        return True
    if _has_task_signal(norm):
        return False
    if has_term(norm, TEXT_ASK_TERMS):
        return True
    if _QUESTION_RE.search(norm):
        return True
    if re.search(r"\b(?:traduis|traduire|traduction|translate)\b", norm):
        return True
    if re.search(r"\b(?:ecris|ecrire|redige|rediger|compose|composer|invente|inventer|"
                 r"raconte|raconter)\b", norm):
        return True
    if re.search(r"\d", norm) and re.search(
            r"\b(?:combien|calcule|calculer|fois|plus|moins|divise|diviser|multiplie|"
            r"multiplier|pourcentage|racine|somme|moyenne)\b", norm):
        return True
    return False


def _is_definition_question(norm: str) -> bool:
    """« C'est quoi un PDF ? » demande une explication, pas une opération."""
    return has_term(norm, ("c est quoi", "qu est ce que", "qu est-ce que", "definition",
                           "definis", "a quoi sert", "que signifie", "what is",
                           "explique", "expliquer", "شرح", "ما هو", "ما معنى"))


def _preselect_action(message: str, min_score: float = 0.5) -> Optional[Dict[str, Any]]:
    """Meilleur outil opérationnel pour une demande, via l'index FTS5+embeddings."""
    return _preselect_action_detail(message, min_score)[0]


def _preselect_action_detail(message: str,
                             min_score: float = 0.5) -> tuple:
    """Comme :func:`_preselect_action`, mais dit pourquoi rien n'a été retenu.

    Le détail est exposé dans le plan (``preselection``) : un refus muet est
    indébogable, et « aucun outil » doit pouvoir être expliqué en une ligne.
    """
    try:
        from gateway.agent import tool_index
        found = tool_index.search(message, limit=8)
    except Exception as exc:  # noqa: BLE001 - index absent : comportement d'avant
        return None, {"ok": False, "error": type(exc).__name__ + ": " + str(exc)[:160]}
    if not found.get("ok"):
        return None, {"ok": False, "error": str(found.get("error") or "index indisponible")}
    skipped: List[str] = []
    for item in found.get("results") or []:
        name = str(item.get("name") or "")
        cap = REGISTRY.get(name)
        score = float(item.get("score") or 0.0)
        if cap is None:
            skipped.append(f"{name}: absent du registre")
            continue
        if cap.kind not in ("tool", "http") or not cap.configured:
            skipped.append(f"{name}: non exécutable ou configuration absente")
            continue
        health = str(REGISTRY.health(cap.provider)) if cap.provider else ""
        if health.startswith(("down", "http ")) or health == "morte":
            skipped.append(f"{name}: service indisponible")
            continue
        if request_contract.policy_violation(name, {}, request_contract.request_policy(message), cap.risk):
            skipped.append(f"{name}: exclu par les contraintes utilisateur")
            continue
        if _required_args_missing(cap, [], message):
            skipped.append(f"{name}: entrée obligatoire absente")
            continue
        if score < min_score:
            skipped.append(f"{name}: score {score:.2f} < {min_score}")
            continue
        if str(getattr(cap, "category", "")) in ("memoire",):
            skipped.append(f"{name}: catégorie mémoire")
            continue
        if re.match(r"^(?:approval|playbook|experiment|need|metric|audit|proof|module)_",
                    name):
            skipped.append(f"{name}: outil de gouvernance")
            continue
        if str(getattr(cap, "risk", "read")) == "irreversible":
            skipped.append(f"{name}: action irréversible")
            continue
        args: Dict[str, Any] = {}
        props = (cap.schema or {}).get("properties") or {}
        for key in props:
            low = str(key).lower()
            if low in ("topic", "query", "request", "objective", "prompt", "text", "texte",
                       "content", "instruction", "title"):
                args[key] = _topic(message)
            elif low in ("language", "lang"):
                args[key] = detect_language(message)
        return ({"tool": cap.id, "score": score, "args": args,
                 "category": getattr(cap, "category", "")},
                {"ok": True, "skipped": skipped, "top": found.get("results") or []})
    return None, {"ok": False, "skipped": skipped, "error": "aucun candidat au-dessus du seuil",
                  "top": found.get("results") or []}


@lru_cache(maxsize=128)
def _query_features(text: str) -> tuple:
    routing_text = request_contract.instruction_text(text)
    expanded = frozenset(form for token in tokens(routing_text) for form in _expanded_token(token))
    return (expanded, frozenset(token[:5] for token in expanded if len(token) >= 4),
            normalize(routing_text), request_contract.request_policy(text))


def score_capability(text: str, cap: Capability,
                     files: Optional[Sequence[str]] = None,
                     action: str = "") -> Dict[str, Any]:
    expanded, prefixes, norm, policy = _query_features(text)
    name_tokens = _capability_tokens(cap.id.replace("_", " "))
    terms_tokens = _capability_tokens(cap.terms)
    desc_tokens = _capability_tokens(cap.description)
    cat_tokens = _capability_tokens(cap.category + " " + cap.group)

    def _hits(targets: frozenset[str]) -> set[str]:
        # Racine courte (5 lettres) : « tourne »/« tourner », « modeles »/« modèle ».
        return {token for token in targets
                if token in expanded or (len(token) >= 4 and token[:5] in prefixes)}

    score = 0.0
    reasons: List[str] = []
    name_hits = _hits(name_tokens)
    if name_hits:
        score += 3.0 * len(name_hits)
        reasons.append("nom: " + ", ".join(sorted(name_hits)[:4]))
    if normalize(cap.id) and re.search(rf"(?<!\w){re.escape(normalize(cap.id))}(?!\w)", norm):
        score += 5.0
        reasons.append("identifiant cité")
    term_hits = _hits(terms_tokens)
    if term_hits:
        score += 2.2 * min(4, len(term_hits))
        reasons.append("termes: " + ", ".join(sorted(term_hits)[:4]))
    desc_hits = expanded & desc_tokens
    if desc_hits:
        score += 1.0 * min(5, len(desc_hits))
        reasons.append("description: " + ", ".join(sorted(desc_hits)[:4]))
    cat_hits = expanded & cat_tokens
    if cat_hits:
        score += 1.5
        reasons.append("catégorie: " + ", ".join(sorted(cat_hits)[:3]))

    kinds = _file_kinds(files or [])
    ext_map = {
        "pdf": {"pdf_extract_text", "pdf_ocr", "pdf_merge", "pdf_replace_text",
                "pdf_export", "pdf_info", "pdf_split_pages", "pdf_page_rotate",
                "pdf_annotate_page", "pdf_protect", "pdf_optimize_file"},
        "docx": {"doc_parse"}, "doc": {"doc_parse"}, "xlsx": {"doc_parse"},
        "xls": {"doc_parse"}, "pptx": {"doc_parse"}, "ppt": {"doc_parse"},
        "png": {"vision_analyze", "pdf_ocr"}, "jpg": {"vision_analyze", "pdf_ocr"},
        "jpeg": {"vision_analyze", "pdf_ocr"}, "webp": {"vision_analyze"},
        "mp3": {"transcribe"}, "wav": {"transcribe"}, "m4a": {"transcribe"},
        "mp4": {"transcribe", "video_media"}, "mov": {"transcribe", "video_media"},
        "py": {"code_agent", "aider_edit"}, "js": {"code_agent", "aider_edit"},
        "html": {"code_agent", "code_write_file"}, "md": {"pdf_export"},
    }
    for ext, names in ext_map.items():
        if kinds.get(ext) and cap.id in names:
            score += 2.5
            reasons.append(f"fichier .{ext}")
            break

    if action == "create" and cap.risk != "read":
        score += 0.8
    elif action == "edit" and cap.risk != "read":
        score += 1.2
    elif action in ("analyze", "read") and cap.risk == "read":
        score += 0.6
    elif action == "transcribe" and cap.id == "transcribe":
        score += 3.0
    elif action in ("delete", "stop", "publish") and cap.risk != "read":
        score += 1.5

    if cap.risk == "irreversible" and not _wants_destruction(text):
        # Jamais une capacite irreversible sur une demande qui ne detruit rien.
        score -= 60.0
        reasons.append("irreversible sans demande explicite")

    manquants = _required_args_missing(cap, files, text)
    if manquants:
        # Une capacite bloquee sur un argument absent passe apres celle
        # qui fonctionne sans argument (file_list avant pdf_extract_text).
        score -= 4.0 * len(manquants)
        reasons.append("argument requis indisponible: " + ",".join(manquants[:3]))

    if cap.requires_env and not cap.configured:
        score -= 2.5
        reasons.append("clé absente: " + ",".join(cap.requires_env))
    if cap.provider and str(REGISTRY.health(cap.provider)).startswith(("down", "http ")):
        score -= 3.0
        reasons.append("service DOWN")

    violation = request_contract.policy_violation(cap.id, {}, policy, cap.risk)
    if violation:
        score -= 100.0
        reasons.append(violation)
    return {"capability": cap.id, "score": round(score, 3),
            "category": cap.category, "risk": cap.risk,
            "reasons": reasons, "configured": cap.configured}


def rank(text: str, files: Optional[Sequence[str]] = None,
         action: str = "", limit: int = 10) -> List[Dict[str, Any]]:
    scored = [score_capability(text, cap, files, action) for cap in REGISTRY.all()]
    scored.sort(key=lambda s: (-s["score"], s["capability"]))
    return [s for s in scored if s["score"] > 0][:max(1, limit)]


# --------------------------------------------------------------------------
# Détection d'intention
# --------------------------------------------------------------------------

_EXT_HINT = {
    "pdf": "documents", "docx": "documents", "xlsx": "documents", "pptx": "documents",
    "png": "images", "jpg": "images", "jpeg": "images", "webp": "images",
    "mp3": "audio", "wav": "audio", "m4a": "audio", "mp4": "video",
    "py": "developpement", "js": "developpement",
}


def _video_creation(text: str) -> bool:
    """Demande de PRODUCTION vidéo (pas de lecture d'une vidéo).

    « documentaire » et « mini-doc » comptent : le format cashcow
    « documentaire » est un film ; sans ce mot, « fais un mini documentaire »
    partait en production de PDF (le score des outils documents l'emportait).
    """
    return bool(re.search(
        r"\b(fais|faire|cree|creer|genere|generer|produis|produire|realise|realiser|make|create)\b"
        r".{0,45}\b(video|clip|reel|shorts?|court metrage|documentaire|mini doc)\b",
        normalize(text),
    ))


def _video_revision_project(message: str) -> str:
    norm = normalize(message)
    if not re.search(r"\b(transitions?|animations?|titres?|retouch\w*)\b", norm):
        return ""
    if not re.search(r"\b(change\w*|modifi\w*|adouci\w*|ajust\w*|retouch\w*|rends?|remplac\w*|accelere\w*|ralenti\w*)\b", norm):
        return ""
    match = re.search(
        r"\bprojet(?:\s+vid[eé]o)?\s+[\x22\x27«\x60]?([A-Za-z0-9][\w-]{0,79})(?:\.json)?",
        message, re.IGNORECASE | re.ASCII,
    )
    return match.group(1) if match else ""


def detect_intent(message: str, files: Optional[Sequence[str]] = None,
                  options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    text = str(message or "")
    files = list(files or [])
    action = detect_action(text)
    ranked = rank(text, files, action, limit=18)
    brief = (options or {}).get("brain_brief") or {}
    # Use the already-produced semantic brief as supporting evidence. It may
    # reorder relevant candidates but cannot supply new user instructions.
    if (isinstance(brief, dict) and not brief.get("fallback")
            and normalize(str(brief.get("demande") or "")) == normalize(text)):
        try:
            reliable = float(brief.get("confiance") or 0) >= 0.55
        except (TypeError, ValueError):
            reliable = False
        objective = str(brief.get("objectif") or "")[:600]
        if reliable and len(set(tokens(objective)) & set(tokens(text))) >= 2:
            for item in ranked:
                cap = REGISTRY.get(item["capability"])
                if cap is not None:
                    support = score_capability(objective, cap, files, action)["score"]
                    bonus = min(3.0, max(0.0, support) * 0.15)
                    item["score"] = round(item["score"] + bonus, 3)
                    if bonus:
                        item["reasons"].append("objectif du brief concordant")
            ranked.sort(key=lambda item: (-item["score"], item["capability"]))
    by_cat: Dict[str, float] = {}
    for item in ranked:
        by_cat[item["category"]] = by_cat.get(item["category"], 0.0) + item["score"]
    for ext, cat in _EXT_HINT.items():
        if any(Path(f).suffix.lower().lstrip(".") == ext for f in files):
            by_cat[cat] = by_cat.get(cat, 0.0) + 3.0
    # Indices explicites de modalité : ils priment sur le score agrégé (les
    # synonymes « image » de l'OCR ne doivent pas transformer « génère une
    # image » en tâche PDF).
    _norm_msg = normalize(text)
    if any(w in _norm_msg for w in ("image", "photo", "dessin", "illustration")):
        if any(w in _norm_msg for w in ("genere", "génère", "cree", "crée", "dessine",
                                        "fais", "fabrique")) and not files:
            by_cat["images"] = max(by_cat.get("images", 0.0), 6.0)
    if any(w in _norm_msg for w in ("video", "vidéo", "clip", "reel", "short",
                                    "documentaire", "mini doc")):
        if any(w in _norm_msg for w in ("fais", "cree", "crée", "genere", "génère", "produis")):
            by_cat["video"] = max(by_cat.get("video", 0.0), 6.0)
    order = sorted(by_cat.items(), key=lambda kv: -kv[1])
    category = order[0][0] if order and order[0][1] > 0 else "autre"
    if any(w in _norm_msg for w in ("image", "photo", "dessin", "illustration")):
        if any(w in _norm_msg for w in ("genere", "génère", "cree", "crée", "dessine",
                                        "fais", "fabrique")) and not files:
            category = "images"
    if any(w in _norm_msg for w in ("video", "vidéo", "clip", "reel", "short",
                                    "documentaire", "mini doc")):
        if any(w in _norm_msg for w in ("fais", "cree", "crée", "genere", "génère", "produis")):
            category = "video"
    # « trouve trois sources », « recherche des sources » : le mot « modele »
    # ne doit pas détourner la demande vers la liste des modèles locaux.
    if any(w in _norm_msg for w in ("source", "sources")) and any(
            w in _norm_msg for w in ("trouve", "recherche", "cherche", "actualite",
                                     "resume", "verifie", "compare")):
        category = "recherche"
    # Activité économique (mandat, missions, propositions, encaissements, blog) :
    # sans cet indice, « trouve des missions freelance » partait en web_search et
    # « publie un article » en social_publish_now, deux outils qui ne font pas le
    # travail demandé.
    _business_words = ("freelance", "mission", "missions", "proposition", "client",
                       "clients", "revenu", "revenus", "argent", "facture", "devis",
                       "encaissement", "encaisser", "monetise", "blog", "wordpress",
                       "ghost", "article de blog")
    _business_verbs = ("trouve", "cherche", "recherche", "prepare", "redige", "ecris",
                       "publie", "publier", "gagne", "vends", "vendre", "prospecte",
                       "scan", "veille", "liste", "gere", "suis", "facture", "encaisse")
    if any(w in _norm_msg for w in _business_words) and any(
            w in _norm_msg for w in _business_verbs):
        category = "business"
    if _video_creation(text) or _video_revision_project(text):
        category = "video"
    contract = (options or {}).get("_request_contract") or {}
    if contract.get("deliverable"):
        category = {"video": "video", "pdf": "documents", "image": "images", "analysis": "documents",
                    "book": "documents"}[contract["deliverable"]]
        action = "analyze" if contract["deliverable"] == "analysis" else "create"
    top_score = by_cat.get(category, 0.0)
    total = sum(v for _, v in order[:3]) or 1.0
    confidence = round(min(0.97, max(0.15, top_score / total)), 2) if top_score else 0.15
    if contract.get("deliverable"):
        confidence = max(confidence, 0.9)
    requested = str((options or {}).get("output") or "")
    output_kind = requested or {
        "documents": "fichier", "recherche": "réponse sourcée", "video": "vidéo",
        "audio": "audio", "images": "analyse", "developpement": "code",
        "social": "brouillon", "memoire": "mémoire", "systeme": "état",
        "automatisation": "workflow", "connecteurs": "action", "gouvernance": "décision",
        "business": "action",
    }.get(category, "texte")
    if re.search(r"\bpdf\b", normalize(text)) and category in ("documents", "recherche", "autre"):
        output_kind = "fichier"
    return {"category": category, "output_kind": output_kind, "action": action,
            "language": contract.get("language") or detect_language(text), "confidence": confidence,
            "categories": [{"category": c, "score": round(s, 2)} for c, s in order[:4]],
            "ranked": ranked, "files": files, "contract": contract}


# --------------------------------------------------------------------------
# Composition du workflow
# --------------------------------------------------------------------------

def _has(registry: CapabilityRegistry, name: str) -> bool:
    cap = registry.get(name)
    return cap is not None and cap.kind in ("tool", "http")


def _step(tool: str, args: Dict[str, Any], *, sid: str = "",
          depends_on: Optional[List[str]] = None, fallback: Optional[List[Dict]] = None,
          condition: Optional[str] = None, parallel: int = 0,
          retries: int = 1, timeout: float = 0.0,
          needs_input: bool = False, question: str = "") -> Dict[str, Any]:
    return {"id": sid, "tool": tool, "args": args,
            "depends_on": list(depends_on or []), "fallback": list(fallback or []),
            "condition": condition, "parallel_group": parallel,
            "retries": retries, "timeout": timeout, "needs_input": needs_input,
            "question": question}


def _first_file(files: Sequence[str]) -> str:
    return str(files[0]) if files else ""


def _topic(message: str) -> str:
    text = re.sub(r"\s+", " ", str(message or "")).strip()
    return text


def _query(text: str) -> str:
    """Retire l'emballage de la demande pour interroger une vraie API."""
    s = " ".join(str(text or "").split())
    patterns = [
        r"^(?:trouve|cherche|recherche)\s+(?:moi\s+)?(?:\d+|deux|trois|quatre|cinq|"
        r"plusieurs|quelques)\s+(?:sources?|articles?|references?|références?)\s*"
        r"(?:recentes?|récentes?|fiables?)?\s*(?:sur|de|a propos de|à propos de)\s+",
        r"^(?:des\s+|les\s+|la\s+|le\s+)?(?:sources?|articles?|references?|références?)"
        r"\s+(?:recentes?\s+|récentes?\s+|fiables?\s+)?(?:sur|de|a propos de|à propos de)\s+",
        r"^(?:cherche|recherche|trouve|donne(?:-| )moi|montre(?:-| )moi)\s+",
        r"^(?:lance|fais|effectue)\s+(?:une\s+)?(?:recherche|enquete|enquête)\s+"
        r"(?:approfondie\s+)?(?:sur|de|pour)?\s*",
        r"^(?:les\s+|des\s+|la\s+|le\s+)?(?:actualites?|actualités?|news)\s+"
        r"(?:sur|de|about|on)\s+",
        r"^(?:parle(?:-| )moi\s+de|a propos de|à propos de)\s+",
        r"^(?:extrais|extraire|lis|lire)\s+(?:le\s+|la\s+)?(?:texte|contenu)\s+"
        r"(?:de\s+|du\s+)?",
    ]
    for pattern in patterns:
        s2 = re.sub(pattern, "", s, flags=re.I)
        if s2 != s:
            s = s2.strip(" .,;:?!")
    s = re.sub(r"\s+et\s+(?:resume|résume|analyse|compare|explique)"
               r"(?:[ -]les?| les?)?\s*.*$", "", s, flags=re.I).strip(" .,;:?!")
    return s or str(text or "").strip()


def _slug(message: str, limit: int = 48) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", str(message or "").lower()).strip("-")
    return (base[:limit].strip("-") or "document")


def _pick(ranked: Sequence[Dict[str, Any]], names: Iterable[str]) -> Optional[str]:
    names = set(names)
    for item in ranked:
        if item["capability"] in names:
            return item["capability"]
    return None


_FILE_EXT = ("pdf", "docx", "doc", "xlsx", "xls", "pptx", "ppt", "txt", "md",
             "csv", "json", "py", "js", "html", "png", "jpg", "jpeg", "webp",
             "mp3", "wav", "m4a", "mp4", "mov")
_FILE_RE = re.compile(
    r"(?<![\w/])((?:[\w.-]+/)*[\w.-]+\.(?:" + "|".join(_FILE_EXT) + r"))(?![\w])",
    re.I)


def _message_file(text: str) -> str:
    """Nom de fichier cité dans la phrase (pas seulement les pièces jointes)."""
    raw = str(text or "")
    for match in re.finditer(r"[`\"']([^`\"']+\.(?:[A-Za-z0-9]{1,8}))[`\"']", raw):
        if match.group(1).lower().rsplit(".", 1)[-1] in _FILE_EXT:
            return match.group(1).strip()
    match = _FILE_RE.search(raw)
    return match.group(1).strip(" .,;:") if match else ""


def _message_files(text: str) -> List[str]:
    return [m.group(1).strip(" .,;:") for m in _FILE_RE.finditer(str(text or ""))]


def _pages(text: str) -> List[int]:
    """Pages humaines (1-based) -> index PDFSurgeon (0-based)."""
    norm = normalize(text)
    found: List[int] = []
    # normalize() transforme « 1-2 » en « 1 2 » : accepter aussi l'espace.
    rng = re.search(r"pages?\s+(\d+)\s*(?:a|à|et|-|jusqu.?a)?\s*(\d+)", norm)
    if rng:
        a, b = int(rng.group(1)), int(rng.group(2))
        if a <= b and b - a <= 200:
            return list(range(max(0, a - 1), b))
    for match in re.finditer(r"pages?\s+(\d+)", norm):
        n = int(match.group(1))
        if n >= 1:
            found.append(n - 1)
    return found


def _app_name(text: str) -> str:
    m = re.search(r"(?:application|app|service|moteur)\s+(?:de\s+|du\s+|la\s+|le\s+)?([\w-]+)",
                  str(text or ""), re.I)
    if m:
        return m.group(1).strip(" .,;:")
    m = re.search(r"(?:arrete|arrête|demarre|démarre|lance|stoppe)\s+(?:le\s+|la\s+|l\s*)?([\w-]+)",
                  str(text or ""), re.I)
    return m.group(1).strip(" .,;:") if m else ""


def _quoted(text: str, default: str = "") -> str:
    m = re.search(r"[\"']([^\"']{1,300})[\"']", str(text or ""))
    return m.group(1) if m else default


def _form_values(text: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    for m in re.finditer(r"([\w][\w \-]{0,40}?)\s*(?:=|:)\s*([^,;\n]+)", str(text or "")):
        key = re.sub(r"^(?:remplis|remplir|le|la|les|champ|champs)\s+", "", m.group(1).strip(), flags=re.I)
        val = m.group(2).strip(" \"'")
        if key and val and len(key) <= 40:
            values[key] = val
    return values


def _post_id(text: str) -> str:
    norm = normalize(text)
    m = re.search(r"(?:post|publication|brouillon)\s*(?:n|#|num(?:ero)?)?\s*([0-9a-f]{2,})", norm)
    if m:
        return m.group(1)
    m = re.search(r"\b(\d{2,})\b", norm)
    return m.group(1) if m else ""


def _pdf_plan(norm: str, text: str, f0: str, files: Sequence[str]) -> Tuple[str, Dict[str, Any], bool]:
    """Choisit l'opération PDF réelle d'après le verbe, pas un score global."""
    pages = _pages(text)
    if "fusion" in norm or "merge" in norm:
        all_files = list(dict.fromkeys([*files, *_message_files(text)]))
        return "pdf_merge", {"files": all_files or ([f0] if f0 else [])}, len(all_files) < 2
    if any(w in norm for w in ("parse", "complexe", "tableau", "markdown", "llamaparse")):
        return "doc_parse", {"file": f0}, not bool(f0)
    if any(w in norm for w in ("optimise", "optimiser", "compresse", "compresser",
                               "reduis", "réduis", "reduire", "réduire")):
        return "pdf_optimize_file", {"file": f0}, not bool(f0)
    if any(w in norm for w in ("formulaire", "champs", "remplis", "remplir", "field")):
        values = _form_values(text)
        write = any(w in norm for w in ("remplis", "remplir", "saisis", "saisir"))
        args = {"file": f0}
        if values:
            args["values"] = values
        return "pdf_fields", args, (not bool(f0)) or (write and not values)
    if any(w in norm for w in ("protege", "protège", "chiffre", "mot de passe", "password")):
        pw = _quoted(text)
        return "pdf_protect", {"file": f0, "action": "encrypt", "password": pw}, not bool(f0 and pw)
    if any(w in norm for w in ("annote", "annoter", "surligne", "souligne", "strikeout")):
        return "pdf_annotate_page", {"file": f0, "page": (pages or [0])[0],
                                     "action": "highlight"}, not bool(f0)
    if any(w in norm for w in ("tourne", "tourner", "pivote", "pivoter", "rotation", "rotate")):
        deg = 90
        m = re.search(r"\b(90|180|270)\b", norm)
        if m:
            deg = int(m.group(1))
        return "pdf_page_rotate", {"file": f0, "pages": pages or [0], "delta": deg}, not bool(f0)
    if ("supprime" in norm or "retire" in norm) and "texte" in norm:
        pair = re.search(r"(?:supprime|retire)\s+(?:le\s+)?texte\s+(.+?)(?:\s+du\s+pdf|\.|$)", text, re.I)
        return "pdf_replace_text", {"file": f0, "old": pair.group(1).strip(" \"'") if pair else "",
                                    "new": ""}, not bool(f0 and pair)
    if any(w in norm for w in ("supprime", "supprimer", "retire", "retirer", "delete")):
        return "pdf_page_delete", {"file": f0, "pages": pages or []}, not bool(f0 and pages)
    if any(w in norm for w in ("deplace", "déplace", "bouge", "move")):
        m = re.search(r"page\s+(\d+).*?(?:vers|a|à|en)\s+(\d+)", norm)
        if m:
            return "pdf_page_move", {"file": f0, "src": int(m.group(1)) - 1,
                                     "dst": int(m.group(2)) - 1}, not bool(f0)
        return "pdf_page_move", {"file": f0, "src": 0, "dst": 0}, True
    if any(w in norm for w in ("duplique", "duplicate", "copie")):
        return "pdf_page_duplicate", {"file": f0, "pages": pages or []}, not bool(f0 and pages)
    if any(w in norm for w in ("insere", "insère", "page blanche", "blank")):
        idx = pages[0] if pages else 0
        return "pdf_insert_blank", {"file": f0, "index": idx}, not bool(f0)
    if any(w in norm for w in ("texte", "contenu", "lis", "lire")) and not any(
            w in norm for w in ("remplace", "remplacer", "modifie", "modifier",
                                "supprime", "retire")):
        # « extrait le texte » = lire le contenu, pas découper des pages.
        return "pdf_extract_text", {"file": f0, "lang": "ara+fra"}, not bool(f0)
    if (any(w in norm for w in ("decoupe", "découpe", "decouper", "split", "segment"))
            or (("extrait" in norm or "extrai" in norm) and "page" in norm)):
        return "pdf_split_pages", {"file": f0, "pages": pages or []}, not bool(f0 and pages)
    if any(w in norm for w in ("recadre", "rogne", "crop")):
        return "pdf_crop_page", {"file": f0, "pages": pages or [0]}, not bool(f0)
    if any(w in norm for w in ("aplatis", "aplatir", "flatten")):
        return "pdf_flatten", {"file": f0, "pages": pages or []}, not bool(f0)
    if any(w in norm for w in ("remplace", "remplacer", "modifie", "modifier")):
        pair = re.search(r"(?:remplac\w*|modifi\w*)\s+(.+?)\s+par\s+(.+?)(?:\.|$)", text, re.I)
        return "pdf_replace_text", {
            "file": f0,
            "old": pair.group(1).strip(" \"'") if pair else "",
            "new": pair.group(2).strip(" \"'\n") if pair else "",
        }, not bool(f0 and pair)
    if any(w in norm for w in ("info", "information", "metadonnee", "métadonnée", "combien de pages")):
        return "pdf_info_file", {"file": f0}, not bool(f0)
    return "pdf_extract_text", {"file": f0, "lang": "ara+fra"}, not bool(f0)


def _clean_address(text: str) -> str:
    """Extrait une adresse d'une demande qui cite explicitement la capacité."""
    s = " ".join(str(text or "").split())
    s = re.sub(r"(?i)\b(?:maps[_ ]geocode|maps[_ ]route|geocode|géocode|"
               r"coordonnees|coordonnées)\b", " ", s)
    s = re.sub(r"(?i)\b(?:utilise|utiliser|appelle|appeler|avec|via|address|adresse)\b",
               " ", s)
    s = " ".join(s.split())
    s = re.sub(r"^\s*(?:de|du|des|la|le|les|l'?)\s+", "", s, flags=re.I)
    return s.strip(" .,;:!?\"'")


def _route_points(text: str) -> tuple[str, str]:
    m = re.search(r"(?:de|depuis)\s+(.+?)\s+(?:a|à|vers|jusqu.?a)\s+(.+)", text, re.I)
    if not m:
        m = re.search(r"([A-Z][\w-]+(?:\s+[A-Z][\w-]+)?)\s+(?:vers|a|à)\s+"
                      r"([A-Z][\w-]+(?:\s+[A-Z][\w-]+)?)", text)
    if not m:
        return "", ""
    return m.group(1).strip(" .,;:"), m.group(2).strip(" .,;:")


_WEATHER_TIME = re.compile(
    r"\b(?:demain|aujourd.?hui|ce\s+soir|ce\s+matin|cette\s+semaine|"
    r"maintenant|apr[eè]s[- ]demain|dans\s+\d+\s+jours?)\b", re.I)


def _city_name(city: str) -> str:
    city = _WEATHER_TIME.sub(" ", str(city or ""))
    city = re.sub(r"\s+(?:avec|via|pour)$", "", city.strip(), flags=re.I)
    return " ".join(city.split()).strip(" .,;:?!")


def _city_for_weather(text: str) -> str:
    m = re.search(r"(?:a|à|pour|sur|de)\s+([a-z][\w-]*(?:\s+[a-z][\w-]*)?)\s*[?.!]*\s*$",
                  text, re.I)
    return _city_name(m.group(1)) if m else ""


def _generic_args(cap: Capability, topic: str, f0: str,
                  files: Sequence[str], text: str) -> Dict[str, Any]:
    props = set((cap.schema or {}).get("properties") or {})
    args: Dict[str, Any] = {}
    if "file" in props and f0:
        args["file"] = f0
    if "files" in props:
        args["files"] = [*files] if files else ([f0] if f0 else [])
    for key in ("query", "q", "topic", "prompt", "request", "task", "message", "goal", "script"):
        if key in props:
            args[key] = topic
            break
    # Outils dont les arguments ne sont pas les clés génériques ci-dessus.
    # Sans ceci, une capacité citée par son identifiant recevait {} et le
    # plan demandait « Quelle adresse ? » alors que l'adresse était fournie.
    if "address" in props:
        args["address"] = _clean_address(text) or topic
    if "origin" in props or "destination" in props:
        origin, destination = _route_points(text)
        if "origin" in props:
            args["origin"] = origin
        if "destination" in props:
            args["destination"] = destination
    if cap.id in ("weather_current", "weather_forecast") and "q" in props:
        clean = re.sub(r"(?i)\b(?:weather_current|weather_forecast)\b", " ", text)
        args["q"] = _city_for_weather(clean) or topic
    if "text" in props:
        args["text"] = topic
    if "url" in props:
        m = re.search(r"https?://[^\s)>,]+", text)
        args["url"] = m.group(0).rstrip(".,;:") if m else ""
    if "name" in props:
        args["name"] = _app_name(text)
    if "post_id" in props:
        args["post_id"] = _post_id(text)
    if "conversation_id" in props:
        m = re.search(r"(?:conversation|fil|session)\s*#?\s*([0-9a-f]{2,})", normalize(text))
        args["conversation_id"] = m.group(1) if m else ""
    if "model" in props:
        m = re.search(r"(?:modele|modèle|model)\s+(.+)$", text, re.I)
        args["model"] = m.group(1).strip() if m else ""
    if "path" in props and f0:
        args["path"] = f0
    return args


def _cited_capability(text: str) -> Optional[Capability]:
    """Only an explicit invocation overrides routing, never a casual mention."""
    norm = normalize(request_contract.instruction_text(text))
    candidates = []
    for cap in REGISTRY.all():
        if cap.kind == "connector" or cap.id == "chef_run":
            continue
        label = normalize(cap.id.replace("_", " "))
        if label:
            candidates.append((len(label), label, cap))
    for _, label, cap in sorted(candidates, reverse=True, key=lambda x: x[0]):
        pattern = (rf"\b(?:utilise|utiliser|appelle|appeler|execute|executer|lance|lancer|use|call|run)"
                   rf"\s+(?:(?:l outil|outil|la capacite|the tool|tool)\s+)?{re.escape(label)}(?!\w)")
        invocation = re.search(pattern, norm)
        if (norm == label or (invocation and not request_contract.negated_at(norm, invocation.start(), invocation.end()))):
            return cap
    return None


_TEXT_INPUTS = {".txt", ".md", ".csv", ".json", ".html", ".xml", ".yaml", ".yml",
                ".log", ".py", ".js", ".ts", ".tsx", ".jsx", ".css"}


def _document_analysis(files: Sequence[str], objective: str, language: str) -> List[Dict[str, Any]]:
    sources = list(dict.fromkeys(files)) or [""]
    steps = []
    for index, path in enumerate(sources, 1):
        pdf = not path or Path(path).suffix.lower() == ".pdf"
        steps.append(_step(
            "pdf_extract_text" if pdf else "code_read_file",
            {"file": path} if pdf else {"path": path}, sid=f"s{index}", retries=0,
            needs_input=not bool(path), question="Quel document dois-je analyser ?" if not path else "",
            fallback=[{"tool": "pdf_ocr", "args": {"file": path}}] if pdf else []))
    material = "$steps.s1.output" if len(sources) == 1 else "\n\n".join(
        f"Source {index} : {path}\n$steps.s{index}.output" for index, path in enumerate(sources, 1))
    steps.append(_step("report_write", {"objective": objective, "material": material,
                      "language": language, "source_files": [p for p in sources if p],
                      "response_mode": "document"}, sid=f"s{len(steps)+1}",
                      depends_on=[step["id"] for step in steps], timeout=420, retries=0))
    return steps


def compose(message: str, intent: Dict[str, Any],
            files: Optional[Sequence[str]] = None,
            options: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    text = str(message or "")
    norm = normalize(text)
    files = list(files or [])
    ranked = intent.get("ranked") or []
    action = intent.get("action") or "analyze"
    language = intent.get("language") or "fr"
    category = intent.get("category") or "autre"
    contract = intent.get("contract") or {}
    topic = _topic(text)
    query = _query(text)
    # Le portail transmet les préférences explicites de l'utilisateur. Elles
    # servent uniquement de défauts : une contrainte écrite dans la demande
    # reste prioritaire et aucune préférence n'est inventée.
    profile = (options or {}).get("user_profile") or {}
    f0 = _first_file(files) or _message_file(text)
    steps: List[Dict[str, Any]] = []
    cited = _cited_capability(text)
    if cited is not None:
        steps.append(_step(cited.id, _generic_args(cited, topic, f0, files, text), sid="s1"))
        return steps

    if contract.get("deliverable") == "analysis":
        return _document_analysis(files or ([f0] if f0 else []), text, language)

    if contract.get("deliverable") == "book":
        args = {"topic": contract.get("subject") or text, "instructions": text,
                "language": language, **contract.get("constraints", {})}
        dependencies = []
        material = []
        if files:
            readers = _document_analysis(files, text, language)[:-1]
            steps.extend(readers)
            dependencies.extend(step["id"] for step in readers)
            material.extend(f"Source {path}\n$steps.{step['id']}.output"
                            for path, step in zip(files, readers))
        if contract.get("research_requested"):
            steps.append(_step("web_search", {"query": args["topic"]}, sid="sources", retries=0))
            dependencies.append("sources")
            material.append("Résultats de recherche\n$steps.sources.output")
        if material:
            args["reference_context"] = "\n\n".join(material)
        if "pdf" in contract.get("requested_outputs", []):
            args["format"] = "pdf"
        steps.append(_step("book_generate", args, sid="book", depends_on=dependencies,
                           timeout=3700.0, retries=0))
        return steps

    revision_project = _video_revision_project(text)
    if revision_project and not _video_creation(text) and _has(REGISTRY, "video_revise"):
        return [_step("video_revise", {"project": revision_project, "instruction": text}, sid="s1", timeout=1800.0)]

    # Révision d'un livrable : « raccourcis/réduis/corrige … ». Le fichier
    # existe (v1.md) et document_revise écrit v2 sans écraser (bloc 2/3).
    _REVISE_RE = re.compile(
        r"\b(?:raccourci\w*|raccourcir|redui\w*|reduire|revise\w*|reviser|corrige\w*|"
        r"corriger|reformul\w*|resume\w*|condense\w*|shorten|revise|rewrite|"
        r"proofread|halve)\b", re.I)
    if _REVISE_RE.search(norm) and (f0 or has_term(norm, ("document", "livrable", "texte",
                                                          "article", "fichier"))):
        if _has(REGISTRY, "document_revise"):
            args = {"instruction": topic}
            if f0:
                args["path"] = f0
            args["language"] = language
            steps.append(_step("document_revise", args, sid="s1"))
            return steps

    # Diagnostic de configuration : un vrai état, jamais une réponse inventée.
    if _is_setup_question(norm):
        steps.append(_step("setup_status", {}, sid="s1"))
        return steps

    # Self-model : le systeme répond sur ses capacités mesurées, pas de mémoire.
    if _is_self_model_question(norm):
        steps.append(_step("self_model", {"query": text}, sid="s1"))
        return steps

    # ------------------------------------------------------------ PDF direct
    # « Fais un PDF avec ce texte : test » doit créer le PDF, pas lancer
    # code_agent (constaté le 2026-11-29 : code_agent + document_write inutiles).
    pdf_create = (contract.get("deliverable") == "pdf" or (not files and category != "video" and has_term(norm, ("pdf",))
                  and has_term(norm, ("cree", "creer", "fais", "faire", "genere",
                                      "generer", "exporte", "exporter", "redige",
                                      "rediger"))
                  and not (has_term(norm, ("ce pdf", "ce document"))
                           and not has_term(norm, ("ce texte", "ce contenu")))))
    if pdf_create:
        if files:
            steps = _document_analysis(files, text, language)
            report_id = steps[-1]["id"]
            steps.append(_step("pdf_export", {"file": _slug(topic)+".pdf", "title": topic[:120],
                          "content": f"$steps.{report_id}.output"}, sid=f"s{len(steps)+1}",
                          depends_on=[report_id], timeout=300.0))
            return steps
        if contract.get("research_requested"):
            return [
                _step("web_search", {"query": contract.get("subject") or query}, sid="s1"),
                _step("report_write", {"objective": text, "material": "$steps.s1.output",
                                       "language": language, "title": contract.get("subject") or topic},
                      sid="s2", depends_on=["s1"], timeout=600.0),
                _step("pdf_export", {"file": _slug(topic) + ".pdf", "title": contract.get("subject") or topic[:120],
                                     "content": "$steps.s2.output"},
                      sid="s3", depends_on=["s2"], timeout=300.0),
            ]
        body = ""
        mb = re.search(r"(?:avec\s+(?:ce\s+)?texte|contenu|content|texte)\s*[:\-]\s*(.+)$",
                       text, re.I | re.S)
        if mb:
            body = mb.group(1).strip()
        mt = re.search(r"(?:titre|title)\s*[:=]\s*[\"'«]?(.+?)"
                       r"(?:\s+et\s+(?:le\s+)?contenu|\s+contenu|$)", text, re.I)
        title = mt.group(1).strip(" .,;:\"'«»") if mt else ""
        if not body:
            mb = re.search(r":\s*(.+)$", text, re.S)
            if mb:
                body = mb.group(1).strip()
        out_name = f"{_slug(title or body or topic)[:60] or 'document'}.pdf"
        if body and len(body) >= 2:
            steps.append(_step("pdf_export",
                               {"file": out_name, "title": title or body[:120],
                                "content": body}, sid="s1"))
        else:
            steps.append(_step("document_write",
                               {"topic": topic, "language": language}, sid="s1",
                               timeout=300.0))
            steps.append(_step("pdf_export",
                               {"file": out_name, "title": title or topic[:120],
                                "content": "$steps.s1.output"}, sid="s2",
                               depends_on=["s1"], timeout=300.0))
        return steps

    # --------------------------------------------------- contrôle de service
    # « arrête l'application X » doit rester une action système même si le mot
    # « studio » ou « code » fait pencher le score vers une autre catégorie.
    service_target = bool(re.search(r"\b(?:application|app|service|moteur|aider)\b", norm))
    if service_target and any(w in norm for w in ("arrete", "arrête", "arreter", "arrêter",
                                                  "stoppe", "stop")):
        app = _app_name(text)
        if "aider" in norm:
            steps.append(_step("aider_stop", {}, sid="s1"))
        else:
            steps.append(_step("app_stop", {"name": app}, sid="s1", needs_input=not bool(app)))
    elif service_target and any(w in norm for w in ("demarre", "démarre", "demarrer",
                                                    "démarrer", "start")):
        app = _app_name(text)
        steps.append(_step("app_start", {"name": app}, sid="s1", needs_input=not bool(app)))
    elif (f0 and not Path(f0).is_file()
          and Path(f0).suffix.lower() not in (".pdf",)
          and (action in ("create", "generate", "edit") or any(
              w in norm for w in ("cree", "crée", "ecris", "écris", "genere", "génère",
                                  "nouveau fichier", "nouvelle fichier")))):
        # Un nom de fichier absent = cible à CRÉER, pas un fichier à lire.
        # Avant, « crée hello.py » planifiait code_read_file sur un fichier
        # inexistant (audit 2026-11-28).
        ext = Path(f0).suffix.lower()
        code_ext = (".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".sh",
                    ".ps1", ".java", ".c", ".cpp", ".go", ".rs", ".php", ".rb")
        # Création simple et bornée (un fichier + un contenu inline) : inutile
        # de lancer l'agent coderr, qui bouclait et créait hello_audit2.py puis
        # hello_audit3.py (audit 2026-11-28). Les vraies tâches de code
        # (fonction, classe, test, exécution) restent confiées à code_agent.
        simple_code = (ext in code_ext
                       and bool(re.search(r"\b(?:avec|contenant|contenu|content|"
                                          r"print|affiche|afficher|display)\b", norm))
                       and not any(w in norm for w in
                                   ("fonction", "classe", "module", "test", "refactor",
                                    "corrige", "debug", "execute", "lance", "teste")))
        if ext in code_ext and not simple_code:
            steps.append(_step("code_agent", {"request": topic}, sid="s1"))
        else:
            m = re.search(r"(?:contenant|contenu|content|avec|"
                          r"qui\s+affiche|affiche|afficher|display)\s+(.+)$", text, re.I)
            content = m.group(1).strip(" .,;:\"'") if m else topic
            if simple_code:
                content = re.sub(r"^(?:une?|la)\s+lignes?\s+", "", content, flags=re.I)
                pm = re.search(r"\bprint\s*\(?\s*[\"']?([^\"')\n]+)", content, re.I)
                if ext == ".py":
                    if pm:
                        content = f'print("{pm.group(1).strip()}")'
                    elif not re.search(r"\b(?:print|input|def|import|for|if|while)\b", content):
                        content = f'print("{content}")'
            steps.append(_step("code_write_file", {"path": Path(f0).name,
                                                   "content": content}, sid="s1"))
    elif Path(f0).suffix.lower() in (".txt", ".md", ".csv", ".json", ".html", ".py",
                                     ".js", ".log", ".xml", ".yaml", ".yml") and not any(
            w in norm for w in ("corrige", "modifie", "edite", "édite", "refactorise",
                                "execute", "lance", "teste")):
        steps.append(_step("code_read_file", {"path": f0}, sid="s1"))
    elif any(w in norm for w in ("modele", "modèle", "modeles", "modèles", "gguf")) and not any(
            w in norm for w in ("code", "agent", "role", "rôle", "source", "sources",
                                "recherche", "resume", "actualite")):
        if any(w in norm for w in ("charge", "charger", "load")):
            m = re.search(r"(?:modele|modèle|model)\s+(.+)$", text, re.I)
            steps.append(_step("model_load", {"model": m.group(1).strip() if m else ""},
                               sid="s1", needs_input=not bool(m)))
        else:
            steps.append(_step("app_models", {}, sid="s1"))

    # --------------------------------------------------------- météo / cartes
    # Ces deux intégrations ont leurs propres clés : on les route AVANT les
    # branches génériques, sinon « météo » finissait en document PDF.
    elif any(w in norm for w in ("meteo", "météo", "weather", "temperature", "température",
                               "previsions", "prévisions", "forecast", "quel temps",
                               "temps fait", "temps qu il fait")):
        city = ""
        m = re.search(r"(?:a|à|pour|sur|de)\s+([a-z][\w-]*(?:\s+[a-z][\w-]*)?)\s*[?.!]*\s*$",
                      text, re.I)
        if m:
            city = _city_name(m.group(1))
        forecast = any(w in norm for w in ("prevision", "prévision", "forecast", "demain",
                                           "semaine", "5 jours", "cinq jours"))
        tool = "weather_forecast" if forecast else "weather_current"
        steps.append(_step(tool, {"q": city, "lang": language, "units": "metric"},
                           sid="s1", needs_input=not bool(city),
                           question="" if city else "Quelle ville pour la météo ?"))
    elif any(w in norm for w in ("itineraire", "itinéraire", "trajet", "route", "distance",
                                 "directions", "geocode", "géocode", "coordonnees", "coordonnées",
                                 "lieux", "adresse", "ou se trouve", "où se trouve")):
        origin, destination = "", ""
        m = re.search(r"(?:de|depuis)\s+(.+?)\s+(?:a|à|vers|jusqu.?a)\s+(.+)", text, re.I)
        if not m:
            m = re.search(r"([A-Z][\w-]+(?:\s+[A-Z][\w-]+)?)\s+(?:vers|a|à)\s+([A-Z][\w-]+(?:\s+[A-Z][\w-]+)?)", text)
        if m:
            origin, destination = m.group(1).strip(" .,;:"), m.group(2).strip(" .,;:")
        if any(w in norm for w in ("itineraire", "itinéraire", "trajet", "route", "distance", "directions")):
            steps.append(_step("maps_route", {"origin": origin, "destination": destination,
                                              "mode": "driving", "language": language},
                               sid="s1", needs_input=not bool(origin and destination)))
        elif any(w in norm for w in ("geocode", "géocode", "coordonnees", "coordonnées")):
            address = _clean_address(text)
            steps.append(_step("maps_geocode", {"address": address or topic, "language": language},
                               sid="s1", needs_input=not bool(address)))
        else:
            place = re.sub(r"^(?:ou|où)\s+se\s+trouve(?:nt)?\s+", "", text, flags=re.I)
            place = re.sub(r"^(?:trouve|cherche|localise)\s+", "", place, flags=re.I)
            steps.append(_step("maps_places", {"query": place.strip(" ?.!"), "language": language}, sid="s1"))

    # ------------------------------------------------------------- documents
    elif category != "video" and (category == "documents" or Path(f0).suffix.lower() == ".pdf" or any(
            Path(f).suffix.lower() == ".pdf" for f in files)):
        suffix = Path(f0).suffix.lower()
        if suffix in (".txt", ".md", ".csv", ".json", ".html", ".py", ".js", ".log", ".xml", ".yaml", ".yml"):
            steps.append(_step("code_read_file", {"path": f0}, sid="s1",
                               needs_input=not bool(f0)))
        elif suffix in (".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt") or any(
                w in norm for w in ("docx", "xlsx", "pptx")):
            steps.append(_step("doc_parse", {"file": f0}, sid="s1",
                               needs_input=not bool(f0)))
        elif action in ("create", "generate", "edit") and (not f0 or not Path(f0).is_file()):
            # Un nom de fichier .pdf dans la demande est une SORTIE, pas une
            # entrée : avant, « crée audit.pdf » planifiait pdf_extract_text
            # sur un fichier inexistant (audit 2026-11-28).
            out_name = (Path(f0).name if f0 and Path(f0).suffix.lower() == ".pdf"
                        else f"{_slug(topic)[:60] or 'document'}.pdf")
            title = ""
            mt = re.search(r"(?:titre|title)\s*[:=]?\s*[\"'«]?(.+?)"
                           r"(?:\s+et\s+(?:le\s+)?contenu|\s+contenu|$)", text, re.I)
            if mt:
                title = mt.group(1).strip(" .,;:\"'«»")
            steps.append(_step("document_write",
                               {"topic": topic, "language": language}, sid="s1",
                               timeout=300.0))
            steps.append(_step("pdf_export",
                               {"file": out_name, "title": title or topic[:120],
                                "content": "$steps.s1.output"}, sid="s2",
                               depends_on=["s1"], timeout=300.0))
        elif f0:
            tool, args, needs = _pdf_plan(norm, text, f0, files)
            fallback = [{"tool": "pdf_ocr", "args": {"file": f0, "lang": "ara+fra"}}] \
                if tool == "pdf_extract_text" else []
            q = ""
            if needs and tool == "pdf_fields":
                q = "Quelles valeurs dois-je saisir dans le formulaire (champ = valeur) ?"
            elif needs and tool == "pdf_protect":
                q = "Quel mot de passe dois-je appliquer à ce PDF ?"
            elif needs and tool in ("pdf_split_pages", "pdf_page_delete",
                                    "pdf_page_duplicate", "pdf_page_rotate"):
                q = "Quelles pages (numéros, ex. 1-3) ?"
            steps.append(_step(tool, args, sid="s1", fallback=fallback,
                               needs_input=needs, question=q))
        else:
            steps.append(_step("pdf_extract_text", {"file": "", "lang": "ara+fra"},
                               sid="s1", needs_input=True))

    # ------------------------------------------------------------- recherche
    elif category != "video" and (category == "recherche" or any(
            w in norm for w in ("cherche", "recherche", "actualite", "news"))):
        url = ""
        m = re.search(r"https?://[^\s)>,]+", text)
        if m:
            url = m.group(0).rstrip(".,;:")
        news = any(w in norm for w in ("actualite", "news", "aujourd", "presse"))
        deep = any(w in norm for w in ("approfondie", "approfondi", "enquete", "osint",
                                       "dossier", "deep research", "recherche poussee",
                                       "recherche poussée"))
        wants_report = any(w in norm for w in (
            "resume", "résume", "synthese", "synthèse", "rapport", "analyse",
            "compare", "comparatif"))
        embed = any(w in norm for w in ("embedding", "embeddings", "vecteur", "vectorise",
                                        "vectoriser", "similarite", "similarité"))
        stock_media = any(w in norm for w in (
            "image stock", "images stock", "photo stock", "photos stock",
            "video stock", "videos stock", "banque d image", "banque d images",
            "footage", "clip stock", "stock photo", "stock video"))
        if stock_media and _has(REGISTRY, "video_stock"):
            kind = "video" if any(w in norm for w in ("video", "footage", "clip")) else "photo"
            tool = "video_stock"
            args = {"action": "search", "query": query, "kind": kind}
            fb = [{"tool": "web_search", "args": {"query": query}}]
        elif embed and _has(REGISTRY, "jina_embed"):
            tool = "jina_embed"
            args = {"texts": [query]}
            fb = [{"tool": "rerank_documents", "args": {"query": topic}}]
        elif url and any(w in norm for w in ("extrait", "extraire", "lis", "lire", "contenu",
                                              "page", "texte", "resume", "résume")):
            tool = "page_extract"
            args = {"url": url, "max_chars": 12000}
            fb = [{"tool": "web_search", "args": {"query": url}}]
        elif news and _has(REGISTRY, "news_search"):
            tool = "news_search"
            args = {"query": query, "language": language}
            fb = [{"tool": "web_search", "args": {"query": query}}]
        elif deep:
            tool = "deep_research"
            args = {"topic": query, "timeout": 180}
            fb = [{"tool": "web_search", "args": {"query": query}}]
        else:
            tool = "web_search"
            args = {"query": query}
            fb = [{"tool": "deep_research", "args": {"topic": query}}]
        steps.append(_step(tool, args, sid="s1", fallback=fb))
        if wants_report and tool not in ("deep_research", "page_extract") and not url:
            steps.append(_step(
                "report_write",
                {"objective": topic, "material": "$steps.s1.output",
                 "language": language, "title": query},
                sid="s2", depends_on=["s1"], timeout=600.0))

    # ----------------------------------------------------------------- vidéo
    elif category == "video":
        style_change = not _video_creation(text) and "change" in norm and "style" in norm
        clips = [f for f in files if Path(f).suffix.lower() in (".mp4", ".mov", ".webm", ".mkv")]
        if len(clips) >= 2 and _has(REGISTRY, "video_montage") and re.search(r"\b(monte|assemble|concatene)\b", norm):
            steps.append(_step("video_montage", {"clips": clips}, sid="s1", timeout=1000.0))
        elif "style" in norm and not _video_creation(text) and "montre" not in norm:
            steps.append(_step("video_styles", {"limit": 24}, sid="s1"))
        elif style_change:
            steps.append(_step("video_style_change", {"project": "", "style_id": ""}, sid="s1",
                               needs_input=True))
        elif not _video_creation(text) and any(w in norm for w in ("liste", "catalogue", "quels styles")):
            steps.append(_step("video_styles", {"limit": 24}, sid="s1"))
        else:
            horizontal = any(w in norm for w in ("horizontal", "16:9", "16 9", "paysage", "landscape"))
            short_format = bool(re.search(r"\b(shorts?|reels?|tiktok|vertical|portrait|9 16)\b", norm))
            preferred_format = str(profile.get("preferred_format") or "").lower()
            preferred_horizontal = preferred_format in ("horizontal", "16:9", "landscape", "youtube")
            preferred_vertical = preferred_format in ("vertical", "9:16", "portrait", "shorts", "reels")
            explicit_format = horizontal or short_format or bool(re.search(
                r"\b(?:16\s*:?\s*9|9\s*:?\s*16|horizontal|vertical|portrait|landscape|shorts?|reels?|tiktok)\b",
                norm))
            fmt = ("horizontal" if horizontal or ("youtube" in norm and not short_format)
                   else "vertical" if short_format
                   else "horizontal" if preferred_horizontal and not explicit_format
                   else "vertical" if preferred_vertical and not explicit_format
                   else "vertical")
            video_subject = contract.get("subject") or topic
            subject_m = re.search(
                r"(?:sur|à propos de|au sujet de|qui (?:explique|présente|raconte)|expliquant)\s+(.+)$",
                text, re.IGNORECASE)
            if subject_m and not contract.get("subject"):
                candidate = re.split(
                    r"(?:\s*,\s*|\s+)(?:avec|sans)\s+(?:musique|voix|narration|stock|sous[- ]titres)\b",
                    subject_m.group(1), maxsplit=1, flags=re.IGNORECASE,
                )[0].strip(" .,")
                if len(candidate) >= 6:
                    video_subject = candidate
            silent = bool(re.search(r"\b(?:muette?|silencieuse?|sans (?:son|audio)|no audio)\b", norm))
            args = {
                "topic": video_subject, "brief": text, "language": language,
                "aspect": "16:9" if fmt == "horizontal" else "9:16",
                "use_voice": not silent and not bool(re.search(r"\b(sans|pas de|no) (voix|narration|voice)", norm)),
                "use_captions": not bool(re.search(r"\b(sans|pas de|no) (sous titres|captions|subtitles)", norm)),
                "use_music": not silent and not bool(re.search(r"\b(sans|pas de|no) (musique|music)", norm)),
                "stock": not bool(re.search(r"\b(sans|pas de|no) (stock|medias externes|contenu externe|footage)", norm)),
                "auto_direction": True, "name": video_subject[:60],
                # Politique C : la gateway décide (cloud_first + repli local),
                # au lieu de forcer le petit modèle local comme avant.
                "llm_route": "auto",
            }
            duration = requested_seconds(text)
            if duration is not None:
                args["target_seconds"] = duration
            args.update(contract.get("constraints") or {})
            # --- Long format cashcow (>180 s) : le studio refuse tout rendu
            # au-delà de 180 s, donc la vidéo longue passe par les chapitres.
            # Déclenchement : durée explicite > 180 s, ou signal fort
            # (top/classement, actualité, faits, documentaire) sans durée et
            # hors format court (un Short reste sur video_make).
            long_format = False
            if _has(REGISTRY, "video_cashcow"):
                if duration is not None and duration > 180:
                    long_format = True
                elif duration is None and not short_format and TRIGGER_RE.search(norm):
                    long_format = True
            dependencies = []
            reference_pdf = next((file for file in files if Path(file).suffix.lower() == ".pdf"), "")
            if reference_pdf and _has(REGISTRY, "pdf_extract_text"):
                steps.append(_step("pdf_extract_text", {"file": reference_pdf}, sid="document"))
                dependencies.append("document")
                args["reference_context"] = "Document de référence fourni :\n$steps.document.output"
            if historical_video(video_subject, text) and _has(REGISTRY, "video_research"):
                steps.append(_step("video_research", {"topic": video_subject, "brief": text},
                                   sid="sources", timeout=240, retries=0))
                dependencies.append("sources")
                args["research_sources"] = "$steps.sources.output"
            elif _has_news_task(norm) and _has(REGISTRY, "web_search"):
                steps.append(_step("web_search", {"query": video_subject}, sid="sources"))
                dependencies.append("sources")
                args["reference_context"] = args.get("reference_context", "") + "\nSources récentes :\n$steps.sources.output"
            ai_tools_niche = is_ai_tools_niche(video_subject)
            recipe_signal = ai_tools_niche or any(term in norm for term in (
                "documentaire", "mini doc", "explicatif", "comparatif", "tutoriel",
            ))
            if long_format:
                steps.append(_step("video_cashcow",
                                   {**args, "structure": detect_structure(text)},
                                   sid="video", timeout=7200.0,
                                   depends_on=dependencies, retries=0))
            elif _has(REGISTRY, "video_recette") and recipe_signal:
                # Garder le contrat historique des demandes vidéo courtes
                # génériques (video_make), tout en envoyant les documentaires
                # et la niche IA vers le pipeline éditorial v2.
                requested_english = has_term(text, ("english", "anglais", "in english", "en anglais"))
                recipe_args = {
                    "message": video_subject,
                    "recette": (
                        "tiktok_reel" if fmt == "vertical"
                        else "ai_tools_documentary" if ai_tools_niche
                        else "explicatif"
                    ),
                    "language": "en" if ai_tools_niche and requested_english else language,
                    "aspect": "16:9" if fmt == "horizontal" else "9:16",
                    "llm_route": "auto",
                }
                if duration is not None:
                    recipe_args["target_seconds"] = duration
                steps.append(_step("video_recette", recipe_args, sid="video",
                                   timeout=1800.0, depends_on=dependencies, retries=0))
            elif _has(REGISTRY, "video_make"):
                steps.append(_step("video_make", {**args, "quality": "pro"}, sid="video",
                                   timeout=1800.0, depends_on=dependencies, retries=0))
            elif _has(REGISTRY, "video_produce"):
                steps.append(_step("video_produce", args, sid="video", timeout=1800.0, depends_on=dependencies))
            elif _has(REGISTRY, "video_pipeline"):
                steps.append(_step("video_pipeline", {**args, "action": "run"}, sid="video",
                                   timeout=1800.0, depends_on=dependencies))
            else:
                steps.append(_step("video_faceless",
                                   {"script": video_subject, "format": fmt, "language": language},
                                   sid="video", timeout=1800.0, depends_on=dependencies))

    # ----------------------------------------------------------------- audio
    elif category == "audio":
        if action == "transcribe" or any(Path(f).suffix.lower() in (".mp3", ".wav", ".m4a", ".mp4") for f in files):
            steps.append(_step("transcribe", {"file": f0, "language": language}, sid="s1"))
        else:
            steps.append(_step("tts_premium", {"text": topic, "voice": ""}, sid="s1",
                               fallback=[{"tool": "video_tts", "args": {"action": "generate", "texte": topic}}]))

    # ------------------------------------------------------------------ code
    elif category == "developpement":
        edit_file = any(w in norm for w in ("edite", "édite", "modifie", "corrige", "refactorise")) and f0
        if edit_file and _has(REGISTRY, "aider_edit"):
            steps.append(_step("aider_edit", {"prompt": topic}, sid="s1"))
        elif (re.match(r"^(python|py|pytest|pip|npm|node|npx|git|dir|ls|type|cat|echo|where|ffprobe)(\s|$)",
                       topic.strip(), re.IGNORECASE)
              and _has(REGISTRY, "code_run")):
            # Commande explicite seulement : « crée puis exécute » est une
            # mission de code, pas une commande shell dont le texte serait le cmd.
            steps.append(_step("code_run", {"cmd": topic, "timeout": 120}, sid="s1",
                               fallback=[{"tool": "code_agent", "args": {"request": topic}}]))
        else:
            steps.append(_step("code_agent", {"request": topic}, sid="s1"))

    # ---------------------------------------------------------------- images
    elif category == "images":
        if any(w in norm for w in ("stock", "banque d image", "illustration")):
            steps.append(_step("video_stock", {"action": "search", "query": topic}, sid="s1"))
        elif any(w in norm for w in ("ocr", "texte", "scanne", "scanné")) and f0:
            steps.append(_step("pdf_ocr", {"file": f0, "lang": "ara+fra" if language == "ar" else "fra+latin"}, sid="s1"))
        elif f0:
            steps.append(_step("vision_analyze", {"file": f0, "question": topic}, sid="s1",
                               fallback=[{"tool": "pdf_ocr", "args": {"file": f0, "lang": "ara+fra"}}]))

    # ---------------------------------------------------------------- social
    elif category == "social":
        post_id = _post_id(text)
        date_m = re.search(r"\b(\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2})?)\b", text)
        if any(w in norm for w in ("replanifie", "replanifier", "reprogramme", "reprogrammer",
                                   "reschedule", "reporte", "reporter")):
            steps.append(_step("social_post_reschedule",
                               {"post_id": post_id, "date": date_m.group(1) if date_m else ""},
                               sid="s1", needs_input=not bool(post_id and date_m)))
        elif any(w in norm for w in ("publie", "publier", "publication", "publish")):
            # Publication irréversible : jamais confirm=true sans décision humaine.
            steps.append(_step("social_publish_now", {"post_id": post_id, "confirm": False},
                               sid="s1", needs_input=True,
                               question=("Publier est irréversible. Confirmez-vous la publication "
                                         "immédiate de ce post ? (répondez « confirme »)")))
        elif any(w in norm for w in ("supprime", "supprimer", "delete")) and post_id:
            steps.append(_step("social_post_delete", {"post_id": post_id}, sid="s1"))
        elif any(w in norm for w in ("plateforme", "fournisseur", "providers", "canal", "connecte")):
            steps.append(_step("social_providers", {}, sid="s1"))
        elif any(w in norm for w in ("statut", "etat", "état", "service")):
            steps.append(_step("social_status", {}, sid="s1"))
        elif any(w in norm for w in ("liste", "lister", "posts", "publications", "brouillons")):
            steps.append(_step("social_post_list", {}, sid="s1"))
        else:
            steps.append(_step("social_schedule", {"content": topic, "integration_id": "",
                                                   "publish_date": date_m.group(1) if date_m else ""},
                               sid="s1", needs_input=True))

    # ---------------------------------------------------------------- mémoire
    elif category == "memoire":
        conv = ""
        m = re.search(r"(?:conversation|fil|session)\s*#?\s*([0-9a-f]{2,})", norm)
        if m:
            conv = m.group(1)
        if any(w in norm for w in ("supprime", "supprimer", "efface", "delete")) and "conversation" in norm:
            steps.append(_step("conversation_delete", {"conversation_id": conv},
                               sid="s1", needs_input=not bool(conv)))
        elif any(w in norm for w in ("liste", "lister", "historique")) and "conversation" in norm:
            steps.append(_step("conversation_list", {}, sid="s1"))
        elif "conversation" in norm and conv:
            steps.append(_step("conversation_get", {"conversation_id": conv}, sid="s1"))
        elif action in ("create", "edit") or any(w in norm for w in ("souviens", "retiens", "memorise", "mémorise")):
            steps.append(_step("memory_write", {"text": topic, "source": "planner"}, sid="s1"))
        else:
            steps.append(_step("memory_search", {"query": topic, "limit": 8}, sid="s1"))

    # --------------------------------------------------------- automatisation
    elif category == "automatisation":
        if any(w in norm for w in ("mission", "surveille", "recurrent", "récurrent")):
            steps.append(_step("mission_create", {"goal": topic}, sid="s1"))
        else:
            steps.append(_step("taskflow", {"task": topic}, sid="s1",
                               fallback=[{"tool": "deep_research", "args": {"topic": topic}}]))

    # ---------------------------------------------------------------- système
    elif category == "systeme":
        app = _app_name(text)
        if any(w in norm for w in ("modele", "modèle", "modeles", "modèles", "gguf")) and not any(
                w in norm for w in ("source", "sources", "recherche", "resume", "actualite")):
            if any(w in norm for w in ("charge", "charger", "load")):
                model = ""
                m = re.search(r"(?:modele|modèle|model)\s+(.+)$", text, re.I)
                steps.append(_step("model_load", {"model": m.group(1).strip() if m else ""},
                                   sid="s1", needs_input=not bool(m)))
            else:
                steps.append(_step("app_models", {}, sid="s1"))
        elif any(w in norm for w in ("arrete", "arrête", "arreter", "arrêter", "stoppe", "stop")):
            if "aider" in norm:
                steps.append(_step("aider_stop", {}, sid="s1"))
            else:
                steps.append(_step("app_stop", {"name": app}, sid="s1", needs_input=not bool(app)))
        elif any(w in norm for w in ("demarre", "démarre", "demarrer", "démarrer", "start")):
            steps.append(_step("app_start", {"name": app}, sid="s1", needs_input=not bool(app)))
        elif any(w in norm for w in ("log", "logs", "journal")):
            steps.append(_step("app_logs", {}, sid="s1"))
        elif any(w in norm for w in ("quota", "carburant", "budget", "consommation")):
            steps.append(_step("capacity_status", {}, sid="s1"))
        elif any(w in norm for w in ("cle", "clé", "cles", "clés", "api key", "keys")):
            steps.append(_step("keys_status", {}, sid="s1"))
        elif any(w in norm for w in ("liste des app", "quelles app", "applications", "app list")):
            steps.append(_step("app_list", {}, sid="s1"))
        else:
            chosen = _pick(ranked, ["app_status", "system_info", "service_status",
                                    "freellm_status", "memory_recent", "audit_list"])
            steps.append(_step(chosen or "app_status", {}, sid="s1"))

    # ------------------------------------------------------------- connecteurs
    elif category == "connecteurs":
        steps.append(_step("connector_list", {}, sid="s1"))

    # ---------------------------------------------------------------- business
    # Mandat, missions, propositions, encaissements et blog : uniquement des
    # outils réels. Un article est d'abord rédigé, puis enregistré sur le blog
    # de l'utilisateur (brouillon par défaut ; `publish` exige une décision
    # humaine, que l'outil vérifie lui-même).
    elif category == "business":
        wants_blog = any(w in norm for w in ("blog", "wordpress", "ghost",
                                             "article de blog"))
        publish = (not (contract.get("policy") or {}).get("no_publish")
                   and any(w in norm for w in ("publie", "publier", "publication", "publish")))
        url_match = re.search(r"https?://[^\s\"'<>]+", text)
        if wants_blog:
            steps.append(_step("document_write",
                               {"topic": topic, "language": language}, sid="s1",
                               timeout=420.0))
            steps.append(_step("blog_post",
                               {"title": topic[:120],
                                "content": "$steps.s1.output",
                                "status": "publish" if publish else "draft"},
                               sid="s2", depends_on=["s1"], timeout=180.0))
        elif url_match:
            steps.append(_step("opportunity_scan",
                               {"url": url_match.group(0), "limit": 25}, sid="s1",
                               timeout=300.0))
            steps.append(_step("opportunity_list", {}, sid="s2",
                               depends_on=["s1"], timeout=60.0))
        else:
            # Sans page source ni mandat connu, le seul pas honnête est l'état
            # réel : il dit ce qui manque (mandat, profil, source de missions).
            steps.append(_step("revenue_status", {}, sid="s1", timeout=60.0))

    # ------------------------------------------------------- repli intelligent
    if not steps:
        best = ranked[0]["capability"] if ranked else ""
        cap = REGISTRY.get(best) if best else None
        if cap is not None and (intent.get("confidence") or 0) >= 0.30:
            steps.append(_step(best, _generic_args(cap, topic, f0, files, text), sid="s1"))
        else:
            steps.append(_step("memory_search", {"query": topic, "limit": 6}, sid="s1"))

    # --------------------------------------------------- compositions croisées
    # « cherche … puis fais un PDF » : la recherche existe, on ajoute l'export.
    wants_pdf = "pdf" in contract.get("requested_outputs", []) and intent["category"] != "documents"
    if wants_pdf and not any(s["tool"] in ("pdf_export", "pdf_merge") for s in steps):
        doc_id = f"s{len(steps) + 1}"
        steps.append(_step("document_write",
                           {"topic": text, "language": language,
                            "source": "$steps.s1.output"}, sid=doc_id,
                           depends_on=["s1"], timeout=300.0))
        steps.append(_step("pdf_export",
                           {"file": f"{_slug(text)}.pdf", "title": text[:120],
                            "content": f"$steps.{doc_id}.output"},
                           sid=f"s{len(steps) + 1}", depends_on=[doc_id], timeout=300.0))
    # « … et fais une vidéo » avec recherche/code.
    wants_video = "video" in contract.get("requested_outputs", []) and intent["category"] not in ("video", "audio")
    if wants_video and not any(str(s["tool"]).startswith("video_") for s in steps):
        n = len(steps) + 1
        steps.append(_step("video_faceless", {"script": "$steps.s1.output"}, sid=f"s{n}",
                           depends_on=["s1"]))
        steps.append(_step("video_render", {"project": f"$steps.s{n}.project"}, sid=f"s{n + 1}",
                           depends_on=[f"s{n}"]))
    return steps


def _needs_query(cap: Optional[Capability]) -> bool:
    if cap is None:
        return False
    props = (cap.schema or {}).get("properties") or {}
    return any(k in props for k in ("query", "topic", "q", "request", "message", "task", "prompt"))


# --------------------------------------------------------------------------
# Point d'entrée
# --------------------------------------------------------------------------

_SMALLTALK = {
    "bonjour", "salut", "bonsoir", "coucou", "hello", "hi", "hey",
    "comment vas tu", "comment allez vous", "how are you", "qui es tu",
    "who are you", "tu es qui", "what can you do", "que sais tu faire",
    "aide", "help",
}


def _is_smalltalk(text: str) -> bool:
    norm = " ".join(normalize(text).split())
    if not norm:
        return True
    return norm in _SMALLTALK or set(norm.split()) <= {"bonjour", "salut", "bonsoir",
                                                       "coucou", "hello", "hi", "hey"}


def _smalltalk_reply(text: str) -> str:
    lang = detect_language(text)
    if lang == "en":
        return ("Hello. I am the orchestrator: I can search, read documents, edit PDFs, "
                "produce videos, write code and run real workflows. What do you need?")
    if lang == "ar":
        return ("مرحباً. أنا المنسّق: أبحث، أقرأ المستندات، أعدّل PDF، أنتج فيديو، "
                "أكتب كوداً وأنفّذ مهام حقيقية. ما الذي تحتاجه؟")
    return ("Bonjour. Je suis le chef d'orchestre : je peux chercher, lire des documents, "
            "modifier des PDF, produire des vidéos, écrire du code et exécuter de vrais "
            "workflows. Que souhaitez-vous faire ?")


def _is_underspecified(message: str) -> bool:
    """Vrai si la demande ne dit NI quoi produire NI sur quoi.

    Mesuré le 2026-12-03 (banc S6) : « Fais quelque chose » était classé
    `systeme/create` avec confiance 0,83 et composait une chaîne d'outils au
    hasard. Une demande sans objet doit produire UNE question, pas une action.
    """
    norm = normalize(message)
    if not norm:
        return True
    words = [w for w in norm.split() if w]
    generic = (
        "fais quelque chose", "fait quelque chose", "fais un truc", "fais kekchose",
        "occupe toi", "debrouille toi", "aide moi", "aidez moi", "je sais pas",
        "do something", "do anything",
        "help me", "anything", "whatever", "افعل شيئا", "ساعدني",
    )
    if any(g in norm for g in generic):
        return True
    # Deux mots ou moins sans nom d'objet : « fais », « ok », « vas-y ».
    if len(words) <= 2 and not any(ch.isdigit() for ch in norm):
        verbs = {"fais", "fait", "vas", "go", "ok", "oui", "non", "aide", "help",
                 "continue", "avance", "propose"}
        return all(w in verbs for w in words)
    return False


def plan(message: str, files: Optional[Sequence[str]] = None,
         options: Optional[Dict[str, Any]] = None,
         registry: Optional[CapabilityRegistry] = None) -> Dict[str, Any]:
    """Shared entry point: bind a plan to actual user instructions before execution."""
    context = request_contract.resolve_request(str(message or "").strip(), list(files or []), options)
    contract = request_contract.understand(context)
    resolved_options = dict(options or {}, _request_contract=contract)
    result = _plan(context["effective_request"], context["files"], resolved_options, registry)
    result["request_context"] = context
    result["understanding"] = contract
    if resolved_options.get("brain_brief"):
        result["brain_brief"] = resolved_options.get("brain_brief")
    if resolved_options.get("brain_preflight"):
        result["brain_preflight"] = resolved_options.get("brain_preflight")
    selection = []
    selected_registry = registry or REGISTRY
    policy = contract.get("policy") or {}
    for step in result.get("steps") or []:
        cap = selected_registry.get(step["tool"])
        if cap is None:
            continue
        violation = request_contract.policy_violation(cap.id, step.get("args") or {}, policy, cap.risk)
        allowed_fallbacks = []
        for fallback in step.get("fallback") or []:
            alternative = selected_registry.get(fallback.get("tool") or "")
            if (alternative is not None and alternative.configured
                    and not request_contract.policy_violation(alternative.id, fallback.get("args") or {}, policy, alternative.risk)):
                allowed_fallbacks.append(fallback)
        step["fallback"] = allowed_fallbacks
        if not cap.configured and not violation:
            usable = next((fb for fb in allowed_fallbacks if not any(
                (fb.get("args") or {}).get(key) in (None, "", [], {})
                for key in (selected_registry.get(fb["tool"]).schema or {}).get("required", []))), None)
            if usable:
                original_tool = cap.id
                step["tool"], step["args"] = usable["tool"], dict(usable.get("args") or {})
                step["fallback"] = [fb for fb in allowed_fallbacks if fb is not usable]
                cap = selected_registry.get(step["tool"])
                selection.append({"step": step["id"], "tool": cap.id,
                                  "replaces": original_tool, "reason": "configuration absente ; repli déclaré disponible"})
            else:
                violation = f"L'outil {cap.id} nécessite une configuration absente : {', '.join(cap.requires_env)}."
        if violation:
            result.update(ok=False, status="blocked", error=violation, question="", steps=[])
            selection.append({"step": step["id"], "tool": cap.id, "status": "blocked", "reason": violation})
            break
        selection.append({"step": step["id"], "tool": cap.id, "configured": cap.configured,
                          "provider_status": selected_registry.health(cap.provider) if cap.provider else "unknown",
                          "depends_on": list(step.get("depends_on") or [])})
    result["selection"] = selection
    if result.get("steps"):
        result["missing"] = _missing_required(result["steps"], selected_registry)
    if result.get("ok") and (result.get("dropped") or not (result.get("question") and not result.get("steps"))):
        errors = request_contract.validate_plan(result)
        if errors:
            result.update(steps=[], contract_errors=errors, needs_clarification=True,
                          question=" ".join(errors), summary="plan incompatible avec la demande")
    return result


def _plan(message: str, files: Optional[Sequence[str]] = None,
          options: Optional[Dict[str, Any]] = None,
          registry: Optional[CapabilityRegistry] = None) -> Dict[str, Any]:
    """Plan complet et exécutable. Ne lève pas pour une ambiguïté : question."""
    message = str(message or "").strip()
    if not message and not files:
        return {"ok": False, "error": "demande vide", "steps": [], "question": ""}
    if not files and _is_smalltalk(message):
        lang = detect_language(message)
        return {
            "ok": True, "request": message,
            "intent": {"category": "conversation", "output_kind": "réponse",
                       "action": "answer", "language": lang, "confidence": 0.9},
            "categories": [], "candidates": [], "steps": [], "question": "",
            "reply": _smalltalk_reply(message), "missing": [], "dropped": [],
            "parallel": [], "summary": "conversation",
        }
    intent = detect_intent(message, files, options)
    contract = intent.get("contract") or {}
    if contract.get("creation_refused"):
        return {"ok": True, "request": message, "intent": intent, "steps": [],
                "question": "La création est exclue de votre demande. Quelle action souhaitez-vous effectuer ?",
                "missing": [], "candidates": [], "needs_clarification": True}
    if contract.get("explanation") and not files:
        return {"ok": True, "request": message, "intent": dict(intent, category="conversation",
                output_kind="texte", action="answer"), "steps": [], "question": "",
                "missing": [], "candidates": [], "direct_answer": True, "summary": "explication demandée"}
    if files and contract.get("deliverable") in ("analysis", "pdf", "book"):
        unsupported = [Path(path).name for path in files if Path(path).suffix.lower() not in _TEXT_INPUTS | {".pdf"}]
        if unsupported or len(files) > 20:
            reason = ("Ces fichiers n'ont pas de lecteur adapté dans ce parcours : " + ", ".join(unsupported)
                      + ". Joignez une version PDF ou texte pour préserver leur contenu."
                      if unsupported else "La demande contient plus de 20 fichiers : répartissez-les en plusieurs lots.")
            return {"ok": False, "status": "blocked", "request": message, "intent": intent,
                    "steps": [], "question": "", "error": reason, "missing": [], "candidates": []}
    if contract.get("deliverable") == "video" and not contract.get("subject") and not files:
        return {"ok": True, "request": message, "intent": intent, "steps": [],
                "question": "Quel sujet doit traiter la vidéo ?", "missing": [], "candidates": [],
                "needs_clarification": True, "summary": "sujet vidéo à préciser"}
    if contract.get("deliverable") == "book":
        if not contract.get("subject") and not files:
            return {"ok": True, "request": message, "intent": intent, "steps": [],
                    "question": "Quel sujet ou quelle histoire doit traiter le livre ?", "missing": [],
                    "candidates": [], "needs_clarification": True, "summary": "sujet du livre à préciser"}
        constraints = contract.get("constraints") or {}
        if not 1 <= constraints.get("chapters", 6) <= 20 or not 200 <= constraints.get("words_per_chapter", 700) <= 2500:
            return {"ok": False, "status": "blocked", "request": message, "intent": intent, "steps": [],
                    "question": "", "missing": [], "candidates": [],
                    "error": "Le générateur accepte 1 à 20 chapitres, avec une cible de 200 à 2500 mots par chapitre."}
    # Une actualité fraîche est une recherche web, pas un état système ni une
    # réponse de mémoire. On corrige la catégorie AVANT de composer.
    if not files and not contract.get("deliverable") and not _video_creation(message) and _has_news_task(normalize(message)):
        intent = dict(intent, category="recherche", output_kind="recherche",
                      action="search")
    if not files and not contract.get("deliverable") and _is_underspecified(message):
        # Une seule question précise, avec des choix concrets. Aucun outil
        # n'est exécuté sur une demande vide de sens (banc S6).
        return {
            "ok": True, "request": message,
            "intent": {k: intent[k] for k in ("category", "output_kind", "action",
                                              "language", "confidence")},
            "categories": intent["categories"], "candidates": intent["ranked"][:5],
            "steps": [], "question": (
                "Que voulez-vous produire exactement ? Par exemple : un document PDF, "
                "une recherche sourcée, une vidéo, du code, un article de blog, ou "
                "l'état du système."),
            "needs_clarification": True, "missing": [], "dropped": [],
            "parallel": [], "summary": "clarification (demande sans objet)",
        }
    steps: List[Dict[str, Any]]
    preselection: Dict[str, Any] = {}
    _definition = bool(not files and _is_definition_question(normalize(message)))
    if _definition and _demande_texte_nue(message, files, intent):
        # « C'est quoi un PDF ? » : explication, pas une opération sur un PDF.
        return {
            "ok": True, "request": message,
            "intent": {k: intent[k] for k in ("category", "output_kind", "action",
                                              "language", "confidence")},
            "categories": intent["categories"], "candidates": intent["ranked"][:5],
            "steps": [], "question": "", "missing": [], "dropped": [],
            "parallel": [], "direct_answer": True,
            "preselection": {"ok": False, "error": "question de définition"},
            "summary": "reponse directe (definition, aucun outil)",
        }
    if not files and not contract.get("deliverable") and _demande_texte_nue(message, files, intent):
        picked, preselection = _preselect_action_detail(message)
        if not picked:
            # Du texte demande sans artefact ni fichier se repond sans outil : ni
            # code_agent, ni PDF, ni question sur « quel fichier ».
            return {
                "ok": True, "request": message,
                "intent": {k: intent[k] for k in ("category", "output_kind", "action",
                                                  "language", "confidence")},
                "categories": intent["categories"], "candidates": intent["ranked"][:5],
                "steps": [], "question": "", "missing": [], "dropped": [],
                "parallel": [], "direct_answer": True, "preselection": preselection,
                "summary": "reponse directe (texte sans artefact ni fichier)",
            }
        # Le catalogue dit qu'une capacité réelle correspond : on la propose
        # (arguments dérivés de la demande, jamais inventés) au lieu de
        # répondre à l'aveugle. La validation ci-dessous peut encore demander
        # le fichier ou le contenu manquant.
        steps = [_step(picked["tool"], dict(picked["args"]),
                       sid="preselect")]
    else:
        steps = compose(message, intent, files, options)
        # Bloc 3 : quand le composeur par mots-clés ne produit qu'UNE étape et
        # que l'index FTS5+embeddings place un autre outil nettement devant
        # (score mesuré >= 0,65 et hors du top 3 courant), c'est l'index qui
        # décide. Les chaînes multi-étapes restent inchangées : aucune
        # régression sur les parcours déjà vérifiés.
        if not contract.get("deliverable") and len(steps) == 1 and steps[0].get("tool") not in (
                "video_make", "video_produce", "video_pipeline", "video_montage", "video_revise"):
            picked, preselection = _preselect_action_detail(message)
            current = str(steps[0].get("tool") or "")
            current_score = next((float((r or {}).get("score") or 0.0)
                                  for r in (preselection.get("top") or [])
                                  if str((r or {}).get("name")) == current), 0.0)
            picked_score = float((picked or {}).get("score") or 0.0)
            # Il faut un écart net (2x) : un doute de classement ne doit pas
            # remplacer un routage par mots-clés qui fonctionne déjà.
            if (picked and picked["tool"] != current
                    and picked_score >= 0.65 and picked_score >= 2 * max(current_score, 0.05)):
                steps = [_step(picked["tool"], dict(picked.get("args") or {}),
                               sid="preselect")]
    custom_question = ""
    norm0 = normalize(message)
    if (not files and intent["category"] == "images"
            and not any(w in norm0 for w in ("stock", "banque d image", "illustration"))
            and intent["action"] in ("create", "generate", "edit")):
        steps = []
        custom_question = ("Aucun générateur d'images n'est installé sur ce système. "
                           "Je peux chercher des images libres de droits (stock), analyser "
                           "une image existante ou produire une vidéo. Que préférez-vous ?")
    # Validation stricte contre le registre : jamais d'outil inventé.
    valid: List[Dict[str, Any]] = []
    dropped: List[str] = []
    removed_ids: Dict[str, str] = {}
    for step in steps:
        if _has(registry or REGISTRY, step["tool"]):
            valid.append(step)
        else:
            dropped.append(step["tool"])
            removed_ids[step["id"]] = "missing_" + step["id"]
    steps = valid
    if not steps and not custom_question and dropped:
        custom_question = "Les capacités nécessaires ne sont pas branchées : " + ", ".join(dropped) + "."
    # Numérotation stable et dépendances cohérentes.
    id_map: Dict[str, str] = dict(removed_ids)
    for i, step in enumerate(steps, 1):
        id_map[step["id"]] = f"s{i}"
    for i, step in enumerate(steps, 1):
        step["id"] = f"s{i}"
        step["depends_on"] = [id_map.get(d, d) for d in step["depends_on"]]
        step["args"] = request_contract.remap_references(step["args"], id_map)
        step["fallback"] = request_contract.remap_references(step["fallback"], id_map)
        for fb in step["fallback"]:
            if not _has(registry or REGISTRY, fb.get("tool")):
                fb["tool"] = ""
        step["fallback"] = [fb for fb in step["fallback"] if fb.get("tool")]

    question = custom_question
    ambiguous = not custom_question and intent["confidence"] < 0.30 and intent["category"] == "autre"
    if ambiguous and not any(s["needs_input"] for s in steps):
        question = ("Voulez-vous une réponse texte, un document (PDF), une recherche "
                    "sourcée, du code ou une vidéo ?")
    missing = _missing_required(steps, registry or REGISTRY)
    if missing and not question:
        question = _question_for(missing[0])
    if not question:
        for step in steps:
            if step.get("question"):
                question = step["question"]
                break

    return {
        "ok": True,
        "request": message,
        "intent": {k: intent[k] for k in ("category", "output_kind", "action", "language", "confidence")},
        "categories": intent["categories"],
        "candidates": intent["ranked"][:10],
        "steps": steps,
        "question": question,
        "missing": missing,
        "dropped": dropped,
        "parallel": _parallel_groups(steps),
        "preselection": preselection,
        "summary": _summary(steps, intent),
    }


def _missing_required(steps: Sequence[Dict[str, Any]],
                      registry: CapabilityRegistry) -> List[Dict[str, Any]]:
    out = []
    for step in steps:
        cap = registry.get(step.get("tool") or "")
        if not cap:
            continue
        required = (cap.schema or {}).get("required") or []
        for key in required:
            value = (step.get("args") or {}).get(key)
            if value in (None, "", [], {}):
                out.append({"step": step["id"], "tool": step["tool"], "argument": key,
                            "hint": ((cap.schema.get("properties") or {}).get(key) or {}).get("description", "")})
    return out


def _question_for(miss: Dict[str, Any]) -> str:
    label = {
        "file": "Quel fichier dois-je utiliser (chemin dans shared/) ?",
        "files": "Quels fichiers dois-je utiliser ?",
        "content": "Quel contenu dois-je écrire ?",
        "text": "Quel texte dois-je utiliser ?",
        "script": "Quel script pour la vidéo ?",
        "query": "Quelle recherche exactement ?",
        "values": "Quelles valeurs dois-je saisir dans le formulaire (champ = valeur) ?",
        "password": "Quel mot de passe dois-je utiliser pour ce PDF ?",
        "pages": "Quelles pages (numéros, ex. 1-3) ?",
        "origin": "Quel point de départ ?",
        "destination": "Quelle destination ?",
        "address": "Quelle adresse ou quel lieu ?",
        "date": "Quelle date et heure (AAAA-MM-JJ ou AAAA-MM-JJTHH:MM) ?",
        "post_id": "Quel identifiant de post ?",
    }.get(miss.get("argument"), f"Précisez « {miss.get('argument')} » pour {miss.get('tool')}.")
    return label


def _parallel_groups(steps: Sequence[Dict[str, Any]]) -> List[List[str]]:
    groups: Dict[int, List[str]] = {}
    for step in steps:
        groups.setdefault(int(step.get("parallel_group") or 0), []).append(step["id"])
    return [ids for _, ids in sorted(groups.items()) if len(ids) > 1]


def _summary(steps: Sequence[Dict[str, Any]], intent: Dict[str, Any]) -> str:
    chain = " -> ".join(s["tool"] for s in steps)
    return f"{intent['category']} ({intent['output_kind']}) : {chain}"
