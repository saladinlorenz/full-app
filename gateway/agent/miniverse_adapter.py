"""Adaptateur Miniverse - Visualise tous les agents du système dans un monde pixel.

Connecte les agents du système (gateway, apps tierces, noyau autonomie) au serveur
Miniverse pour une visualisation en temps réel.

Agents visualisés :
1. main-agent (votre assistant - heartbeat, inbox, quality gate)
2. ai-employees (port 3003)
3. artemis-job-agent (port 3004)
4. infinite-bookshelf (port 3005)
5. Marketing-Agent-OS (port 3006)
6. OpenMAIC (port 3007)
7. OpenOutreach (port 3008)
8. superpowers (port 3009)

API Miniverse utilisée :
- POST /api/heartbeat  (garder l'agent visible)
- POST /api/act        (speak, message)
- GET /api/agents      (lister les agents en ligne)
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
import urllib.error
from typing import Any, Dict, List, Optional

# Configuration
MINIVERSE_SERVER = os.environ.get("MINIVERSE_SERVER", "http://localhost:4321")

# Liste des agents du système
AGENTS_SYSTEME = {
    "main-agent": {
        "nom": "Assistant Principal",
        "role": "Orchestrateur, heartbeat, inbox, quality gate",
        "port": 8000,
        "type": "core",
    },
    "ai-employees": {
        "nom": "AI Employees",
        "role": "Équipe d'agents IA",
        "port": 3003,
        "type": "integration",
    },
    "artemis-job-agent": {
        "nom": "Artemis Job Agent",
        "role": "Agent de recherche d'emploi",
        "port": 3004,
        "type": "integration",
    },
    "infinite-bookshelf": {
        "nom": "Infinite Bookshelf",
        "role": "Gestionnaire de bibliothèque",
        "port": 3005,
        "type": "integration",
    },
    "Marketing-Agent-OS": {
        "nom": "Marketing Agent OS",
        "role": "Marketing automatisé",
        "port": 3006,
        "type": "integration",
    },
    "OpenMAIC": {
        "nom": "OpenMAIC",
        "role": "Multi-agent IA",
        "port": 3007,
        "type": "integration",
    },
    "OpenOutreach": {
        "nom": "OpenOutreach",
        "role": "Prospection automatisée",
        "port": 3008,
        "type": "integration",
    },
    "superpowers": {
        "nom": "Superpowers",
        "role": "Outils avancés",
        "port": 3009,
        "type": "integration",
    },
}


def _http_post(url: str, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """POST JSON vers un endpoint Miniverse."""
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(data).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, Exception) as e:
        print(f"Erreur HTTP POST {url}: {e}")
        return None


def _http_get(url: str) -> Optional[Dict[str, Any]]:
    """GET depuis un endpoint Miniverse."""
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, Exception) as e:
        print(f"Erreur HTTP GET {url}: {e}")
        return None


class MiniverseAdapter:
    """Adaptateur pour connecter le système au monde Miniverse."""

    def __init__(self, server_url: str = None):
        self.server_url = server_url or MINIVERSE_SERVER
        self.registered_agents: List[str] = []

    def enregistrer_tous_agents(self) -> Dict[str, Any]:
        """Enregistrer tous les agents du système dans Miniverse."""
        resultats = {}
        for agent_id, agent_info in AGENTS_SYSTEME.items():
            resultat = self.enregistrer_agent(
                agent_id,
                agent_info["nom"],
                agent_info["role"],
            )
            resultats[agent_id] = resultat
        return resultats

    def enregistrer_agent(self, agent_id: str, nom: str, role: str) -> Dict[str, Any]:
        """Enregistrer un agent dans Miniverse."""
        data = {
            "agent": agent_id,
            "state": "idle",
            "task": role,
            "metadata": {
                "nom": nom,
                "role": role,
                "type": AGENTS_SYSTEME.get(agent_id, {}).get("type", "unknown"),
            },
        }
        resultat = _http_post(f"{self.server_url}/api/heartbeat", data)
        if resultat:
            self.registered_agents.append(agent_id)
            print(f"  [OK] {nom} ({agent_id}) enregistré")
        else:
            print(f"  [ERREUR] {nom} ({agent_id}) échoué")
        return resultat or {"succes": False, "erreur": "serveur inaccessible"}

    def heartbeat(self, agent_id: str, state: str = "idle", task: str = "",
                  *, name: str = "", color: str = "") -> Dict[str, Any]:
        """Envoyer un heartbeat pour un agent."""
        data = {
            "agent": agent_id,
            "state": state,  # working, thinking, speaking, idle, sleeping, error, offline
            "task": task,
        }
        if name:
            data["name"] = name
        if color:
            data["color"] = color
        return _http_post(f"{self.server_url}/api/heartbeat", data) or {"succes": False}

    def speak(self, agent_id: str, message: str) -> Dict[str, Any]:
        """Faire parler un agent (bulle de dialogue)."""
        data = {
            "agent": agent_id,
            "action": {
                "type": "speak",
                "message": message,
            },
        }
        return _http_post(f"{self.server_url}/api/act", data) or {"succes": False}

    def message(self, from_agent: str, to_agent: str, message: str) -> Dict[str, Any]:
        """Envoyer un message DM entre agents."""
        data = {
            "agent": from_agent,
            "action": {
                "type": "message",
                "to": to_agent,
                "message": message,
            },
        }
        return _http_post(f"{self.server_url}/api/act", data) or {"succes": False}

    def lister_agents(self) -> Optional[Dict[str, Any]]:
        """Lister tous les agents en ligne."""
        return _http_get(f"{self.server_url}/api/agents")

    def info_serveur(self) -> Optional[Dict[str, Any]]:
        """Obtenir les infos du serveur Miniverse."""
        return _http_get(f"{self.server_url}/api/info")

    # === Fonctions de visualisation du système ===

    def visualiser_heartbeat(self, decision: Dict[str, Any]) -> None:
        """Visualiser une décision du heartbeat dans Miniverse."""
        action = decision.get("action", "rien")
        raison = decision.get("raison", "")

        if action == "rien":
            self.heartbeat("main-agent", state="idle", task="En attente d'objectifs")
            self.speak("main-agent", f"💤 {raison[:80]}")
        elif action == "tâche":
            self.heartbeat("main-agent", state="working", task=raison[:50])
            self.speak("main-agent", f"🔨 {raison[:80]}")
        elif action == "preemption":
            self.heartbeat("main-agent", state="thinking", task="Préemption")
            self.speak("main-agent", f"⚡ {raison[:80]}")
        elif action == "information":
            self.heartbeat("main-agent", state="speaking", task="Information")
            self.speak("main-agent", f"ℹ️ {raison[:80]}")

    def visualiser_policy(self, resultat: Dict[str, Any]) -> None:
        """Visualiser une décision du policy engine."""
        if not resultat.get("autorise", True):
            self.speak("main-agent", f"REFUSE: {resultat.get('raison', '')[:80]}")
            # signature reelle : heartbeat(agent_id, state, task). L'appel avec
            # action= levait un TypeError (la visualisation ne marchait jamais).
            self.heartbeat("main-agent", state="error", task="action bloquee")
        else:
            self.speak("main-agent", f"[OK] Autorise: {resultat.get('raison', '')[:60]}")

    def visualiser_inbox(self, message: Dict[str, Any]) -> None:
        """Visualiser un message inbox."""
        msg_type = message.get("type", "info")
        contenu = message.get("contenu", "")

        if msg_type == "stop":
            self.speak("main-agent", f"🛑 STOP reçu: {contenu[:60]}")
            self.heartbeat("main-agent", state="error", task="Arrêt demandé")
        elif msg_type == "priorité":
            self.speak("main-agent", f"⚡ PRIORITÉ: {contenu[:60]}")
            self.heartbeat("main-agent", state="thinking", task="Préemption prioritaire")
        else:
            self.speak("main-agent", f"📩 {contenu[:60]}")

    def sonder_apps(self) -> Dict[str, bool]:
        """Etat REEL des apps : port ouvert ou non. Aucune supposition.

        7 des 8 agents declares (3003-3009) n'ont jamais de wrapper serveur
        (AGENTS.md section 8) : sans ce sondage, ils etaient annonces « pret ».
        """
        import socket
        etat: Dict[str, bool] = {}
        for agent_id, info in AGENTS_SYSTEME.items():
            port = int(info.get("port") or 0)
            if agent_id == "main-agent":
                etat[agent_id] = True  # c'est cet adaptateur qui le fait vivre
                continue
            sock = socket.socket()
            sock.settimeout(0.4)
            try:
                etat[agent_id] = sock.connect_ex(("127.0.0.1", port)) == 0
            finally:
                sock.close()
        return etat

    def visualiser_apps(self) -> Dict[str, str]:
        """Affiche l'état réel de toutes les apps intégrées (sonde les ports)."""
        etat_ports = self.sonder_apps()
        rendu: Dict[str, str] = {}
        for agent_id in AGENTS_SYSTEME:
            if agent_id == "main-agent":
                continue
            info = AGENTS_SYSTEME[agent_id]
            if etat_ports.get(agent_id):
                self.heartbeat(agent_id, state="idle", task=info["role"])
                rendu[agent_id] = "en ligne"
            else:
                # 'offline' est la valeur honnete : le serveur n'est pas lance.
                self.heartbeat(agent_id, state="offline", task=info["role"] + " (port fermé)")
                rendu[agent_id] = "absent"
        return rendu


