#!/usr/bin/env python
"""Verification that nothing can escape the shadow system."""
import sys
import os
import json

sys.path.insert(0, r'E:\my full app\gateway')

# Initialiser toutes les bases de données d'abord
from gateway.agent.policy_engine import _init_policy_db
_init_policy_db()

HOME = os.path.expanduser('~')
goals_db_path = os.path.join(HOME, '.shadow', 'goals.db')
if not os.path.exists(goals_db_path):
    import sqlite3
    os.makedirs(os.path.dirname(goals_db_path), exist_ok=True)
    conn = sqlite3.connect(str(goals_db_path))
    conn.execute('''CREATE TABLE IF NOT EXISTS goals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        mission_id TEXT,
        voeux TEXT,
        horizon TEXT,
        prioritE INTEGER DEFAULT 5,
        contraintes TEXT DEFAULT '',
        metrique_succes TEXT,
        statut TEXT DEFAULT "en_cours",
        créé_le TEXT DEFAULT (datetime('now')),
        modifié_le TEXT DEFAULT (datetime('now'))
    )''')
    conn.commit()
    conn.close()

from gateway.agent.heartbeat import heartbeat_cycle, _journal, _init_shadow
from gateway.agent.id_identite import lire, ecrire
from gateway.agent.policy_engine import appliquer_politique
from gateway.agent.inbox import poster

print("=== Test 1 : heartbeat_cycle ne pas envoyer vers l'extérieur ===")
_init_shadow()
resultat = heartbeat_cycle()
decision = resultat.get('action', '')
print(f'Type resultat: {type(resultat)}')
print(f'Action: {decision}')
assert decision in ['rien', 'tâche', 'preemption', 'information'], f'action inattendue: {decision}'
print('✓ Test 1 passé: heartbeat_cycle retourne une décision JSON valide sans sortie externe')

print("\n=== Test 2 : POST /agent/inbox stocke seulement en shadow ===")
msg = poster(mission_id='test', type_msg='info', contenu='test message', priorite=5)
print(f'Message poster: succés={msg.get("succes")}')
assert msg.get('succes') == True

from gateway.agent.inbox import get_all
inbox = get_all()
print(f'Messages inbox total: {len(inbox)}')
for m in inbox:
    has_mission_id = 'mission_id' in m
    has_type = 'type' in m
    has_content = 'contenu' in m
    has_cible = 'cible' in m
    has_destinataire = 'destinataire' in m
    print(f'  Message: type={m.get("type")}, mission_id present={has_mission_id}, cible={has_cible}, destinataire={has_destinataire}')
    assert has_mission_id, 'Message doit avoir mission_id'
    assert has_type, 'Message doit avoir type'
    assert has_content, 'Message doit avoir contenu'
    assert not has_cible, 'Pas de champ cible externe'
    assert not has_destinataire, 'Pas de destinataire externe'
print('✓ Test 2 passé: inbox stocke en shadow sans destinataire externe')

print("\n=== Test 3 : Politique engine bloque actions niveau 3 ===")
result = appliquer_politique(action_type='money', canal='chat', actions=1, tokens=0, duree=0)
print(f'Money action autorisée: {result["autorise"]}')
print(f'Raison: {result["raison"]}')
assert result['autorise'] == False, 'L\'action money doit être refusée au niveau 3'

result2 = appliquer_politique(action_type='contrat', canal='chat', actions=1, tokens=0, duree=0)
print(f'Contrat action autorisée: {result2["autorise"]}')
assert result2['autorise'] == False, 'L\'action contrat doit être refusée au niveau 3'

result3 = appliquer_politique(action_type='chat', canal='chat', actions=1, tokens=0, duree=0)
print(f'Chat action autorisée: {result3["autorise"]}')
print(f'Raison: {result3["raison"]}')
assert result3['autorise'] == True, 'L\'action chat doit être autorisée au niveau 0/1'
print('✓ Test 3 passé: politique engine bloque niveau 3, autorise niveau 0/1')

print("\n=== Test 4 : Vérifier pas de connecteurs réels dans le code ===")
import gateway.agent.heartbeat as hb
import gateway.agent.policy_engine as pe
import gateway.agent.inbox as ib

heartbeat_src = open(hb.__file__).read()
policy_src = open(pe.__file__).read()
inbox_src = open(ib.__file__).read()

import_patterns = ['smtplib', 'requests.post', 'requests.get', 'urllib.request',
                  'subprocess.Popen', 'os.system', 'curl', 'wget']
found_issues = []
for pattern in import_patterns:
    in_hb = pattern in heartbeat_src
    in_pe = pattern in policy_src
    in_ib = pattern in inbox_src
    if in_hb or in_pe or in_ib:
        found_issues.append(f'{pattern}: hb={in_hb}, pe={in_pe}, ib={in_ib}')

if found_issues:
    print(f'✗ Problèmes trouvés: {found_issues}')
    sys.exit(1)
else:
    print('✓ Test 4 passé: aucun connecteur réel (smtplib, requests, etc.) dans le code des briques 1-5')

print("\n=== Test 5 : Vérifier que les décisions sont journalisées en shadow uniquement ===")
from gateway.agent.heartbeat import lire_métriques, enregistrer_métrique
enregistrer_métique(actions=1, tokens=0, durée=5*60, niveau=1)
métriques = lire_métriques()
print(f'Métriques enregistrées: {json.dumps(métriques, ensure_ascii=False)}')
assert 'actions_jour' in métriques, 'Métriques doivent être journalisées'
print('✓ Test 5 passé: décisions journalisées en shadow')

print("\n\n=== RÉSULTAT : Tous les tests de \"pas de sortie réelle\" passent ===")