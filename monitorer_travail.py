#!/usr/bin/env python
"""Monitorat affiche ce qui se passe - PAS de JSON pour l'utilisateur.

Affiche des messages clairs en français sur l'étape en cours.
Si le système semble bloqué, explique pourquoi et quoi faire.
"""

import sys
import os
import json
import time

sys.path.insert(0, r'E:\my full app')

# === CONFIGURATION ===
STATUS_FILE = r'shared\workflow_status.json'
AFFICHER_MINIVERSE = False  # Mettre True pour activer les icônes Miniverse
TEMPS_MAX_SANS_PROGRESSION = 30  # Secondes avant de signaler un blocage

# Historique des temps pour détecter le blocage
temps_debut_blocage = 0
derniere_progression = -1


def charger_status():
    """Charger l'état actuel depuis le fichier JSON."""
    try:
        with open(STATUS_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def obtenir_message_etape(step_index, total_steps, status):
    """Retourne un message clair selon l'étape actuelle."""
    etapes = {
        0: "Introduction - Définition du scrolaire",
        1: "Contexte historique Algérie (années 2000)",
        2: "Montée des réseaux sociaux (Facebook, Twitter)",
        3: "Vie quotidienne - Matin (routines, petites annonces)",
        4: "Vie quotidienne - Après-midi (travail, études)",
        5: "Vie quotidienne - Soirée (loisirs, famille)",
        6: "Plateformes favorites (WhatsApp, Instagram)",
        7: "Impact culturel et identité nationale",
        8: "Communautés virtuelles et forums",
        9: "Économie du scrolaire (influence, revenus)",
        10: "Défis éthiques et psychologiques",
        11: "Avenir - Nouveaux médias et technologies",
        12: "Témoignages - Voix d'Algériens scrolaires",
        13: "Recommandations et bonnes pratiques",
        14: "Conclusion et perspectives d'avenir",
        15: "Fin - Publication et diffusion",
    }
    etape_num = step_index + 1
    nom_etape = etapes.get(step_index, f"Étape {etape_num}")
    return f"═══ Étape {etape_num}/16 : {nom_etape} ═══"


def afficher_etat_clair(status, etat_blocage=False):
    """Afficher un résumé claire de l'étape en cours (SANS JSON)."""
    global temps_debut_blocage, derniere_progression

    if not status:
        print("\n⏳ AUCUN WORKFLOW EN COURS")
        print("   Le système est au repos en attente d'une tâche.")
        print("   👉 Pour démarrer : relancez la demande dans l'interface")
        return

    etat = status.get("status", "idle")
    etape_index = status.get("step_index", 0)
    total_etapes = status.get("total_steps", 16)
    progression = status.get("progress_percent", 0)
    message = status.get("message", "")
    agent_etat = status.get("agent_state", "idle")
    task_id = status.get("task_id", "inconnu")

    # Détection de blocage
    progression_actuelle = progression
    if derniere_progression != -1 and progression_actuelle <= derniere_progression:
        # Pas de progression depuis un moment
        if temps_debut_blocage == 0:
            temps_debut_blocage = time.time()
        temps_ecoule = time.time() - temps_debut_blocage
        blocage = temps_ecoule > TEMPS_MAX_SANS_PROGRESSION
    else:
        temps_debut_blocage = 0
        derniere_progression = progression_actuelle
        blocage = False

    # En-tête
    print("\n" + "═" * 70)

    # Titre de la tâche
    print(f"📋 TÂCHE : {task_id}")
    print(f"   {obtenir_message_etape(etape_index, total_etapes)}")

    # Barre de progression
    bar_len = 25
    filled_len = int(bar_len * progression_actuelle // 100)
    bar = "█" * filled_len + "░" * (bar_len - filled_len)
    pourcent = f"{progression_actuelle}%"

    print(f"\n📊 Progression : [{bar}] {pourcent}")

    # État principal
    print(f"\n⚡ État actuel : {etat.upper()}")

    # Message bloquage si applicable
    if blocage:
        mins = int(temps_ecoule // 60)
        secs = int(temps_ecoule % 60)
        print(f"\n⚠️  ATTENTION : Blocage détecté")
        print(f"   Temps sans avancement : {mins}:{secs:02d} min")
        print(f"   Que faire ?")
        print(f"   • Redémarrer la tâche")
        print(f"   • Vérifier la connexion")
        print(f"   • Réessaie dans quelques instants")
    else:
        # Message normal
        if message:
            print(f"\n💬 En cours : {message}")
        if agent_etat and agent_etat != "idle":
            print(f"🤖 Acteur : {agent_etat}")

    # Footer avec progression détaillée
    print(f"\n📈 Avancement : {progression_actuelle}/{total_etapes} étapes ({progression_actuelle/total_etapes*100:.1f}%)")

    # Footer selon l'état
    if etat == "completed":
        print("\n✅ Tâche TERMINÉE avec succès !")
        print("   Le fichier est prêt dans : shared/vie_scrolaire_algerie.md")
    elif etat == "error":
        print("\n❌ Tâche ERREUR détectée")
        print("   Vérifiez les logs ou réessayez")
    elif etat == "idle" and not blocage:
        print("\n⏸️  En attente - Aucune tâche active")

    print("═" * 70 + "\n")


def main():
    """Boucle principale d'affichage clair."""
    print("=== Moniteur de travail démarré ===")
    print("Lecture de shared/workflow_status.json toutes les 2s...")
    print("Aucun JSON ne s'affichera - seulement du texte clair 🇫🇷\n")

    while True:
        try:
            status = charger_status()

            # Détection du blocage
            if status and status.get("status") != "idle":
                progression = status.get("progress_percent", 0)
                etat = status.get("status")

                # Vérifier si on détecte un blocage
                if temps_debut_blocage == 0 and derniere_progression != -1:
                    # Première fois qu'on voit pas de progression
                    pass  # On va juste afficher

                afficher_etat_clair(status, blocage=(temps_debut_blocage > 0))

                # Si terminé, on sort
                if etat == "completed":
                    print("✅ Tâche terminée - Arrêt du moniteur")
                    break
            else:
                # Aucun workflow ou idle
                if time.time() - time.time() > 0:  # Just for the first run
                    afficher_etat_clair(status)

            time.sleep(2)

        except KeyboardInterrupt:
            print("\n\n⏹️  Arrêt par utilisateur")
            break
        except Exception as e:
            print(f"\n⚠️  Erreur affichage : {str(e)[:100]}")
            time.sleep(2)


if __name__ == "__main__":
    main()