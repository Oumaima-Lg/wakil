# ADR 0006 — L'observabilité : OpenTelemetry et Phoenix, le contenu des messages seulement sur demande

- **Statut** : acceptée
- **Date** : 29/11/2026

## Contexte

Jusqu'ici, on savait ce que Wakil répondait, pas pourquoi un message prenait 3 s ou 80 s, ni où : le LLM, le serveur
MCP, la banque, le modèle d'embeddings ? Les recruteurs attendent des systèmes « observables », et le plan de S7 prévoit
les traces de l'agent, les tokens et la latence par étape. Trois contraintes :

- **les modèles et les données restent sur la machine** (ADR 0003) : pas d'outil d'observabilité hébergé ailleurs ;
- **conçu comme si les données étaient réelles** (règle 5) : les traces ne doivent pas devenir une copie des comptes ;
- **le PC n'a que 8 Go**, déjà partagés entre Ollama, Docker et l'éditeur.

## Décision

1. **OpenTelemetry** dans les cinq services Python, et **Phoenix** (Arize, open source, une image Docker) pour les
   afficher, en local (profil `observabilite`, port 6006 ouvert sur 127.0.0.1 seulement).
2. **D'abord l'instrumentation intégrée** : FastAPI (≥ 0.146) crée la span de chaque requête, le SDK MCP (v2.3) celles
   des appels d'outils et transmet le `traceparent` dans le `_meta` de l'appel. Chaque service n'ajoute qu'une fonction
   `traces.activer()`, et `mcp-tools` et `portail-api` une ligne pour transmettre le `traceparent` à `bank-api`.
3. **Nos propres spans seulement là où il faut comprendre l'agent** : le tour, chaque case du graphe, l'appel au LLM
   (tokens, durées d'Ollama), la recherche dans la FAQ. Avec les noms des conventions OpenTelemetry pour l'IA
   générative (`gen_ai.*`), que Phoenix traduit dans ses propres types depuis sa version 15.10.
4. **Le contenu des messages est « opt-in »** (choix d'Oumaima) : par défaut, des noms et des nombres seulement ; avec
   `WAKIL_TRACES_CONTENU=oui`, en local, le message du client et le choix du LLM, chiffres longs masqués. Les données de
   la banque n'entrent jamais dans une trace, dans aucun mode.

## Pourquoi

- **Plutôt que LangSmith** (le service de LangChain) : hébergé, donc les conversations quitteraient la machine.
- **Plutôt que Langfuse auto-hébergé** : complet, mais il demande aussi ClickHouse, Redis et un stockage objet ; trop
  lourd pour 8 Go. Phoenix tient en un conteneur avec une base SQLite.
- **Plutôt que l'instrumentation automatique de LangChain** (OpenInference) : elle range l'état entier du graphe dans
  chaque span, résultats de la banque compris. On peut cacher toutes les entrées et sorties, mais pas choisir attribut
  par attribut. Nos spans, elles, ne contiennent que ce qui est écrit dans `app/traces.py`, et des tests le vérifient.
- **Plutôt que Jaeger** : il affiche des traces, mais ne sait rien d'un LLM (tokens, messages, outils).
- **Les conventions `gen_ai.*` plutôt que celles de Phoenix** : les traces restent lisibles par un autre outil (Azure
  Monitor, par exemple), même si ces conventions sont encore en développement.

## Conséquences

- **Le graphe tourne dans un autre fil que la requête `/chat`** : il reçoit une copie du contexte
  (`contextvars.copy_context()`), sinon ses spans formeraient une trace à part. Un test le vérifie.
- **Une erreur n'entre dans une trace que par son type**, jamais par son message.
- **Phoenix tourne sans connexion**, parce qu'il n'est joignable que depuis le PC. Sur un serveur (S7), il faudra
  `PHOENIX_ENABLE_AUTH`, un `PHOENIX_SECRET` dans Key Vault et une clé d'API dans `OTEL_EXPORTER_OTLP_HEADERS`.
- **Les traces ont déjà servi** (108 messages, 10/12/2026) : elles ont montré qu'un quart du temps passait à échanger le
  LLM et bge-m3 dans une carte graphique de 4 Go. bge-m3 sur le processeur : p50 de 3,6 à 2,6 s, p95 de 12,7 à 8,3 s.
  Reste un quart du temps à écrire des refus que le code jette ([docs/observabilite.md](../observabilite.md)).
- Reste à faire : le coût en dollars par conversation, qui ne se mesurera que sur Azure.
