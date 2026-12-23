#!/usr/bin/env python
"""Visualiser le noyau d'autonomie dans Miniverse."""

import sys
import json

sys.path.insert(0, r'E:\my full app\gateway')

from gateway.agent.miniverse_adapter import MiniverseAdapter, AGENTS_SYSTEME
from gateway.agent.heartbeat import heartbeat_cycle, _init_shadow
from gateway.agent.policy_engine import appliquer_politique
from gateway.agent.inbox import poster

# Initialize
_init_shadow()
adapter = MiniverseAdapter(server_url="http://localhost:4321")

print("=== Visualisation du Noyau d'Autonomie dans Miniverse ===\n")

# 1. Visualiser le heartbeat
print("1. Visualisation du heartbeat...")
resultat = heartbeat_cycle()
decision = resultat.get("action", "")
raison = resultat.get("raison", "")

adapter.visualiser_heartbeat(resultat)
print(f"   Decision: {decision}")
print(f"   Raison: {raison[:60]}...")

# 2. Visualiser une tentative d'action interdite
print("\n2. Visualisation du policy engine...")
resultat_money = appliquer_politique(
    action_type="money",
    canal="chat",
    actions=1,
    tokens=0,
    duree=0,
)
adapter.visualiser_policy(resultat_money)
print(f"   Action money: {'Autorisee' if resultat_money['autorise'] else 'Bloquee'}")
print(f"   Raison: {resultat_money['raison'][:60]}...")

# 3. Visualiser un message inbox
print("\n3. Visualisation de l'inbox...")
message = {
    "type": "stop",
    "contenu": "Arret immediat demande",
    "mission_id": "test",
}
adapter.visualiser_inbox(message)
print(f"   Message: stop - {message['contenu']}")

# 4. Montrer l'etat de tous les agents
print("\n4. Etat de tous les agents...")
adapter.visualiser_apps()
print("   Tous les agents sont en etat 'idle'")

print("\n" + "="*60)
print("VISUALISATION COMPLETE!")
print("="*60)
print("\nOuvrez http://localhost:4321 pour voir:")
print("  - L'Assistant Principal parler (speech bubbles)")
print("  - Les decisions du heartbeat en temps reel")
print("  - Les blocages du policy engine")
print("  - Les messages de l'inbox")
print("  - Tous les agents dans le monde pixel")