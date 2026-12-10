"""Les temps de Wakil, étape par étape (S7) : où passe le temps d'un message, d'après ses traces OpenTelemetry.

1. Les questions de test du benchmark qui tiennent en un message partent vers /chat, une par une, par la vraie pile
   (agent, serveurs MCP, banque, Ollama), dans un ordre mélangé mais toujours le même. Chaque question ouvre une
   conversation neuve : aucune carte n'attend de réponse, donc aucune opération ne peut être confirmée.
2. Les traces de ces messages sont relues dans Phoenix : la durée de chaque message est découpée en étapes qui ne se
   recouvrent pas (LLM, FAQ, banque, aller-retour MCP, le reste), dont la somme redonne le total.
3. evals/performance/resultats/<etiquette>.json garde les nombres de chaque message, resultats.md les p50 et p95.

Lancer (depuis apps/agent-api, les services démarrés avec OTEL_EXPORTER_OTLP_ENDPOINT, Phoenix démarré, carte de Salma
active, PC libre) :
    uv run python ../../evals/performance/mesurer.py <etiquette> "<machine>"
Sans étiquette, réécrit seulement resultats.md à partir des passages enregistrés.
"""

import json
import os
import random
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import httpx

ICI = Path(__file__).resolve().parent
RACINE = ICI.parents[1]
RESULTATS = ICI / "resultats"
RAPPORT = ICI / "resultats.md"
sys.path.insert(0, str(RACINE / "evals" / "benchmark"))  # les questions, sans les copier

PORTAIL = os.environ.get("PORTAIL_API_URL", "http://127.0.0.1:8003")
AGENT = os.environ.get("AGENT_API_URL", "http://127.0.0.1:8001")
PHOENIX = os.environ.get("PHOENIX_URL", "http://127.0.0.1:6006")
SALMA = 1
DELAI = 300  # secondes : un message peut attendre qu'Ollama recharge un modèle
NOUVELLE_SESSION = 20  # messages : la session expire au bout de 30 minutes
ORDRE = 28  # la graine du mélange : le même ordre à chaque passage
RECHARGE = 1000  # ms : au-delà, Ollama a dû remettre le LLM en mémoire avant de répondre
ASSEZ_POUR_P95 = 20  # messages : en dessous, le p95 n'est guère que le plus lent

# Le parcours d'un message, reconnu à la case par laquelle il est passé.
PARCOURS = {
    "repondre_faq": "Question de FAQ",
    "preparer_operation": "Opération (jusqu'à la carte ou au refus)",
    "executer_outil": "Lecture du compte",
    "refuser": "Refus (aucun outil)",
    "saluer": "Salut ou politesse (sans LLM)",
    "remercier": "Salut ou politesse (sans LLM)",
}
# Les cases qui appellent un outil MCP : leur durée, moins la banque et la FAQ, est le prix de l'aller-retour.
CASES_A_OUTILS = ("verifier_carte", "executer_outil", "repondre_faq", "preparer_operation", "executer_operation")
# Les étapes d'un message : elles ne se recouvrent pas, et leur somme est la durée totale.
ETAPES = {
    "llm_ms": "LLM : choisir l'outil",
    "embeddings_ms": "FAQ : vecteur de la question (bge-m3)",
    "pgvector_ms": "FAQ : recherche de la fiche (pgvector)",
    "banque_ms": "Banque (bank-api et sa base)",
    "mcp_ms": "Aller-retour MCP (agent ↔ serveurs d'outils)",
    "reste_ms": "Graphe et mémoire de la conversation",
}


# --- Envoyer les messages -------------------------------------------------------------------------------------------


def questions() -> list[dict]:
    """Les questions du paquet « test » sans message avant elles, mélangées toujours de la même façon."""
    import questions as benchmark  # evals/benchmark/questions.py

    variables = [t["vars"] for t in benchmark.creer_tests()]
    retenues = [v for v in variables if v["paquet"] == "test" and v["avant"] == "[]"]
    random.Random(ORDRE).shuffle(retenues)
    return retenues


