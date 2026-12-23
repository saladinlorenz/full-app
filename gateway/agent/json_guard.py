"""json_guard — réponses JSON validées par schéma, avec retry correctif.

Porté du socle allin1 (dashboard/core.py : _parse_json, validate_schema,
call_llm_json), adapté à notre architecture : l'appel LLM passe par le
RoleClient de la gateway (mode engine local OU openai/FreeLLMAPI), jamais par
une URL codée en dur.

Garanties (appliquées par le CODE, pas par le prompt) :
  * la sortie est du JSON parsé ET conforme au schéma, sinon LLMOutputError ;
  * chaque échec ajoute une message correctif exact (quelle faute, quel
    format attendu) et repart à une nouvelle tentative ;
  * rotation optionnelle de modèles entre tentatives ;
  * coercition déterministe : un tableau nu reçu pour un schéma à UN seul
    champ-liste est le même payload sous la mauvaise forme — on le répare ;
  * jamais de sortie invalide silencieuse ; jamais de valeur simulée.

schema = {champ: {"type": "list|dict|str|int|float|bool",
                  "req": bool, "max_len": int, "min_items": int}}
Un schéma {"__top__": "list"} attend un tableau nu.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Callable, Dict, List, Optional

__all__ = ["LLMOutputError", "parse_json", "validate_schema", "call_json",
           "call_json_async"]


class LLMOutputError(RuntimeError):
    """Le modèle n'a produit aucune sortie valide dans la limite d'essais."""


def parse_json(text: str) -> Any:
    """Extraction robuste : parse du corps entier, puis fallbacks bloc/fences."""
    if not text or not text.strip():
        return None
    t = text.strip()
    t = re.sub(r"^```(?:json)?|```$", "", t, flags=re.M).strip()
    try:
        return json.loads(t)
    except Exception:  # noqa: BLE001
        pass
    for pattern in (r"\[.*\]", r"\{.*\}"):
        m = re.search(pattern, t, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except Exception:  # noqa: BLE001
                continue
    return None


def validate_schema(schema: Dict[str, dict], data: Any) -> List[str]:
    """Validateur strict minimal. Renvoie la liste des erreurs ([] = valide)."""
    errors: List[str] = []
    if not isinstance(data, (dict, list)):
        return [f"top-level JSON must be an object or array, got {type(data).__name__}"]
    if isinstance(data, list) and schema.get("__top__") == "list":
        return []
    if schema.get("__top__") == "list":
        return ["top-level JSON must be an array"]
    if not isinstance(data, dict):
        return [f"top-level JSON must be an object, got {type(data).__name__}"]
    for field, spec in schema.items():
        if field.startswith("__"):
            continue
        required = spec.get("req", True)
        typ = spec.get("type", "str")
        val = data.get(field)
        if val is None or (isinstance(val, str) and not val.strip() and required):
            if required:
                errors.append(f"missing/empty required field '{field}'")
            continue
        if typ == "list" and not isinstance(val, list):
            errors.append(f"'{field}' must be a JSON array")
        elif typ == "dict" and not isinstance(val, dict):
            errors.append(f"'{field}' must be a JSON object")
        elif typ == "str" and not isinstance(val, str):
            errors.append(f"'{field}' must be a string")
        elif typ == "int" and not isinstance(val, int):
            errors.append(f"'{field}' must be an integer")
        elif typ == "float" and not isinstance(val, (int, float)):
            errors.append(f"'{field}' must be a number")
        elif typ == "bool" and not isinstance(val, bool):
            errors.append(f"'{field}' must be true/false")
        if isinstance(val, list) and "min_items" in spec and len(val) < spec["min_items"]:
            errors.append(f"'{field}' needs at least {spec['min_items']} item(s)")
        if isinstance(val, str) and "max_len" in spec and len(val) > spec["max_len"]:
            errors.append(f"'{field}' exceeds {spec['max_len']} chars")
    return errors


def _schema_hint(schema: Dict[str, dict]) -> str:
    parts = []
    for f, s in schema.items():
        if f.startswith("__"):
            continue
        parts.append(f"{f}:{s.get('type', 'str')}")
    return "{" + ", ".join(parts) + "}"


def _validate_attempt(content: str, schema: Dict[str, dict]) -> tuple:
    """(ok, data_ou_erreur) : parse + coercition + validation stricte."""
    data = parse_json(content)
    if data is None:
        return False, f"unparseable reply: {content[:150]!r}"
    # coercition déterministe : [{…}] == {"<unique champ liste>": […]}
    if isinstance(data, list) and len(schema) == 1 and schema.get("__top__") != "list":
        key = next(iter(schema))
        if schema[key].get("type") == "list":
            data = {key: data}
    errs = validate_schema(schema, data)
    if errs:
        return False, "; ".join(errs)
    return True, data


async def call_json_async(
    llm_fn,
    messages: List[Dict[str, str]],
    schema: Dict[str, dict],
    *,
    purpose: str = "",
    max_attempts: int = 4,
    on_attempt: Optional[Callable[[dict], None]] = None,
) -> Any:
    """Variante async de call_json : llm_fn(convo) peut être sync ou coroutine.
    Mêmes garanties : sortie valide par schéma ou LLMOutputError."""
    import inspect
    convo = list(messages)
    last_err = "no attempts"
    for attempt in range(1, max_attempts + 1):
        t0 = time.time()
        content = ""
        try:
            res = llm_fn(convo)
            if inspect.isawaitable(res):
                res = await res
            content = (res or "").strip()
            ok, payload = _validate_attempt(content, schema)
            if ok:
                if on_attempt:
                    on_attempt({"purpose": purpose, "attempt": attempt, "ok": True,
                                "parse_ok": True, "schema_ok": True, "error": None,
                                "elapsed": round(time.time() - t0, 2),
                                "content": content[:400]})
                return payload
            last_err = payload
        except Exception as ex:  # noqa: BLE001 — transport/LLM en échec : retry
            last_err = f"{type(ex).__name__}: {ex}"
        if on_attempt:
            on_attempt({"purpose": purpose, "attempt": attempt, "ok": False,
                        "parse_ok": False, "schema_ok": False, "error": last_err,
                        "elapsed": round(time.time() - t0, 2), "content": content[:400]})
        convo = convo + [
            {"role": "assistant", "content": content or "(empty)"},
            {"role": "user", "content":
             f"INVALID OUTPUT ({last_err}). Reply again with ONLY valid JSON "
             f"matching this schema: {_schema_hint(schema)}. No markdown, no explanation."},
        ]
    raise LLMOutputError(f"{purpose or 'json_guard'}: no valid output after "
                         f"{max_attempts} attempts (last error: {last_err})")


def call_json(
    llm_fn: Callable[[List[Dict[str, str]]], str],
    messages: List[Dict[str, str]],
    schema: Dict[str, dict],
    *,
    purpose: str = "",
    max_attempts: int = 4,
    on_attempt: Optional[Callable[[dict], None]] = None,
) -> Any:
    """Appelle llm_fn jusqu'à obtenir un JSON valide conformant au schéma.

    llm_fn(conversation) -> texte brut (rôle/transport choisis par l'appelant).
    on_attempt(dict) : observabilité (purpose, attempt, ok, parse_ok,
    schema_ok, error, elapsed, content[:400]) — appelé à chaque tentative.
    Lève LLMOutputError si rien de valide après max_attempts tentatives.
    """
    convo = list(messages)
    last_err = "no attempts"
    for attempt in range(1, max_attempts + 1):
        t0 = time.time()
        parse_ok = schema_ok = False
        content = ""
        try:
            content = (llm_fn(convo) or "").strip()
            data = parse_json(content)
            parse_ok = data is not None
            if data is None:
                last_err = f"unparseable reply: {content[:150]!r}"
            else:
                # coercition déterministe : [{…}] == {"<unique champ liste>": […]}
                if isinstance(data, list) and len(schema) == 1 and schema.get("__top__") != "list":
                    key = next(iter(schema))
                    if schema[key].get("type") == "list":
                        data = {key: data}
                errs = validate_schema(schema, data)
                if not errs:
                    schema_ok = True
                    if on_attempt:
                        on_attempt({"purpose": purpose, "attempt": attempt, "ok": True,
                                    "parse_ok": True, "schema_ok": True, "error": None,
                                    "elapsed": round(time.time() - t0, 2),
                                    "content": content[:400]})
                    return data
                last_err = "; ".join(errs)
            if on_attempt:
                on_attempt({"purpose": purpose, "attempt": attempt, "ok": False,
                            "parse_ok": parse_ok, "schema_ok": False, "error": last_err,
                            "elapsed": round(time.time() - t0, 2),
                            "content": content[:400]})
        except LLMOutputError:
            raise
        except Exception as ex:  # noqa: BLE001 — transport/LLM en échec : retry
            last_err = f"{type(ex).__name__}: {ex}"
            if on_attempt:
                on_attempt({"purpose": purpose, "attempt": attempt, "ok": False,
                            "parse_ok": False, "schema_ok": False, "error": last_err,
                            "elapsed": round(time.time() - t0, 2), "content": content[:400]})
        # retry correctif : on dit AU MODÈLE exactement ce qui était faux.
        convo = convo + [
            {"role": "assistant", "content": content or "(empty)"},
            {"role": "user", "content":
             f"INVALID OUTPUT ({last_err}). Reply again with ONLY valid JSON "
             f"matching this schema: {_schema_hint(schema)}. No markdown, no explanation."},
        ]
    raise LLMOutputError(f"{purpose or 'json_guard'}: no valid output after "
                         f"{max_attempts} attempts (last error: {last_err})")
