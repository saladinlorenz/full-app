#!/usr/bin/env python
"""Démarrer Miniverse et connecter tous les agents du système."""

import sys
import os
import subprocess
import time
import json

sys.path.insert(0, r'E:\my full app\gateway')

# Démarrer le serveur Miniverse en arrière-plan
print("=== Démarrage du Serveur Miniverse ===")
print("Le serveur démarre sur http://localhost:4321")
print("Ouvrez votre navigateur sur cette URL pour voir le monde pixel!\n")

# Démarrer miniverse server
miniverse_process = subprocess.Popen(
    ["npx", "@miniverse/server"],
    cwd=r"E:\my full app",
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
)

print(f"Serveur Miniverse PID: {miniverse_process.pid}")
print("Attente du démarrage du serveur (5 secondes)...")
time.sleep(5)

# Maintenant connecter tous les agents
print("\n=== Connexion des Agents ===")
from gateway.agent.miniverse_adapter import initialiser_miniverse, get_adapter

resultat = initialiser_miniverse()

if resultat.get("succes"):
    print("\n=== Visualisation des Agents ===")
    adapter = get_adapter()

    # Visualiser l'état de tous les agents
    print("\nAffichage de tous les agents dans le monde pixel...")
    adapter.visualiser_apps()

    # Montrer l'état du noyau autonomie
    print("\nÉtat du noyau autonomie:")
    adapter.speak("main-agent", "Noyau d'autonomie actif")
    adapter.heartbeat("main-agent", state="working", task="Orchestration")

    # Montrer les apps tierces : état SONDE (port ouvert ou fermé), jamais un
    # faux « prêt » — les 7 ports 3003-3009 n'ont pas de wrapper serveur.
    print("\nApps tierces (sonde des ports):")
    etat = adapter.visualiser_apps()
    for agent_id, rendu in etat.items():
        print(f"  {agent_id:22} {rendu}")

    print("\n" + "=" * 60)
    print("MINIVERSE OPERATIONNEL (diffusion gateway = config miniverse.enabled)")
    print("=" * 60)
    print("\nNote : le lanceur canonique demarre deja ce serveur (start.bat -> service 'miniverse').")
    print("\nOuvrez votre navigateur sur:")
    print("  http://localhost:4321")
    print("\nVous verrez tous vos agents comme des citoyens pixel!")
    print("\nPour arrêter, appuyez sur Ctrl+C")
else:
    print("\n✗ Échec de l'initialisation")
    print(f"Erreur: {resultat.get('erreur', 'inconnue')}")
    print("\nAssurez-vous que le serveur Miniverse est démarré.")

# Garder le processus en vie
try:
    while True:
        time.sleep(1)
except KeyboardInterrupt:
    print("\n\nArrêt du serveur Miniverse...")
    miniverse_process.terminate()
    print("✓ Arrêté proprement")