def ouvrir_session(http: httpx.Client) -> dict[str, str]:
    reponse = http.post(f"{PORTAIL}/session", json={"client_id": SALMA})
    reponse.raise_for_status()
    cookie = reponse.cookies["wakil_session"]
    http.cookies.clear()
    return {"Cookie": f"wakil_session={cookie}"}


def envoyer(http: httpx.Client, entetes: dict, conversation: str, texte: str) -> tuple[float, str]:
    """Envoie un message ; rend le temps ressenti (ms, jusqu'à la première réponse ou carte) et ce qui est arrivé.

    Au-delà du quota de messages par minute, agent-api répond 429 et dit combien attendre : on attend, sans compter."""
    while True:
        debut = time.perf_counter()
        with http.stream(
            "POST", f"{AGENT}/chat", json={"conversation_id": conversation, "texte": texte}, headers=entetes
        ) as flux:
            if flux.status_code == 429:
                attente = float(flux.headers.get("Retry-After", 5))
            else:
                flux.raise_for_status()
                ressenti, evenement = None, "rien"
                for ligne in flux.iter_lines():
                    if (
                        ressenti is None
                        and ligne.startswith("event: ")
                        and ligne[7:] in ("reponse", "confirmation", "erreur")
                    ):
                        ressenti, evenement = (time.perf_counter() - debut) * 1000, ligne[7:]
                return ressenti or (time.perf_counter() - debut) * 1000, evenement
        time.sleep(attente)


def jouer(prefixe: str) -> list[dict]:
    messages, entetes = [], {}
    a_poser = questions()
    with httpx.Client(timeout=DELAI) as http:
        for numero, q in enumerate(a_poser):
            if numero % NOUVELLE_SESSION == 0:
                entetes = ouvrir_session(http)
            conversation = f"{prefixe}-{numero:03d}"
            ressenti, evenement = envoyer(http, entetes, conversation, q["question"])
            messages.append(
                {
                    "conversation": conversation,
                    "categorie": q["categorie"],
                    "ressenti_ms": round(ressenti),
                    "evenement": evenement,
                }
            )
            print(f"{numero + 1}/{len(a_poser)} {ressenti / 1000:6.1f} s  {evenement:12} {q['categorie']}", flush=True)
    return messages


# --- Relire les traces dans Phoenix ---------------------------------------------------------------------------------


def lire_spans(depuis: str) -> list[dict]:
    spans, suite = [], None
    while True:
        parametres = {"start_time": depuis, "limit": 1000} | ({"cursor": suite} if suite else {})
        page = httpx.get(f"{PHOENIX}/v1/projects/default/spans", params=parametres, timeout=60)
        page.raise_for_status()
        spans += page.json()["data"]
        suite = page.json().get("next_cursor")
        if not suite:
            return spans


def traces_du_passage(spans: list[dict], prefixe: str) -> dict[str, list[dict]]:
    """Les spans de chaque message du passage, par conversation : la span du tour porte l'identifiant de conversation."""
    conversations = {
        s["context"]["trace_id"]: s["attributes"]["gen_ai.conversation.id"]
        for s in spans
        if s["name"] == "invoke_agent wakil" and s["attributes"].get("gen_ai.conversation.id", "").startswith(prefixe)
    }
    traces: dict[str, list[dict]] = {}
    for s in spans:
        if conversation := conversations.get(s["context"]["trace_id"]):
            traces.setdefault(conversation, []).append(s)
    return traces


def attendre_les_traces(depuis: str, prefixe: str, attendues: int) -> dict[str, list[dict]]:
    """Les services envoient leurs spans par lots, toutes les 5 secondes : on relit jusqu'à ce que rien ne change."""
    avant = -1
    for _ in range(30):
        time.sleep(6)
        traces = traces_du_passage(lire_spans(depuis), prefixe)
        total = sum(map(len, traces.values()))
        if len(traces) == attendues and total == avant:
            return traces
        avant = total
    raise SystemExit(f"Phoenix n'a que {len(traces)} traces sur {attendues} : les services envoient-ils leurs traces ?")


# --- Découper un message en étapes ----------------------------------------------------------------------------------


