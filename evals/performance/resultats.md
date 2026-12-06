# Les temps de Wakil, étape par étape

Généré par `evals/performance/mesurer.py` à partir des traces OpenTelemetry lues dans Phoenix ; ce que les chiffres veulent dire : [docs/observabilite.md](../../docs/observabilite.md). **p50** : la moitié des messages vont plus vite ; **p95** : 95 sur 100 (affiché à partir de 20 messages).

## Passage « actuel »

06/12/2026 20:54 UTC · PC portable : Intel i7-1365U, 8 Go de mémoire pour WSL, carte graphique RTX A500 de 4 Go · 108 messages · LLM rechargé 9 fois · 0 message(s) avec une erreur.

### Ce que le client attend, selon sa demande

| Demande | Messages | p50 | p95 | Le plus lent |
|---|---|---|---|---|
| **Toutes** | 108 | 3,8 s | 13,3 s | 21,2 s |
| Lecture du compte | 67 | 3,1 s | 13,0 s | 15,4 s |
| Opération (jusqu'à la carte ou au refus) | 18 | 4,2 s | – | 13,9 s |
| Refus (aucun outil) | 15 | 8,2 s | – | 21,2 s |
| Question de FAQ | 8 | 11,3 s | – | 12,6 s |

### Où passe le temps

Chaque étape sur les seuls messages qui passent par elle ; « part » : sa part du temps de tous les messages.

| Étape | Messages | p50 | p95 | Le plus lent | Part |
|---|---|---|---|---|---|
| LLM : choisir l'outil | 108 | 3,1 s | 12,9 s | 21,0 s | 82,5 % |
| FAQ : vecteur de la question (bge-m3) | 8 | 8,4 s | – | 10,3 s | 11,8 % |
| FAQ : recherche de la fiche (pgvector) | 8 | 8 ms | – | 30 ms | 0,0 % |
| Banque (bank-api et sa base) | 108 | 14 ms | 33 ms | 78 ms | 0,3 % |
| Aller-retour MCP (agent ↔ serveurs d'outils) | 108 | 246 ms | 426 ms | 494 ms | 4,6 % |
| Graphe et mémoire de la conversation | 108 | 41 ms | 52 ms | 69 ms | 0,7 % |

### Le LLM, selon qu'il est déjà en mémoire ou non

Rechargé : Ollama a mis plus de 1 s à le remettre en mémoire avant de répondre.

| | Messages | p50 | p95 | Le plus lent |
|---|---|---|---|---|
| Déjà en mémoire : temps du LLM | 99 | 3,0 s | 8,2 s | 11,1 s |
| … dont lire le prompt | 99 | 701 ms | 1,0 s | 1,9 s |
| … dont écrire la réponse | 99 | 2,1 s | 7,7 s | 10,1 s |
| Rechargé : temps du LLM | 9 | 13,6 s | – | 21,0 s |
| … dont le chargement | 9 | 8,8 s | – | 10,0 s |

Tokens par message : 1688 lus et 20 écrits (médianes). Échanges MCP par message : 6 (médiane).
