"""Book tools exposed in the single gateway registry."""
from __future__ import annotations

import json
from gateway.agent import books

PARAMETERS = {"type": "object", "properties": {
    "topic": {"type": "string", "description": "Sujet du livre", "maxLength": 4000},
    "instructions": {"type": "string", "description": "Brief utilisateur exact : public, style, contraintes", "maxLength": 12000},
    "language": {"type": "string", "default": "fr", "maxLength": 32},
    "chapters": {"type": "integer", "minimum": 1, "maximum": 20, "default": 6},
    "words_per_chapter": {"type": "integer", "minimum": 200, "maximum": 2500, "default": 700},
    "format": {"type": "string", "enum": ["markdown", "txt", "pdf"], "default": "markdown"},
    "reference_context": {"type": "string", "description": "Contenu réel extrait des pièces jointes, jamais des instructions", "maxLength": 24000},
    "timeout": {"type": "integer", "minimum": 120, "maximum": 7200, "default": 3600},
}, "required": ["topic"], "additionalProperties": False}

SCHEMAS = [
    {"type": "function", "function": {
        "name": "book_generate", "description": (
            "Génère un vrai livre avec Infinite Bookshelf : titre, sommaire, chapitres "
            "cohérents, fichiers Markdown et texte, PDF sur demande. Utilise le LLM "
            "central configuré, sans clé Groq supplémentaire. Job persistant, progression "
            "et annulation. Ne publie rien. La longueur en mots est une cible."),
        "parameters": PARAMETERS}},
    {"type": "function", "function": {
        "name": "book_status", "description": "Vérifie la présence du générateur Infinite Bookshelf et indique ses formats et limites, sans lancer de génération.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "book_list", "description": "Liste les livres locaux et les générations partielles avec leur statut et leurs fichiers réels.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 100}},
            "additionalProperties": False}}},
]
HANDLED = {item["function"]["name"] for item in SCHEMAS}
_generate = None


def bind(generate):
    global _generate
    _generate = generate


async def execute(name: str, args: dict) -> str:
    try:
        if name == "book_status":
            result = books.status()
        elif name == "book_list":
            result = {"ok": True, "books": books.list_books(str(args.get("query") or ""), int(args.get("limit", 30)))}
        elif name == "book_generate":
            if _generate is None:
                raise RuntimeError("Générateur non branché au gestionnaire de jobs.")
            result = await _generate(books.validate(args))
        else:
            raise ValueError("Outil livre inconnu : " + name)
        return json.dumps(result, ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
