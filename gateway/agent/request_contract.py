"""Grounded request parsing shared by planning and execution. No model or I/O.

Only user messages supply instructions. Clarification questions and conversation
history are never spliced into the request. Unknown details remain unspecified.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any
from gateway.agent.video_evidence import requested_seconds


def _norm(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower())
                   if not unicodedata.combining(c)).replace("’", "'")


_VERB = (r"cree(?:r)?|genere(?:r)?|fais|faire|produis|produire|realise(?:r)?|"
         r"redige(?:r)?|ecris|exporte(?:r)?|make|create|generate|produce|write|"
         r"je veux|je voudrais|j'aimerais|i want|i need|انشئ|أنشئ")
_BOOK = r"livres?|e[- ]?books?|romans?|books?|novels?|كتاب"
_OUTPUT = rf"videos?|clips?|reels?|shorts?|films?|pdf|images?|illustrations?|فيديو|{_BOOK}"
_CREATE = re.compile(
    rf"\b(?:{_VERB})\s+(?:(?!\b(?:sur|about|on|comment|how)\b)[\w ':-]){{0,55}}?"
    rf"(?P<output>\b(?:{_OUTPUT})\b)", re.I)
_EXPLAIN = re.compile(
    r"^(?:(?:s'il te plait|svp|please)\s*[, :]?\s*)?"
    r"(?:(?:peux[- ]tu|pourrais[- ]tu|can you|could you)\s+)?"
    r"(?:(?:m[' ]|me\s+))?"
    r"(?:explique(?:r|[- ]moi)?|explain|dire comment|tell me how|comment\b|how\b|c'est quoi\b|"
    r"qu'est[- ]ce\b|what is\b|a quoi sert\b|اشرح\b)", re.I)
_NEW = re.compile(
    rf"^(?:(?:s'il te plait|svp|please|peux[- ]tu|pourrais[- ]tu|can you)\s*[, :]?\s*)?"
    rf"(?:(?:je veux|je voudrais|j'aimerais|i want|i need)\s+(?:que tu\s+)?)?"
    rf"(?:{_VERB}|cherche|recherche|trouve|analyse|resume|compare|corrige|"
    rf"supprime|demarre|arrete|search|find|summarize|fix|delete)\b", re.I)


def instruction_text(text: str) -> str:
    """Keep code samples and URLs from masquerading as requested operations."""
    text = re.sub(r"```[\s\S]*?```", " ", str(text or ""))
    return re.sub(r"https?://[^\s<>]+", " ", text)


def request_policy(text: str) -> dict:
    """Explicit user restrictions only; never infer permissions from a topic."""
    norm = _norm(instruction_text(text))
    return {
        "no_tests": bool(re.search(
            r"\b(?:sans\s+(?:faire\s+|lancer\s+|executer\s+)?(?:de\s+)?tests?|"
            r"pas\s+(?:de\s+|les\s+)?tests?|ne\s+(?:fais|lance|execute)\s+pas\s+(?:de\s+|les\s+)?tests?|"
            r"(?:do not|don't|never)\s+(?:run\s+)?tests?|skip\s+(?:the\s+)?tests?)\b", norm)),
        "no_publish": bool(re.search(
            r"\b(?:sans\s+publi\w*|ne\s+publi\w*\s+pas|pas\s+de\s+publication|"
            r"brouillon\s+(?:uniquement|seulement)|draft\s+only|(?:do not|don't|never)\s+publish)\b", norm)),
        "no_web": bool(re.search(
            r"\b(?:sans\s+(?:internet|web|recherche\s+(?:web|en ligne))|"
            r"(?:uniquement|seulement)\s+(?:les\s+|ces\s+)?(?:documents?|fichiers?)\s+(?:joints?|fournis?)|"
            r"(?:do not|don't)\s+(?:browse|search\s+(?:the\s+)?web)|offline\s+only)\b", norm)),
        "read_only": bool(re.search(
            r"\b(?:lecture\s+seule|read[- ]only|diagnostic\s+(?:uniquement|seulement)|"
            r"sans\s+(?:modifier|changer|ecrire)|ne\s+modifie\s+(?:rien|pas)|"
            r"(?:do not|don't)\s+(?:modify|edit|change|write))\b", norm)),
        "no_execution": bool(re.search(
            r"\b(?:n[' ]execute\s+rien|sans\s+(?:rien\s+)?executer|"
            r"(?:do not|don't)\s+execute\s+anything|plan\s+only|plan\s+uniquement)\b", norm)),
    }


def negated_at(text: str, start: int, end: int) -> bool:
    """Negation attached to an action, without dropping the original request."""
    before = _norm(text[max(0, start - 40):start])
    after = _norm(text[end:end + 22])
    return bool(re.search(r"\b(?:sans|ne|n'|pas|not|never|don't|do not|evite\s+de)\s*$", before)
                or re.match(r"\s+(?:pas|jamais|rien)\b", after))


def requested_outputs(text: str) -> list[str]:
    norm = _norm(instruction_text(text))
    found = [match.group("output") for match in _creation(norm)]
    if found:
        # A coordinated deliverable is an instruction; a format named only as
        # the subject ("une vidéo sur les PDF") is not an extra deliverable.
        found.extend(m.group("output") for m in re.finditer(
            rf"\b(?:et|puis|ainsi que|and|then)\s+(?:un|une|le|la|a|an)\s+"
            rf"(?P<output>{_OUTPUT})\b", norm))
    def kind(value):
        return ("book" if re.fullmatch(_BOOK, value) else "pdf" if value == "pdf"
                else "image" if value.startswith(("image", "illustration")) else "video")
    return list(dict.fromkeys(kind(value) for value in found))


def _creation(text: str):
    for match in _CREATE.finditer(text):
        if negated_at(text, match.start(), match.end()):
            continue
        if re.search(r"\b(?:pas|not|never)\b", match[0]):
            continue
        yield match


def is_new_request(message: str) -> bool:
    text = _norm(message.strip())
    # Pronouns explicitly continue the pending request.
    if re.search(r"^(?:fais|cree|mets|make|create)[- ]+(?:la|le|les|it|them)\b", text):
        return False
    return bool(_NEW.search(text) or _EXPLAIN.search(text))


def refers_to_document(message: str) -> bool:
    text = _norm(message)
    # A new explicit deliverable never inherits an unrelated chat attachment.
    if any(_creation(text)) or _EXPLAIN.search(text):
        return False
    return bool(re.search(r"\b(?:ce|cet|cette|du|le|les)\s+(?:document|fichier|pdf|produits?|references?)\b|"
                          r"\b(?:ignore|seulement|uniquement|plutot|detaille|extrais|reprends|raccourcis)\b", text))


def resolve_request(message: str, files: list[str], options: dict | None) -> dict:
    """Keep exact messages and attachment provenance across clarification turns."""
    context = (options or {}).get("clarification")
    source = message
    original = message
    replies: list[str] = []
    inherited = False
    if isinstance(context, dict) and not is_new_request(message):
        previous = context.get("request")
        if isinstance(previous, str) and previous.strip():
            original = previous.strip()
            prior_replies = context.get("replies")
            replies = [s for s in prior_replies if isinstance(s, str) and s.strip()] if isinstance(prior_replies, list) else []
            if message:
                replies.append(message)
            previous_files = context.get("files")
            if isinstance(previous_files, list):
                files = list(dict.fromkeys(
                    [f for f in previous_files if isinstance(f, str)] + files))
            inherited = True
    effective = original
    for reply in replies:
        effective += "\n\nPrécision de l’utilisateur :\n" + reply
    return {"request": original, "replies": replies, "source_message": source,
            "effective_request": effective, "files": files,
            "clarification_applied": inherited}


def _subject(text: str, start: int) -> str:
    tail = text[start:]
    match = re.search(
        r"(?:\b(?:sur|about|on)\s+(?!(?:YouTube|TikTok|Instagram)\b)|"
        r"\b(?:à propos de|au sujet de|qui explique|qui présente|qui raconte)\s+|:\s*)(.+)",
        tail, re.I | re.S)
    if not match:
        return ""
    subject = re.split(
        r"(?:\s*,\s*|\s+)(?:(?:avec|sans|with|without)\s+"
        r"(?:musique|voix|narration|stock|sous[- ]titres|music|voice|captions)|"
        r"(?:en|in)\s+(?:français|anglais|arabe|french|english|arabic)|"
        r"(?:d['’]une|de\s+\d+)\s+(?:minutes?|secondes?))\b",
        match.group(1), maxsplit=1, flags=re.I,
    )[0]
    subject = re.split(
        rf"\s*[,;]?\s+\b(?:et|puis|and|then)\s+(?:un|une|a|an)\s+(?:{_OUTPUT})\b",
        subject, maxsplit=1, flags=re.I)[0]
    return subject.strip(" \r\n.,:;?!")


def _constraint_reply(text: str) -> bool:
    return bool(re.fullmatch(
        r"(?:(?:en|in)\s+\w+|oui|non|yes|no|\d+(?:[.,]\d+)?\s*(?:s|sec|secondes?|seconds?|min|minutes?)|"
        r"verticale?|horizontale?|portrait|paysage|landscape|16\s*:\s*9|9\s*:\s*16|"
        r"(?:avec|sans|with|without)\s+(?:voix|musique|sous[- ]titres|voice|music|captions))",
        _norm(text).strip(" .,!")))


def understand(context: dict) -> dict:
    original = context["request"]
    text = context["effective_request"]
    norm = _norm(instruction_text(text))
    policy = request_policy(text)
    explanation = bool(_EXPLAIN.search(_norm(original)))
    # A second explicit instruction is still actionable.
    if explanation and re.search(rf"\b(?:puis|ensuite|then|et|and)\s+(?:{_VERB})\b", norm):
        explanation = False
    instruction = instruction_text(original)
    matches = list(_creation(_norm(instruction))) if not explanation else []
    match = matches[0] if matches else None
    if not match and not explanation:
        for reply in reversed(context["replies"]):
            match = next(_creation(_norm(reply)), None) or re.match(
                rf"^(?:un|une|a|an)\s+(?P<output>{_OUTPUT})\b", _norm(reply))
            if match:
                instruction = reply
                break
    deliverable = ""
    subject = ""
    if match:
        output = match.group("output")
        deliverable = ("book" if re.fullmatch(_BOOK, output) else "pdf" if output == "pdf" else "image" if output.startswith(
            ("image", "illustration")) else "video")
        # NFKD indices differ for accents: locate the output in the original.
        raw_output = re.search(rf"\b(?:vidéos?|{_OUTPUT})\b", instruction[match.start():], re.I)
        if raw_output:
            subject = _subject(instruction, match.start() + raw_output.end())
            if deliverable == "book" and not subject:
                tail = instruction[match.start() + raw_output.end():].strip(" .,:;!?")
                # A genre/title can specify the subject without using « sur ».
                tail = re.sub(r"\b(?:de\s+)?\d+\s+(?:chapitres?|chapters?)\b", "", tail, flags=re.I)
                tail = re.sub(r"\b(?:en|in)\s+(?:pdf|markdown|txt|français|anglais|arabe|french|english|arabic)\b", "", tail, flags=re.I)
                tail = re.sub(r"^(?:de|d['’]|about|on)\s*", "", tail, flags=re.I).strip(" .,;:!?")
                if tail:
                    subject = tail
        if not subject:
            for reply in context["replies"]:
                if not _constraint_reply(reply):
                    subject = re.sub(r"^(?:sur|about|on)\s+", "", reply, flags=re.I).strip()
                    break
        for reply in context["replies"]:
            correction = re.match(r"^(?:plutôt|plutot|finalement|sujet\s*:|instead|rather)\s*(?:sur\s+|about\s+)?(.+)$",
                                  reply.strip(), re.I)
            if correction and not _constraint_reply(correction[1]):
                subject = correction[1].strip(" .,!?")
    language = ""
    langs = {"francais": "fr", "french": "fr", "anglais": "en", "english": "en",
             "arabe": "ar", "arabic": "ar", "fr": "fr", "en": "en", "ar": "ar"}
    matches = [m[1] for m in re.finditer(r"\b(?:en|in|langue|language)\s*[:=]?\s*"
                r"(francais|anglais|arabe|french|english|arabic|fr|en|ar)\b", norm)
               if not negated_at(norm, m.start(), m.end())]
    if matches:
        language = langs[matches[-1]]
    editing = any(not negated_at(norm, m.start(), m.end()) for m in re.finditer(
        r"\b(?:corrige|modifie|remplace|supprime|repare|ameliore|amliore|refactorise|fix|edit|modify|rewrite)\b", norm))
    if not deliverable and not editing and (
            context["files"] or re.search(r"\b(?:document|pdf|fichier)\s+(?:joint|fourni)\b", norm)):
        if explanation or re.search(r"\b(?:analyse|analyze|compare|explain|explique|synthese|summary|summarize|resume|extrais|extrait|extract|produits?|references?)\b", norm):
            deliverable = "analysis"
    constraints = {}
    if deliverable == "book":
        chapter_count = re.findall(r"\b(\d+)\s+(?:chapitres?|chapters?)\b", norm)
        if chapter_count:
            constraints["chapters"] = int(chapter_count[-1])
        chapter_words = re.findall(r"\b(\d+)\s+(?:mots?|words?)\s+(?:par|per)\s+(?:chapitre|chapter)\b", norm)
        if chapter_words:
            constraints["words_per_chapter"] = int(chapter_words[-1])
        export = re.findall(r"\b(?:en|in|format|export(?:e|er)?(?:\s+en)?)\s+(pdf|markdown|txt|texte)\b", norm)
        if export:
            constraints["format"] = "txt" if export[-1] == "texte" else export[-1]
    if deliverable == "video":
        for user_text in [original, *context["replies"]]:
            normalized = _norm(user_text)
            seconds = requested_seconds(user_text)
            if seconds is not None:
                constraints["target_seconds"] = seconds
            for orientation in re.finditer(r"\b(horizontal(?:e)?|landscape|paysage|16\s*[: ]\s*9|"
                                           r"vertical(?:e)?|portrait|9\s*[: ]\s*16|shorts?|reels?|tiktok)\b", normalized):
                if not negated_at(normalized, orientation.start(), orientation.end()):
                    constraints["aspect"] = "16:9" if re.match(r"horizontal|landscape|paysage|16", orientation[1]) else "9:16"
            for key, words in (("use_voice", "voix|narration|voice"), ("use_music", "musique|music"),
                               ("use_captions", "sous[- ]titres|captions|subtitles")):
                for flag in re.finditer(rf"\b(sans|pas de|no|without|avec|with)\s+(?:{words})\b", normalized):
                    constraints[key] = flag[1] in ("avec", "with")
            if re.search(r"\b(?:muette?|silencieuse?|sans (?:son|audio)|no audio)\b", normalized):
                constraints.update(use_voice=False, use_music=False)
    return {"version": 2, "original_request": original,
            "clarifications": context["replies"], "request": text,
            "deliverable": deliverable, "subject": subject,
            "constraints": constraints,
            "policy": policy,
            "requested_outputs": requested_outputs(text) if not explanation else [],
            "source_files": list(context["files"]),
            "language": language, "explanation": explanation,
            "creation_refused": (not match and not deliverable and not editing
                and bool(_CREATE.search(_norm(original))) and not explanation
                and not re.search(r"\b(?:analyse|resume|explique|cherche|search|explain|summarize)\b", norm)),
            "research_requested": bool(re.search(
                r"(?:^|\b(?:puis|et|then|and)\s+)(?:recherche|cherche|research|search)\b|"
                r"\b(?:fais|faire|effectue|lance|do|conduct)\s+(?:une\s+|a\s+)?(?:recherche|research)\b", norm)),
            "scope_policy": "preserve_user_scope"}


def validate_plan(plan: dict) -> list[str]:
    """Refuse a changed deliverable or broken input chain before any tool runs."""
    contract = plan.get("understanding") or {}
    steps = plan.get("steps") or []
    errors = []
    tools = {step.get("tool") for step in steps}
    if any(step.get("tool") == "book_generate" and (step.get("args") or {}).get("format") == "pdf" for step in steps):
        tools.add("pdf_export")
    expected = contract.get("deliverable")
    acceptable = {
        "book": {"book_generate"},
        "video": {"video_make", "video_recette", "video_produce", "video_pipeline", "video_faceless",
                  "video_montage", "video_cashcow"},
        "pdf": {"pdf_export"},
        "analysis": {"report_write"},
    }
    if expected in acceptable and not tools.intersection(acceptable[expected]):
        errors.append(f"Le plan ne produit pas le livrable demandé : {expected}.")
    for output in contract.get("requested_outputs") or []:
        if output != expected and output in acceptable and not tools.intersection(acceptable[output]):
            errors.append(f"Le livrable supplémentaire demandé manque dans le plan : {output}.")
    ids = {step.get("id") for step in steps}
    if len(ids) != len(steps):
        errors.append("Les identifiants des étapes ne sont pas uniques.")
    for step in steps:
        dependencies = set(step.get("depends_on") or [])
        if step.get("id") in dependencies or not dependencies.issubset(ids):
            errors.append(f"Une étape source manque pour {step['id']}.")
        for ref in _references(step.get("args")):
            if ref not in ids or ref not in dependencies:
                errors.append(f"La source {ref} de {step['id']} n'est pas une dépendance disponible.")
        args = step.get("args") or {}
        if expected == "book" and step.get("tool") == "book_generate":
            for key, value in contract.get("constraints", {}).items():
                if args.get(key) != value:
                    errors.append(f"La contrainte du livre {key} n'est pas respectée.")
            if contract.get("language") and args.get("language") != contract["language"]:
                errors.append("La langue du livre n'est pas respectée.")
            if args.get("instructions") != contract.get("request"):
                errors.append("Le brief du livre doit conserver la demande utilisateur.")
        violation = policy_violation(str(step.get("tool") or ""), args, contract.get("policy") or {})
        if violation:
            errors.append(violation)
        for fallback in step.get("fallback") or []:
            violation = policy_violation(str(fallback.get("tool") or ""),
                                         fallback.get("args") or {}, contract.get("policy") or {})
            if violation:
                errors.append(violation)
        if expected == "video" and step.get("tool") in acceptable["video"]:
            for key, value in contract.get("constraints", {}).items():
                if args.get(key) != value:
                    errors.append(f"La contrainte {key} n'est pas respectée par le plan.")
            if contract.get("language") and args.get("language") != contract["language"]:
                errors.append("La langue demandée n'est pas respectée par le plan.")
            actual_subject = args.get("topic", args.get("script", args.get("message")))
            if contract.get("subject") and actual_subject != contract["subject"]:
                errors.append("Le sujet vidéo diffère de celui de la demande utilisateur.")
            if "brief" in args and args["brief"] != contract["request"]:
                errors.append("Le brief utilisateur a été remplacé ou mélangé avec des sources.")
    return errors


def policy_violation(tool: str, args: dict, policy: dict, risk: str = "") -> str:
    if policy.get("no_tests") and re.search(r"(?:^|_)(?:tests?|pytest|unittest|benchmark)(?:_|$)", tool):
        return f"L'outil {tool} lance des tests exclus de la demande."
    if policy.get("no_tests") and tool in {"code_run", "system_run"}:
        command = " ".join(str(args.get(key) or "") for key in ("cmd", "command", "argv"))
        if re.search(r"\b(?:pytest|unittest|vitest|jest|(?:npm|pnpm|yarn)\s+(?:run\s+)?test)\b", command, re.I):
            return "La commande lance des tests exclus de la demande."
    if policy.get("no_web") and tool in {
        "web_search", "news_search", "deep_research", "video_research", "jina_read",
        "page_extract", "browse_extract", "browse_open", "browse_task", "browse_links",
    }:
        return f"L'outil {tool} utilise le web exclu de la demande."
    if policy.get("no_publish") and (
        tool in {"social_publish_now", "social_schedule", "social_post_reschedule"}
        or args.get("publish") is True
        or (tool == "blog_post" and args.get("status") == "publish")
    ):
        return "La publication est exclue : conserver le contenu en brouillon."
    if policy.get("read_only") and risk and risk != "read":
        return f"L'outil {tool} modifie un état alors que la demande est en lecture seule."
    return ""


def _references(value: Any):
    if isinstance(value, str):
        yield from re.findall(r"\$steps\.([\w-]+)\.output", value)
    elif isinstance(value, dict):
        for child in value.values():
            yield from _references(child)
    elif isinstance(value, list):
        for child in value:
            yield from _references(child)


def remap_references(value: Any, ids: dict[str, str]) -> Any:
    if isinstance(value, str):
        return re.sub(r"\$steps\.([\w-]+)\.",
                      lambda m: "$steps." + ids.get(m[1], m[1]) + ".", value)
    if isinstance(value, dict):
        return {k: remap_references(v, ids) for k, v in value.items()}
    if isinstance(value, list):
        return [remap_references(v, ids) for v in value]
    return value
