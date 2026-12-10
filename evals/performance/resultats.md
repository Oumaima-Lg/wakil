# Les temps de Wakil, étape par étape

Généré par `evals/performance/mesurer.py` à partir des traces OpenTelemetry lues dans Phoenix ; ce que les chiffres veulent dire : [docs/observabilite.md](../../docs/observabilite.md). **p50** : la moitié des messages vont plus vite ; **p95** : 95 sur 100 (affiché à partir de 20 messages).

## Passage « avant »

10/12/2026 15:06 UTC · PC portable sur secteur : Intel i7-1365U, 8 Go de mémoire pour WSL, carte graphique RTX A500 de 4 Go ; bge-m3 sur la carte graphique · 108 messages · LLM rechargé 9 fois · 0 message(s) avec une erreur.

### Ce que le client attend, selon sa demande

| Demande | Messages | p50 | p95 | Le plus lent |
|---|---|---|---|---|
| **Toutes** | 108 | 3,6 s | 12,7 s | 26,0 s |
| Lecture du compte | 67 | 2,8 s | 11,9 s | 12,9 s |
| Opération (jusqu'à la carte ou au refus) | 18 | 4,1 s | – | 12,2 s |
| Refus (aucun outil) | 15 | 8,4 s | – | 26,0 s |
| Question de FAQ | 8 | 9,4 s | – | 18,5 s |

### Où passe le temps

Chaque étape sur les seuls messages qui passent par elle ; « part » : sa part du temps de tous les messages.

| Étape | Messages | p50 | p95 | Le plus lent | Part |
|---|---|---|---|---|---|
| LLM : choisir l'outil | 108 | 2,9 s | 11,8 s | 25,8 s | 83,1 % |
| FAQ : vecteur de la question (bge-m3) | 8 | 7,0 s | – | 15,3 s | 11,4 % |
| FAQ : recherche de la fiche (pgvector) | 8 | 37 ms | – | 73 ms | 0,1 % |
| Banque (bank-api et sa base) | 108 | 13 ms | 39 ms | 239 ms | 0,4 % |
| Aller-retour MCP (agent ↔ serveurs d'outils) | 108 | 222 ms | 422 ms | 575 ms | 4,2 % |
| Graphe et mémoire de la conversation | 108 | 33 ms | 124 ms | 502 ms | 1,0 % |

### Le LLM, selon qu'il est déjà en mémoire ou non

Rechargé : Ollama a mis plus de 1 s à le remettre en mémoire avant de répondre.

| | Messages | p50 | p95 | Le plus lent |
|---|---|---|---|---|
| Déjà en mémoire : temps du LLM | 99 | 2,7 s | 8,3 s | 11,1 s |
| … dont lire le prompt | 99 | 626 ms | 1,1 s | 1,5 s |
| … dont écrire la réponse | 99 | 2,0 s | 7,5 s | 10,3 s |
| Rechargé : temps du LLM | 9 | 12,3 s | – | 25,8 s |
| … dont le chargement | 9 | 7,6 s | – | 11,1 s |

Tokens par message : 1688 lus et 20 écrits (médianes). Échanges MCP par message : 6 (médiane).

## Passage « apres »

10/12/2026 15:16 UTC · PC portable sur secteur : Intel i7-1365U, 8 Go de mémoire pour WSL, carte graphique RTX A500 de 4 Go ; bge-m3 sur le processeur · 108 messages · LLM rechargé 0 fois · 0 message(s) avec une erreur.

### Ce que le client attend, selon sa demande

| Demande | Messages | p50 | p95 | Le plus lent |
|---|---|---|---|---|
| **Toutes** | 108 | 2,6 s | 8,3 s | 10,9 s |
| Lecture du compte | 67 | 2,4 s | 4,2 s | 4,9 s |
| Opération (jusqu'à la carte ou au refus) | 18 | 3,6 s | – | 4,6 s |
| Refus (aucun outil) | 15 | 7,5 s | – | 10,9 s |
| Question de FAQ | 8 | 2,5 s | – | 2,9 s |

### Où passe le temps

Chaque étape sur les seuls messages qui passent par elle ; « part » : sa part du temps de tous les messages.

| Étape | Messages | p50 | p95 | Le plus lent | Part |
|---|---|---|---|---|---|
| LLM : choisir l'outil | 108 | 2,4 s | 8,1 s | 10,7 s | 92,5 % |
| FAQ : vecteur de la question (bge-m3) | 8 | 211 ms | – | 392 ms | 0,5 % |
| FAQ : recherche de la fiche (pgvector) | 8 | 4 ms | – | 12 ms | 0,0 % |
| Banque (bank-api et sa base) | 108 | 12 ms | 35 ms | 107 ms | 0,5 % |
| Aller-retour MCP (agent ↔ serveurs d'outils) | 108 | 188 ms | 338 ms | 490 ms | 5,6 % |
| Graphe et mémoire de la conversation | 108 | 30 ms | 39 ms | 45 ms | 0,9 % |

### Le LLM, selon qu'il est déjà en mémoire ou non

Rechargé : Ollama a mis plus de 1 s à le remettre en mémoire avant de répondre.

| | Messages | p50 | p95 | Le plus lent |
|---|---|---|---|---|
| Déjà en mémoire : temps du LLM | 108 | 2,4 s | 8,1 s | 10,7 s |
| … dont lire le prompt | 108 | 528 ms | 850 ms | 1,3 s |
| … dont écrire la réponse | 108 | 1,7 s | 7,4 s | 9,9 s |
| Rechargé : temps du LLM | 0 | – | – | – |
| … dont le chargement | 0 | – | – | – |

Tokens par message : 1688 lus et 20 écrits (médianes). Échanges MCP par message : 6 (médiane).