def duree(span: dict) -> float:
    debut, fin = (datetime.fromisoformat(span[c].replace("Z", "+00:00")) for c in ("start_time", "end_time"))
    return (fin - debut).total_seconds() * 1000


def decouper(spans: list[dict]) -> dict:
    """Une trace en nombres (millisecondes) : la durée du tour et de chaque étape, ce que dit Ollama, les tokens."""

    def total(condition) -> float:
        return sum(duree(s) for s in spans if condition(s))

    noms = {s["name"] for s in spans}
    tour = total(lambda s: s["name"] == "invoke_agent wakil")
    llm = [s for s in spans if s["name"].startswith("chat ")]
    embeddings = total(lambda s: s["name"].startswith("embeddings "))
    recherche = total(lambda s: s["name"] == "retrieval faq")
    # Les requêtes reçues par bank-api : celles dont la mère est l'appel d'un outil, dans mcp-tools.
    outils = {s["context"]["span_id"] for s in spans if s["name"].startswith("tools/call ")}
    banque = total(lambda s: s["parent_id"] in outils and s["name"].startswith(("GET /", "POST /")))
    cases = total(lambda s: s["name"] in CASES_A_OUTILS)
    temps_llm = sum(map(duree, llm))

    def ollama(nom: str) -> float:
        return sum(s["attributes"].get(nom) or 0 for s in llm)

    return {
        "parcours": next((texte for case, texte in PARCOURS.items() if case in noms), "Autre"),
        "total_ms": tour,
        "llm_ms": temps_llm,
        "embeddings_ms": embeddings,
        "pgvector_ms": recherche - embeddings,
        "banque_ms": banque,
        "mcp_ms": cases - banque - recherche,
        "reste_ms": tour - temps_llm - cases,
        "chargement_ms": ollama("wakil.ollama.chargement_ms"),
        "lecture_ms": ollama("wakil.ollama.lecture_ms"),
        "generation_ms": ollama("wakil.ollama.generation_ms"),
        "tokens_lus": ollama("gen_ai.usage.input_tokens"),
        "tokens_ecrits": ollama("gen_ai.usage.output_tokens"),
        "appels_mcp": sum(s["name"].startswith("MCP send ") for s in spans),
        "erreurs": sum(s["status_code"] == "ERROR" for s in spans),
    }


# --- Le rapport -----------------------------------------------------------------------------------------------------


def centile(valeurs: list[float], p: float) -> float:
    """Le p-ième centile, par interpolation entre les deux valeurs qui l'encadrent (comme NumPy par défaut)."""
    triees = sorted(valeurs)
    rang = (len(triees) - 1) * p / 100
    bas = int(rang)
    haut = min(bas + 1, len(triees) - 1)
    return triees[bas] + (triees[haut] - triees[bas]) * (rang - bas)


def lisible(ms: float) -> str:
    return f"{ms:.0f} ms" if ms < 1000 else f"{ms / 1000:.1f} s".replace(".", ",")


def pourcent(part: float) -> str:
    return f"{100 * part:.1f} %".replace(".", ",")


def colonnes(valeurs: list[float]) -> str:
    """« n | p50 | p95 | le plus lent » ; pas de p95 sur trop peu de messages."""
    if not valeurs:
        return "0 | – | – | –"
    p95 = lisible(centile(valeurs, 95)) if len(valeurs) >= ASSEZ_POUR_P95 else "–"
    return f"{len(valeurs)} | {lisible(centile(valeurs, 50))} | {p95} | {lisible(max(valeurs))}"


