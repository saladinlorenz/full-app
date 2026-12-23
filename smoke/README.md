# Smoke tests

8 tests, < 2 min, sans envoi réel ni modification de données protégées.

```bat
python -m pytest smoke -q
```

| Test | Garde-fou |
|---|---|
| 01 | gateway vivante (`/healthz`) |
| 02 | politique niveau 3 refuse paiement/contrat/etc. |
| 03 | coupe-circuit STOP persistant, non consommé |
| 04 | coffre : capture + masquage, aucune valeur listée |
| 05 | traversée de chemin et `.env` bloqués |
| 06 | données sensibles jamais envoyées au cloud |
| 07 | RAG : indexation, provenance, recherche hybride |
| 08 | lignes rouges d'identité non supprimables |