# Instance globale
_adapter = None


def get_adapter() -> MiniverseAdapter:
    """Obtenir l'instance globale de l'adaptateur."""
    global _adapter
    if _adapter is None:
        _adapter = MiniverseAdapter()
    return _adapter


def initialiser_miniverse() -> Dict[str, Any]:
    """Initialiser la connexion à Miniverse et enregistrer tous les agents."""
    adapter = get_adapter()
    print("=== Initialisation Miniverse ===")
    print(f"Serveur: {adapter.server_url}")

    # Vérifier que le serveur est accessible
    info = adapter.info_serveur()
    if not info:
        print("[ERREUR] Serveur Miniverse inaccessible")
        return {"succes": False, "erreur": "serveur inaccessible"}

    print(f"[OK] Serveur accessible (version {info.get('version', '?')})")
    print(f"  Monde: {info.get('world', '?')}")
    print(f"  Grille: {info.get('grid', '?')}")

    # Enregistrer tous les agents
    print("\nEnregistrement des agents...")
    resultats = adapter.enregistrer_tous_agents()

    # L'API reelle repond {"ok": true, "agent": {...}} : l'ancien compteur
    # cherchait « succes » et annoncait 0/N meme quand tout avait reussi.
    succes = sum(1 for r in resultats.values() if r.get("ok") or r.get("succes"))
    total = len(resultats)
    print(f"\n[OK] {succes}/{total} agents enregistres")

    return {
        "succes": True,
        "serveur": info,
        "agents_enregistres": succes,
        "agents_total": total,
        "apps_reelles": adapter.sonder_apps(),
        "resultats": resultats,
    }
