# -*- coding: utf-8 -*-
"""Outils « revenu » : mandat, opportunités, propositions, encaissements.

Chaque outil est un appel réel au service `gateway.agent.revenue`. Aucune
valeur n'est simulée : sans profil renseigné, la proposition contient des
emplacements explicites `[À COMPLÉTER : …]` et le dit ; sans revenu enregistré,
le rapport affiche 0.

La boucle outillée :

    revenue_status → venture_create → profile_set → opportunity_scan/add
    → opportunity_list → proposal_draft → proposal_mark_sent (envoi HUMAIN)
    → opportunity_update (replied/won) → revenue_record → revenue_report
    → venture_review
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional

from gateway.agent import revenue as _revenue
from gateway.agent import env_scope

SCHEMAS: list[dict] = [
    {"type": "function", "function": {
        "name": "revenue_status",
        "description": ("État de la boucle revenu : mandats (ventures), profil vérifié, "
                        "pipeline d'opportunités et chiffre d'affaires mesuré sur 30 jours. "
                        "À appeler avant de promettre un revenu ou de relancer une action."),
        "parameters": {"type": "object", "properties": {
            "venture_id": {"type": "string"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "venture_create",
        "description": ("Crée un mandat de revenu : objectif mesurable (ex. 300 €/mois sous "
                        "90 jours), canaux autorisés (freelance, blog, YouTube…), budget "
                        "(0 € = aucune dépense), échéance, contraintes et interdits. Sans "
                        "mandat, l'agent ne peut pas décider quel revenu viser."),
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"},
            "objective": {"type": "string", "description": "objectif mesurable et daté"},
            "channels": {"type": "string", "description": "canaux autorisés, séparés par des virgules"},
            "deadline": {"type": "string"},
            "constraints": {"type": "string"},
            "budget": {"type": "number"},
            "currency": {"type": "string"},
            "env": {"type": "string", "enum": ["prod", "proof"], "default": "prod",
                    "description": "prod = réel ; proof = démonstration (exclue des rapports)"},
        }, "required": ["objective"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "profile_set",
        "description": ("Renseigne le profil VÉRIFIÉ utilisé pour rédiger les propositions : "
                        "nom, compétences réelles, services vendus, portfolio (URLs), tarif "
                        "horaire, langues, site. Ne jamais y mettre une compétence non "
                        "maîtrisée : la proposition l'engagerait réellement."),
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"},
            "skills": {"type": "array", "items": {"type": "string"}},
            "services": {"type": "array", "items": {"type": "string"}},
            "portfolio": {"type": "array", "items": {"type": "string"}},
            "hourly_rate": {"type": "number"},
            "languages": {"type": "array", "items": {"type": "string"}},
            "bio": {"type": "string"},
            "site": {"type": "string"},
            "location": {"type": "string"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "profile_get",
        "description": "Lit le profil vérifié et liste les champs manquants à compléter.",
        "parameters": {"type": "object", "properties": {}, "required": [],
                       "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "opportunity_scan",
        "description": ("Scanne une page publique (liste de missions, appels d'offres, blog) "
                        "et importe les liens candidats avec leur contexte visible. Aucun "
                        "contenu inventé. storage_state = fichier JSON d'une session déjà "
                        "connectée (compte freelance) pour voir les pages authentifiées."),
        "parameters": {"type": "object", "properties": {
            "url": {"type": "string"},
            "venture_id": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            "storage_state": {"type": "string"},
            "headless": {"type": "boolean"},
            "allow_private": {"type": "boolean",
                              "description": "autorise localhost/intranet (faux par défaut)"},
            "env": {"type": "string", "enum": ["prod", "proof"], "default": "prod"},
        }, "required": ["url"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "opportunity_add",
        "description": ("Ajoute une opportunité réelle (mission, appel d'offres, besoin "
                        "client) avec son budget et sa description ; elle est notée selon le "
                        "profil vérifié et le risque détecté (travail non payé, frais "
                        "d'avance, promesse de gains, contact hors plateforme)."),
        "parameters": {"type": "object", "properties": {
            "venture_id": {"type": "string"},
            "title": {"type": "string"},
            "url": {"type": "string"},
            "source": {"type": "string"},
            "description": {"type": "string"},
            "client": {"type": "string"},
            "budget_text": {"type": "string"},
            "deadline": {"type": "string"},
            "notes": {"type": "string"},
            "skills_text": {"type": "string"},
            "env": {"type": "string", "enum": ["prod", "proof"], "default": "prod"},
        }, "required": ["title"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "opportunity_list",
        "description": ("Liste les opportunités triées par score avec budget, risque, statut "
                        "et raisons du score. C'est la file de travail réelle du mandat."),
        "parameters": {"type": "object", "properties": {
            "venture_id": {"type": "string"},
            "status": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            "env": {"type": "string", "enum": ["prod", "proof"], "default": "prod"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "opportunity_update",
        "description": ("Fait avancer une opportunité dans le pipeline : qualified, proposal, "
                        "sent, replied, interview, won, lost, ignored. 'won' doit ensuite être "
                        "accompagné d'un revenue_record réel."),
        "parameters": {"type": "object", "properties": {
            "opportunity_id": {"type": "string"},
            "status": {"type": "string", "enum": list(_revenue.STATUSES)},
            "notes": {"type": "string"},
        }, "required": ["opportunity_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "proposal_draft",
        "description": ("Rédige une proposition à partir du profil vérifié et du besoin réel "
                        "de l'opportunité, en français ou en anglais. Les champs absents "
                        "restent des emplacements explicites : aucune expérience inventée."),
        "parameters": {"type": "object", "properties": {
            "opportunity_id": {"type": "string"},
            "language": {"type": "string", "enum": ["fr", "en"]},
            "tone": {"type": "string"},
            "price_hint": {"type": "string"},
        }, "required": ["opportunity_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "proposal_list",
        "description": "Liste les propositions rédigées (contenu complet, statut, date).",
        "parameters": {"type": "object", "properties": {
            "opportunity_id": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            "env": {"type": "string", "enum": ["prod", "proof"], "default": "prod"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "proposal_mark_sent",
        "description": ("Enregistre qu'une proposition a été envoyée par l'humain (l'outil "
                        "n'envoie rien lui-même) et passe l'opportunité à 'sent'."),
        "parameters": {"type": "object", "properties": {
            "proposal_id": {"type": "string"},
        }, "required": ["proposal_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "revenue_record",
        "description": ("Enregistre un encaissement DÉCLARÉ. Exige un montant positif, une "
                        "devise, une date et une RÉFÉRENCE DE PREUVE (plateforme, n° de "
                        "facture ou de transaction). Le statut reste 'declared' jusqu'à "
                        "confirmation humaine via revenue_confirm. Aucune estimation."),
        "parameters": {"type": "object", "properties": {
            "amount": {"type": "number"},
            "source": {"type": "string"},
            "label": {"type": "string"},
            "venture_id": {"type": "string"},
            "currency": {"type": "string"},
            "ref": {"type": "string",
                    "description": "référence de preuve obligatoire (plateforme, facture, transaction)"},
            "occurred": {"type": "string", "description": "AAAA-MM-JJ (obligatoire)"},
            "env": {"type": "string", "enum": ["prod", "proof"], "default": "prod"},
        }, "required": ["amount", "currency", "ref", "occurred"],
           "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "revenue_confirm",
        "description": ("Confirme humainement un encaissement déclaré (statut 'declared' → "
                        "'confirmed'). Sans confirmation, il reste compté comme déclaré."),
        "parameters": {"type": "object", "properties": {
            "revenue_id": {"type": "string"},
        }, "required": ["revenue_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "proof_purge",
        "description": ("Archive (sauvegarde SQLite) puis supprime toutes les données "
                        "env='proof'. Refuse sans sauvegarde. Ne touche jamais aux données "
                        "de production."),
        "parameters": {"type": "object", "properties": {
            "confirm": {"type": "boolean",
                        "description": "doit être true pour exécuter la purge"},
        }, "required": ["confirm"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "env_status",
        "description": "Compte les données prod/proof par table, sans modifier la base.",
        "parameters": {"type": "object", "properties": {}, "required": [],
                       "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "revenue_report",
        "description": ("Rapport calculé : total encaissé, ventilation par source et devise, "
                        "pipeline, propositions envoyées, réponses, taux de réponse. Aucune "
                        "valeur estimée."),
        "parameters": {"type": "object", "properties": {
            "days": {"type": "integer", "minimum": 1, "maximum": 365},
            "venture_id": {"type": "string"},
            "env": {"type": "string", "enum": ["prod", "proof"], "default": "prod"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "venture_review",
        "description": ("Revue hebdomadaire : constats mesurés, actions suivantes et règle "
                        "d'arrêt (20 propositions sans réponse → changer l'offre ou le ciblage, "
                        "pas augmenter le volume)."),
        "parameters": {"type": "object", "properties": {
            "venture_id": {"type": "string"},
            "env": {"type": "string", "enum": ["prod", "proof"], "default": "prod"},
        }, "required": [], "additionalProperties": False}}},
]

HANDLED = {str(s["function"]["name"]) for s in SCHEMAS}


def get_service() -> _revenue.RevenueService:
    return _revenue.get_service()


def _fmt_opportunity(item: Dict[str, Any]) -> str:
    reasons = item.get("reasons") or []
    budget = item.get("budget_text") or (
        f"{item.get('budget_min'):g}-{item.get('budget_max'):g} {item.get('currency') or ''}"
        if item.get("budget_max") else "non chiffré")
    return (f"- {item.get('id')} [{item.get('status')}] score {item.get('score')} "
            f"risque {item.get('risk')} | {item.get('title')[:120]}\n"
            f"  budget : {budget} | source : {item.get('source') or '-'} | "
            f"{item.get('url') or 'sans URL'}\n"
            f"  raisons : {'; '.join(reasons) if reasons else '-'}")


def _fmt_summary(data: Dict[str, Any]) -> str:
    snaps = data.get("snapshot") or {}
    lines = [f"Boucle revenu : {data.get('opportunities', 0)} opportunité(s), "
             f"pipeline {data.get('pipeline') or {}}, profil "
             f"{'complet' if data.get('profile_complete') else 'INCOMPLET'}"]
    if data.get("ventures"):
        for v in data["ventures"]:
            lines.append(f"- mandat {v['id']} « {v['name']} » : {v['objective']} "
                         f"(canaux {v.get('channels') or '-'}, budget {v.get('budget'):g} "
                         f"{v.get('currency')}, échéance {v.get('deadline') or '-'})")
    else:
        lines.append("- aucun mandat : créer un venture_create avant toute prospection")
    lines.append(f"Encaissé 30 j : {snaps.get('revenue_total', 0):g} "
                 f"({snaps.get('by_source') or {}})")
    lines.append(f"Propositions envoyées : {snaps.get('proposals_sent', 0)} | "
                 f"réponses : {snaps.get('replies', 0)} | "
                 f"taux {snaps.get('reply_rate', 0)}")
    for top in data.get("top") or []:
        lines.append(f"- top {top['id']} score {top['score']} risque {top['risk']} "
                     f"[{top['status']}] {top['title'][:100]}")
    return "\n".join(lines)


def _dispatch(name: str, args: Dict[str, Any]) -> str:
    svc = get_service()
    if name == "revenue_status":
        return _fmt_summary(svc.summary(str(args.get("venture_id") or ""),
                                        env=str(args.get("env") or "prod")))
    if name == "venture_create":
        venture = svc.create_venture(
            name=str(args.get("name") or ""),
            objective=str(args.get("objective") or ""),
            channels=str(args.get("channels") or ""),
            deadline=str(args.get("deadline") or ""),
            constraints=str(args.get("constraints") or ""),
            budget=float(args.get("budget") or 0),
            currency=str(args.get("currency") or "EUR"),
            env=str(args.get("env") or "prod"))
        return (f"Mandat {venture['id']} créé ({venture['env']}) : « {venture['name']} ». "
                f"Objectif : {venture['objective']}. Budget {venture['budget']:g} "
                f"{venture['currency']}, échéance {venture['deadline'] or 'non fixée'}.")
    if name == "profile_set":
        patch = {k: args.get(k) for k in
                 ("name", "skills", "services", "portfolio", "hourly_rate",
                  "languages", "bio", "site", "location") if args.get(k) is not None}
        profile = svc.set_profile(patch)
        missing = _revenue._missing_profile(profile)
        return ("Profil enregistré. " + (f"Champs encore manquants : {', '.join(missing)}."
                if missing else "Profil complet pour rédiger une proposition."))
    if name == "profile_get":
        profile = svc.profile()
        missing = _revenue._missing_profile(profile)
        return (f"Profil : {profile}\nChamps manquants : "
                f"{', '.join(missing) if missing else 'aucun'}")
    if name == "opportunity_scan":
        result = svc.scan(str(args.get("url") or ""),
                          venture_id=str(args.get("venture_id") or ""),
                          allow_private=bool(args.get("allow_private")),
                          limit=int(args.get("limit") or 40),
                          storage_state=str(args.get("storage_state") or ""),
                          headless=args.get("headless") is not False,
                          env=str(args.get("env") or "prod"))
        if not result.get("ok"):
            return f"Erreur: {result.get('error')}"
        lines = [f"Scan de {result['source']} « {result.get('page_title') or ''} » : "
                 f"{result['candidates']} lien(s), {result['imported']} importé(s), "
                 f"{result['skipped']} ignoré(s)"]
        for item in result.get("top") or []:
            lines.append(f"- {item['id']} score {item['score']} risque {item['risk']} "
                         f"| {item['title'][:110]}")
        return "\n".join(lines)
    if name == "opportunity_add":
        item = svc.add_opportunity(
            venture_id=str(args.get("venture_id") or ""),
            title=str(args.get("title") or ""),
            url=str(args.get("url") or ""),
            source=str(args.get("source") or ""),
            description=str(args.get("description") or ""),
            client=str(args.get("client") or ""),
            budget_text=str(args.get("budget_text") or ""),
            deadline=str(args.get("deadline") or ""),
            notes=str(args.get("notes") or ""),
            skills_text=str(args.get("skills_text") or ""),
            env=str(args.get("env") or ""))
        if item.get("existing"):
            return f"Opportunité déjà connue : {item['id']} (score {item['score']})."
        return ("Opportunité enregistrée.\n" + _fmt_opportunity(item))
    if name == "opportunity_list":
        items = svc.list_opportunities(venture_id=str(args.get("venture_id") or ""),
                                       status=str(args.get("status") or ""),
                                       limit=int(args.get("limit") or 50),
                                       env=str(args.get("env") or "prod"))
        if not items:
            return "Aucune opportunité enregistrée."
        return "\n".join(_fmt_opportunity(i) for i in items)
    if name == "opportunity_update":
        result = svc.update_opportunity(str(args.get("opportunity_id") or ""),
                                        status=str(args.get("status") or ""),
                                        notes=str(args.get("notes") or ""))
        if not result.get("ok"):
            return f"Erreur: {result.get('error')}"
        return f"Opportunité {result['id']} → {result.get('status') or 'notes mises à jour'}."
    if name == "proposal_draft":
        result = svc.draft_proposal(str(args.get("opportunity_id") or ""),
                                    language=str(args.get("language") or ""),
                                    tone=str(args.get("tone") or ""),
                                    price_hint=str(args.get("price_hint") or ""))
        if not result.get("ok"):
            return f"Erreur: {result.get('error')}"
        warning = (f"\n\n[Champs manquants à compléter avant envoi : "
                   f"{', '.join(result['missing'])}]" if result.get("missing") else "")
        return (f"Proposition {result['id']} rédigée (statut draft, aucune envoi effectué) :\n\n"
                f"{result['content']}{warning}")
    if name == "proposal_list":
        items = svc.list_proposals(str(args.get("opportunity_id") or ""),
                                   int(args.get("limit") or 30),
                                   env=str(args.get("env") or "prod"))
        if not items:
            return "Aucune proposition."
        return "\n\n".join(
            f"[{p['id']}] {p['status']} — opportunité {p['opportunity_id']}\n{p['content']}"
            for p in items)
    if name == "proposal_mark_sent":
        result = svc.mark_sent(str(args.get("proposal_id") or ""))
        if not result.get("ok"):
            return f"Erreur: {result.get('error')}"
        return (f"Proposition {result['id']} marquée envoyée le {result['sent_at']}. "
                f"Rappel : l'envoi réel reste un acte humain sur la plateforme.")
    if name == "revenue_record":
        result = svc.record_revenue(
            amount=float(args.get("amount") or 0),
            source=str(args.get("source") or ""),
            label=str(args.get("label") or ""),
            venture_id=str(args.get("venture_id") or ""),
            currency=str(args.get("currency") or ""),
            ref=str(args.get("ref") or ""),
            occurred=str(args.get("occurred") or ""),
            env=str(args.get("env") or "prod"))
        if not result.get("ok"):
            return f"Erreur: {result.get('error')}"
        return (f"Encaissement {result['id']} DÉCLARÉ : {result['amount']:g} "
                f"{result['currency']} ({result['source']}, {result['occurred_iso']}, "
                f"réf {result['ref']}). Statut : declared — confirmer avec revenue_confirm.")
    if name == "revenue_confirm":
        result = svc.confirm_revenue(str(args.get("revenue_id") or ""))
        if not result.get("ok"):
            return f"Erreur: {result.get('error')}"
        return (f"Encaissement {result['id']} confirmé : {result['amount']:g} "
                f"{result['currency']} (réf {result['ref']}).")
    if name == "proof_purge":
        if not args.get("confirm"):
            return "Erreur: purge refusée — passer confirm=true (une sauvegarde est faite avant)."
        result = env_scope.purge_proof(svc.db_path, backup=True)
        if not result.get("ok"):
            return f"Erreur: {result.get('error')}"
        return (f"Purge proof terminée. Sauvegarde : {result['backup']}\n"
                f"Supprimés : {result['deleted']}\nReste : {result['proof_rows_left']} ligne(s) proof.")
    if name == "env_status":
        data = env_scope.status(svc.db_path)
        return "Données par environnement :\n" + "\n".join(
            f"- {table} : {counts}" for table, counts in (data.get("tables") or {}).items())
    if name == "revenue_report":
        report = svc.report(days=int(args.get("days") or 30),
                            venture_id=str(args.get("venture_id") or ""),
                            env=str(args.get("env") or "prod"))
        return (f"Revenu {report['period_days']} j ({report['env']}) : "
                f"{report['revenue_total']:g} ({report['by_currency'] or {}}) sur "
                f"{report['entries']} entrée(s), dont {report['confirmed_entries']} "
                f"confirmée(s) et {report['declared_entries']} déclarée(s)\n"
                f"Par source : {report['by_source'] or {}}\n"
                f"Pipeline : {report['pipeline'] or {}}\n"
                f"Propositions envoyées : {report['proposals_sent']} | "
                f"réponses : {report['replies']} | taux {report['reply_rate']}")
    if name == "venture_review":
        review = svc.review(str(args.get("venture_id") or ""),
                            env=str(args.get("env") or "prod"))
        lines = [f"Revue du mandat {review['venture_id']} : "
                 f"{review['opportunities']} opportunité(s)"]
        lines += [f"- {a}" for a in review["advice"]]
        lines += [f"→ {a}" for a in review["next_actions"]]
        if review["stop_rule_triggered"]:
            lines.append("RÈGLE D'ARRÊT ATTEINTE : revue humaine obligatoire avant tout envoi.")
        return "\n".join(lines)
    return f"Erreur: outil revenu inconnu '{name}'."


async def execute(name: str, args: Dict[str, Any]) -> str:
    try:
        return await asyncio.to_thread(_dispatch, name, dict(args or {}))
    except ValueError as exc:
        return f"Erreur: {exc}"
    except Exception as exc:  # noqa: BLE001 — une erreur explicite vaut mieux qu'un faux succès
        return f"Erreur: boucle revenu indisponible ({type(exc).__name__}: {exc})"
