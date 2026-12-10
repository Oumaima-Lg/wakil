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

## Combien de temps prend un message, et pourquoi

Les 108 questions de test du benchmark qui tiennent en un message, une par conversation, par la vraie pile, deux fois de
suite dans les mêmes conditions (10/12/2026, PC portable sur secteur : Intel i7-1365U, 8 Go de mémoire pour WSL, carte
graphique de 4 Go) : **avant** puis **après** le passage de bge-m3 sur le processeur. Les 108 messages ont suivi le même
chemin dans les deux passages. **p50** : la moitié des messages vont plus vite ; **p95** : 95 sur 100. Tableaux complets :
[evals/performance/resultats.md](../evals/performance/resultats.md).

| Demande | Messages | p50 avant | p50 après | p95 avant | p95 après |
|---|---|---|---|---|---|
| **Toutes** | 108 | 3,6 s | **2,6 s** | 12,7 s | **8,3 s** |
| Lecture du compte | 67 | 2,8 s | 2,4 s | 11,9 s | 4,2 s |
| Opération (jusqu'à la carte ou au refus de la banque) | 18 | 4,1 s | 3,6 s | – | – |
| Refus (aucun outil choisi) | 15 | 8,4 s | 7,5 s | – | – |
| Question de FAQ | 8 | 9,4 s | 2,5 s | – | – |

Les 108 messages ont pris 569 s avant, **364 s après (−36 %)**. Le message le plus lent est passé de 26,0 s à 10,9 s.

| Où passe le temps (après) | p50 | p95 | Part du temps total |
|---|---|---|---|
| LLM : choisir l'outil | 2,4 s | 8,1 s | 92,5 % |
| Aller-retour MCP | 188 ms | 338 ms | 5,6 % |
| Graphe et mémoire de la conversation | 30 ms | 39 ms | 0,9 % |
| FAQ : vecteur de la question (bge-m3), 8 messages | 211 ms | – | 0,5 % |
| Banque | 12 ms | 35 ms | 0,5 % |
| FAQ : recherche de la fiche (pgvector), 8 messages | 4 ms | – | moins de 0,1 % |

Notre code (banque, graphe, MCP, pgvector) prend moins de 8 % du temps : l'optimiser ne changerait presque rien pour le
client. Les modèles prennent le reste, et les traces y ont montré deux gaspillages.

**1. Corrigé : les deux modèles se chassaient de la carte graphique (24 % du temps avant).** Chaque question de FAQ
chargeait bge-m3 (7,0 s en médiane), ce qui en chassait le LLM : le message suivant, quel qu'il soit, attendait son
rechargement. C'est arrivé après les 8 questions de FAQ, sans exception. Le journal d'Ollama donne la cause : 2,7 Gio
nécessaires, 2,6 libres sur la carte graphique, alors que la mémoire du PC en a 4,5. Il manquait 0,1 Gio. **Correction**
(`apps/rag-faq/app/faq.py`) : bge-m3 tourne sur le processeur (`num_gpu=0`), où lire une phrase courte prend 0,2 s. Les deux
modèles restent chargés : 0 rechargement au lieu de 9. Les vecteurs ne changent pas (similarité 0,9999995), ni la qualité de
la FAQ (71 % de bonnes fiches en premier). Une question de FAQ passe de 9,4 à 2,5 s, et le message qui la suit de 12,4 à
3,1 s. Les 92 autres messages vont aussi un peu plus vite (3,2 → 2,7 s), sans que les traces en donnent la raison.

**2. Pas encore corrigé : 26 % du temps sert à écrire des refus que personne ne lit.** Quand le LLM ne choisit aucun outil,
il rédige un texte (83 tokens en médiane, 7 refus sur 15 jusqu'à la limite de 100) que le code jette pour répondre sa phrase
fixe. **Piste** : arrêter le LLM dès qu'il commence une phrase au lieu d'un appel d'outil ; à vérifier avec le benchmark,
car elle touche à son choix. Et 6 des 15 refus étaient des questions de FAQ.

À retenir aussi : le LLM lit 1 688 tokens par message (surtout les descriptions des 11 outils) en 0,5 s, mais met 1,7 s à
en écrire une vingtaine. Il écrit lentement (12 tokens par seconde), et n'est qu'aux trois quarts dans la carte graphique.

**Corrections de cette page.** Après le premier essai (4 messages, 29/11/2026), elle accusait les 8 Go de mémoire du PC et
la lecture du prompt, et estimait MCP à une dizaine de millisecondes : la mesure a démenti les trois. Un passage du
06/12/2026 (p50 3,8 s, p95 13,3 s) a été remplacé par ces deux passages : le PC était peut-être sur batterie, ce qui fait
baisser la fréquence de la carte graphique (vu pendant un passage de contrôle, abandonné pour cette raison).

## Limites

- **Une machine, un passage par réglage** : ces temps ne valent que pour ce PC, sur secteur. Sur Azure, sans carte graphique, tout changera.
- **Aucune opération confirmée** : la mesure s'arrête à la carte « Wach nconfirmi ? », pour ne pas toucher aux comptes. Et 8
  questions de FAQ ou 15 refus sont trop peu pour un p95.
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