def section(passage: dict) -> list[str]:
    messages = passage["messages"]
    total = sum(m["total_ms"] for m in messages)
    avec_llm = [m for m in messages if m["llm_ms"]]
    prets = [m for m in avec_llm if m["chargement_ms"] < RECHARGE]
    recharges = [m for m in avec_llm if m["chargement_ms"] >= RECHARGE]
    lignes = [
        f"## Passage « {passage['etiquette']} »",
        "",
        f"{passage['date']} · {passage['machine']} · {len(messages)} messages · LLM rechargé "
        f"{len(recharges)} fois · {sum(m['erreurs'] > 0 for m in messages)} message(s) avec une erreur.",
        "",
        "### Ce que le client attend, selon sa demande",
        "",
        "| Demande | Messages | p50 | p95 | Le plus lent |",
        "|---|---|---|---|---|",
        f"| **Toutes** | {colonnes([m['ressenti_ms'] for m in messages])} |",
    ]
    for parcours, _ in Counter(m["parcours"] for m in messages).most_common():
        lignes.append(f"| {parcours} | {colonnes([m['ressenti_ms'] for m in messages if m['parcours'] == parcours])} |")
    lignes += [
        "",
        "### Où passe le temps",
        "",
        "Chaque étape sur les seuls messages qui passent par elle ; « part » : sa part du temps de tous les messages.",
        "",
        "| Étape | Messages | p50 | p95 | Le plus lent | Part |",
        "|---|---|---|---|---|---|",
    ]
    for cle, nom in ETAPES.items():
        valeurs = [m[cle] for m in messages if m[cle] > 0]
        lignes.append(f"| {nom} | {colonnes(valeurs)} | {pourcent(sum(m[cle] for m in messages) / total)} |")
    lignes += [
        "",
        "### Le LLM, selon qu'il est déjà en mémoire ou non",
        "",
        f"Rechargé : Ollama a mis plus de {RECHARGE / 1000:.0f} s à le remettre en mémoire avant de répondre.",
        "",
        "| | Messages | p50 | p95 | Le plus lent |",
        "|---|---|---|---|---|",
        f"| Déjà en mémoire : temps du LLM | {colonnes([m['llm_ms'] for m in prets])} |",
        f"| … dont lire le prompt | {colonnes([m['lecture_ms'] for m in prets])} |",
        f"| … dont écrire la réponse | {colonnes([m['generation_ms'] for m in prets])} |",
        f"| Rechargé : temps du LLM | {colonnes([m['llm_ms'] for m in recharges])} |",
        f"| … dont le chargement | {colonnes([m['chargement_ms'] for m in recharges])} |",
        "",
        f"Tokens par message : {centile([m['tokens_lus'] for m in avec_llm], 50):.0f} lus et "
        f"{centile([m['tokens_ecrits'] for m in avec_llm], 50):.0f} écrits (médianes). Échanges MCP par message : "
        f"{centile([m['appels_mcp'] for m in messages], 50):.0f} (médiane).",
        "",
    ]
    return lignes


def ecrire_rapport() -> None:
    passages = sorted((json.loads(f.read_text()) for f in RESULTATS.glob("*.json")), key=lambda p: p["date"])
    lignes = [
        "# Les temps de Wakil, étape par étape",
        "",
        "Généré par `evals/performance/mesurer.py` à partir des traces OpenTelemetry lues dans Phoenix ; ce que les "
        "chiffres veulent dire : [docs/observabilite.md](../../docs/observabilite.md). **p50** : la moitié des messages "
        f"vont plus vite ; **p95** : 95 sur 100 (affiché à partir de {ASSEZ_POUR_P95} messages).",
        "",
    ]
    for passage in passages:
        lignes += section(passage)
    RAPPORT.write_text("\n".join(lignes).rstrip() + "\n")


def main() -> None:
    if len(sys.argv) > 1:
        etiquette, machine = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "machine non précisée"
        depart = datetime.now(UTC)
        prefixe = f"mesure-{etiquette}-{depart:%Y%m%d%H%M%S}"
        messages = jouer(prefixe)
        traces = attendre_les_traces(depart.isoformat(), prefixe, len(messages))
        for m in messages:
            etapes = decouper(traces[m.pop("conversation")])
            m |= {cle: round(v) if isinstance(v, float) else v for cle, v in etapes.items()}
        passage = {
            "etiquette": etiquette,
            "date": f"{depart:%d/%m/%Y %H:%M} UTC",
            "machine": machine,
            "messages": messages,
        }
        RESULTATS.mkdir(exist_ok=True)
        (RESULTATS / f"{etiquette}.json").write_text(json.dumps(passage, ensure_ascii=False, indent=1) + "\n")
    ecrire_rapport()
    print(RAPPORT.read_text())


if __name__ == "__main__":
    main()
