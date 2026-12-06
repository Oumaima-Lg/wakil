# Observabilité : les traces de Wakil

Une **trace** raconte un message du client à travers tous les services ; chaque étape est une **span**, avec son début,
sa durée et quelques attributs. C'est comme une pile d'appels Java, mais à travers le réseau : pour qu'une étape de
`bank-api` se range dans la trace commencée par `agent-api`, chaque appel transporte l'identifiant de la trace (l'en-tête
standard W3C `traceparent`, ou le `_meta` d'un appel MCP).

Les services produisent leurs spans avec [OpenTelemetry](https://opentelemetry.io/) et les envoient à
[Phoenix](https://github.com/Arize-ai/phoenix) (Arize, open source), qui les affiche. Pourquoi ces choix :
[ADR 0006](adr/0006-observabilite.md).

Une vraie trace (« chhal bqa f compte dyali ? », 29/11/2026, PC de 8 Go), simplifiée :

```text
POST /chat                                     3,9 s   agent-api (FastAPI)
└─ invoke_agent wakil         [AGENT]          3,9 s   agent-api : le tour, outil consulter_solde
   ├─ verifier_carte          [CHAIN]          0,1 s     (mode sécurité : la carte est-elle active ?)
   │  └─ tools/call consulter_cartes  [TOOL]            mcp-tools (SDK MCP)
   │     └─ GET /clients/{id_client}/cartes             bank-api (FastAPI)
   ├─ comprendre              [CHAIN]          3,5 s
   │  └─ chat qwen3:4b-instruct  [LLM]         3,5 s   1 686 tokens lus, 19 écrits → consulter_solde
   ├─ executer_outil          [CHAIN]          0,2 s
   │  └─ tools/call consulter_solde  [TOOL]             mcp-tools
   │     ├─ GET /clients/{id_client}/comptes            bank-api
   │     └─ GET /comptes/{compte_id}/solde              bank-api
   └─ repondre                [CHAIN]          0 s     (la phrase est écrite par le code)
```

## Voir les traces

```bash
docker compose --profile observabilite up -d phoenix
```

Puis, dans `.env`, `OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:6006`, et relancer les services (`uvx honcho start`, ou
le profil `images` : dans Docker, les services reçoivent l'adresse `http://phoenix:6006`). Les traces arrivent dans
Phoenix sur http://localhost:6006, projet « default » ; l'onglet **Sessions** range les messages par conversation.

Sans `OTEL_EXPORTER_OTLP_ENDPOINT`, aucun service n'envoie rien : c'est le réglage par défaut, et celui de la CI.

Phoenix est réglé pour la démo locale : il n'envoie rien à son éditeur (`PHOENIX_TELEMETRY_ENABLED=false`), efface les
traces après 7 jours, n'est ouvert que sur ce PC (127.0.0.1), et sans connexion pour cette raison
(`PHOENIX_ENABLE_AUTH=false`). Sur un serveur, il faudra la connexion et une clé d'API pour les services.

## Ce que contient une trace

| Span | Service | Créée par | Attributs utiles |
|---|---|---|---|
| `POST /chat`, `GET /comptes/{compte_id}/solde`… | agent-api, portail-api, bank-api | FastAPI (instrumentation intégrée) | route, statut HTTP ; jamais le corps ni les en-têtes |
| `invoke_agent wakil` | agent-api | `app/traces.py` | conversation (une session Phoenix), entrée (demande, réponse à la carte, bouton), outil, issue de l'opération |
| une span par case du graphe | agent-api | `traces.case` | outil, **noms** des paramètres, issue, `en_attente_du_client` (carte « Wach nconfirmi ? ») |
| `chat qwen3:4b-instruct` | agent-api | `traces.appeler_le_llm` | modèle, température, tokens lus et écrits, outils choisis, durées d'Ollama (chargement du modèle, lecture, génération) |
| `MCP send tools/call …`, `tools/call …` | agent-api, mcp-tools, rag-faq | SDK MCP (instrumentation intégrée) | nom de l'outil ; jamais ses arguments |
| `retrieval faq`, `embeddings bge-m3` | rag-faq | `app/faq.py` | fiche trouvée et son score, seuil, trouvée ou non ; jamais la question |

Les noms suivent les conventions OpenTelemetry pour l'IA générative (`gen_ai.*`) : Phoenix les traduit dans ses
propres types (AGENT, LLM, TOOL, RETRIEVER, EMBEDDING), et un autre outil pourrait les lire. Les étapes du graphe
portent en plus `openinference.span.kind = CHAIN`, la convention de Phoenix, car `gen_ai.*` n'a pas encore de nom pour
elles.

## Ce qui n'y entre jamais

Décision d'Oumaima (29/11/2026), en suivant la règle des conventions OpenTelemetry : le contenu des messages est
« opt-in ».

- **Jamais les données de la banque** : soldes, opérations, RIB, bénéficiaires, nouveau solde d'une vérification à
  blanc, texte des réponses de Wakil, texte des fiches de la FAQ. Les spans ne gardent que des noms (outil, case,
  fiche) et des nombres (durées, tokens, score).
- **Jamais le message d'une erreur**, seulement son type (`error.type`) : un message peut contenir un montant ou la
  réponse d'un serveur.
- **Le texte**, seulement avec `WAKIL_TRACES_CONTENU=oui`, en local, pour comprendre une erreur du LLM : le message du
  client, le prompt système, la conversation telle que le LLM la relit et les outils qu'il choisit, avec leurs
  paramètres. Les suites de 8 chiffres ou plus (RIB, numéro de carte, téléphone) y sont masquées : `****1234`. Le nom
  d'un bénéficiaire choisi par le LLM, lui, reste lisible dans ce mode.

C'est vérifié par des tests (`apps/agent-api/tests/test_traces.py`) : un virement à Fatima avec un RIB dans le message,
puis la recherche de « Fatima », « Lahlou », du RIB, du solde et du message dans tous les attributs de toutes les spans.
Et sur les vraies spans de Phoenix (29/11/2026, mode contenu) : ni solde, ni nom complet ou RIB du bénéficiaire, ni texte
de la FAQ, ni cookie de session, ni jeton JWT ; le RIB écrit par le client n'apparaît que masqué.

## Ce que les premières traces ont montré

Un seul essai (29/11/2026, PC de 8 Go, qwen3:4b-instruct et bge-m3 dans Ollama), donc des durées à confirmer sur
plus de messages, mais déjà des explications qui manquaient :

- **Le LLM lit 1 686 tokens à chaque message**, pour en écrire une vingtaine : surtout les descriptions des 11 outils.
  Le LLM a mis 2,7 et 3,5 s dans cet essai, l'essentiel d'un message ordinaire sur ce PC.
- **Une question de FAQ a pris 18 s, dont 15 s pour calculer le vecteur de la question** (`embeddings bge-m3`) : sur 8 Go,
  Ollama a dû décharger le LLM pour charger bge-m3. Le virement demandé juste après a attendu **23 s le rechargement du
  LLM** (`wakil.ollama.chargement_ms`). Jusqu'ici, c'était une supposition (voir le guide de développement) ; c'est
  maintenant mesuré.
- **Chaque appel d'outil ouvre une session MCP neuve** : `server/discover`, `tools/call`, puis `tools/list` (le SDK
  vérifie le schéma de la réponse). Une dizaine de millisecondes en local : sans effet aujourd'hui, à revoir si les
  services sont éloignés (Azure).

## Limites

- **Le site (Next.js) n'est pas tracé** : une trace commence à `portail-api` ou à `agent-api`.
- **Pas de coût en dollars** : les modèles tournent en local. Les traces donnent les tokens et les secondes ; le coût
  par conversation se mesurera sur Azure (secondes de processeur des Container Apps).
- **Les conventions `gen_ai.*` sont encore en développement** chez OpenTelemetry : leurs noms peuvent changer.
- **Une seule copie de Phoenix, en local**, avec sa base SQLite dans un volume Docker.

## Reproduire

```bash
cd apps/agent-api && uv run pytest tests/test_traces.py   # spans gardées en mémoire, sans Phoenix
cd apps/rag-faq && uv run pytest tests/test_traces.py
cd apps/mcp-tools && uv run pytest tests/test_traces.py   # le traceparent part vers bank-api
cd apps/portail-api && uv run pytest tests/test_traces.py
```
