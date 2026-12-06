"""Les traces de Wakil (OpenTelemetry), envoyées à Phoenix : docs/observabilite.md.

Une trace suit un message du client de service en service ; chaque étape est une « span » (sa durée et quelques
attributs). FastAPI crée la span de la requête /chat, le SDK MCP celles des appels d'outils ; ce fichier ajoute celles
de l'agent : le tour (un message), chaque case du graphe et l'appel au LLM (tokens, durées d'Ollama). Les noms suivent
les conventions OpenTelemetry pour l'IA générative (gen_ai.*), que Phoenix sait lire : un outil comme un autre pourrait
les afficher.

Ce que les spans contiennent est choisi ici, attribut par attribut (décision d'Oumaima, 29/11/2026) :
- jamais les données de la banque (soldes, RIB, opérations, bénéficiaires) ni les réponses de Wakil ;
- le texte (message du client, prompt, outils et paramètres choisis par le LLM) seulement si WAKIL_TRACES_CONTENU=oui,
  en local, pour comprendre une erreur du LLM ; les longues suites de chiffres (RIB, carte) y sont masquées. C'est la
  règle des conventions OpenTelemetry : le contenu des messages est « opt-in ».
Sans OTEL_EXPORTER_OTLP_ENDPOINT, rien n'est envoyé, et les spans ne coûtent presque rien.
"""

import functools
import json
import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from langchain_core.messages import AIMessage, AnyMessage, SystemMessage, ToolMessage
from langgraph.errors import GraphBubbleUp
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Span, SpanKind, StatusCode

traceur = trace.get_tracer("wakil.agent")


def activer(service: str) -> None:
    """Envoie les spans du service au collecteur OTLP (Phoenix), par lots et en arrière-plan : une requête n'attend
    jamais l'envoi de ses traces. L'adresse est lue dans OTEL_EXPORTER_OTLP_ENDPOINT (« /v1/traces » ajouté)."""
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    fournisseur = TracerProvider(resource=Resource.create({"service.name": service}))
    fournisseur.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(fournisseur)


def contenu() -> bool:
    """Le texte entre-t-il dans les traces ? Seulement avec WAKIL_TRACES_CONTENU=oui."""
    return os.environ.get("WAKIL_TRACES_CONTENU", "").strip().lower() == "oui"


# 8 chiffres ou plus, collés ou séparés par des espaces, points ou tirets : un RIB, un numéro de carte, un téléphone.
# Un montant (« 5000 », « 456.78 ») reste lisible.
LONGS_CHIFFRES = re.compile(r"\d(?:[ .-]?\d){7,}")


def masquer(texte: str) -> str:
    """« sifet l 0117 8000 0012 3456 7890 1234 » → « sifet l ****1234 » : seuls les 4 derniers chiffres restent."""
    return LONGS_CHIFFRES.sub(lambda m: "****" + re.sub(r"\D", "", m.group())[-4:], texte)


def _masquer_tout(valeur: Any) -> Any:
    """masquer() appliqué à chaque texte d'une valeur (les paramètres d'un outil, par exemple)."""
    if isinstance(valeur, str):
        return masquer(valeur)
    if isinstance(valeur, dict):
        return {cle: _masquer_tout(v) for cle, v in valeur.items()}
    if isinstance(valeur, list):
        return [_masquer_tout(v) for v in valeur]
    return valeur


def echec(span: Span, panne: BaseException) -> None:
    """Une étape a échoué : seulement le type de l'erreur, car son message pourrait contenir des données (un montant,
    la réponse d'un serveur)."""
    span.set_attribute("error.type", type(panne).__qualname__)
    span.set_status(StatusCode.ERROR)


# --- Le tour : un message du client, de son arrivée à la dernière réponse -------------------------------------------


@contextmanager
def tour(conversation_id: str, texte: str) -> Iterator[Span]:
    """La span d'un message du client (« invoke_agent wakil »), mère de toutes les autres. gen_ai.conversation.id range
    les messages d'une même conversation ensemble (une « session » dans Phoenix) : c'est l'identifiant tiré au hasard
    par le navigateur, pas celui du client."""
    attributs: dict[str, Any] = {
        "gen_ai.operation.name": "invoke_agent",
        "gen_ai.agent.name": "wakil",
        "gen_ai.conversation.id": conversation_id,
    }
    if contenu():
        attributs["gen_ai.input.messages"] = json.dumps([_texte("user", texte)], ensure_ascii=False)
    with traceur.start_as_current_span(
        "invoke_agent wakil", attributes=attributs, record_exception=False, set_status_on_exception=False
    ) as span:
        yield span


def noter_etape(span: Span, etape: dict) -> None:
    """Résume sur la span du tour ce qu'une étape du graphe a décidé : l'outil, ce qu'est devenue l'opération, et si le
    graphe attend la réponse du client (« Wach nconfirmi ? »)."""
    for noeud, ajout in etape.items():
        if noeud == "__interrupt__":
            span.set_attribute("wakil.en_attente_du_client", True)
        elif isinstance(ajout, dict):
            _noter(span, ajout)


# --- Les cases du graphe -------------------------------------------------------------------------------------------


def _noter(span: Span, sortie: dict) -> None:
    """Ce qu'une case dit d'elle-même sans aucune donnée du client : l'outil choisi et les NOMS de ses paramètres
    (jamais leurs valeurs), ce qu'est devenue l'opération, une panne. Jamais « resultat », « reponse » ni « messages »."""
    for cle in ("outil", "issue", "confirmation"):
        if isinstance(sortie.get(cle), str):
            span.set_attribute(f"wakil.{cle}", sortie[cle])
    if isinstance(sortie.get("arguments"), dict) and sortie["arguments"]:
        span.set_attribute("wakil.parametres", sorted(sortie["arguments"]))
    if isinstance(sortie.get("lectures"), list) and sortie["lectures"]:
        span.set_attribute("wakil.lectures", len(sortie["lectures"]))
    if sortie.get("erreur"):
        span.set_attribute("wakil.erreur", True)


def case(fonction: Callable[[dict], dict]) -> Callable[[dict], dict]:
    """Observe une case du graphe : une span à chaque passage, à son nom (« comprendre », « preparer_operation »…).

    interrupt() arrête le graphe par une exception (GraphBubbleUp) : ce n'est pas une panne, la case attend le client.
    openinference.span.kind = CHAIN : la convention de Phoenix pour une étape d'un enchaînement (les conventions
    gen_ai.* n'ont pas encore de nom pour les étapes d'un agent).
    """
    nom = fonction.__name__

    @functools.wraps(fonction)
    def observee(etat: dict) -> dict:
        with traceur.start_as_current_span(
            nom,
            attributes={"wakil.case": nom, "openinference.span.kind": "CHAIN"},
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            try:
                sortie = fonction(etat)
            except GraphBubbleUp:
                span.set_attribute("wakil.en_attente_du_client", True)
                raise
            except Exception as panne:
                echec(span, panne)
                raise
            if isinstance(sortie, dict):
                _noter(span, sortie)
            return sortie

    return observee


# --- L'appel au LLM -----------------------------------------------------------------------------------------------


def _texte(role: str, texte: str) -> dict:
    return {"role": role, "parts": [{"type": "text", "content": masquer(texte)}]}


def _message(message: AnyMessage) -> dict:
    """Un message de LangChain au format des conventions OpenTelemetry (rôle et « parties »), texte masqué."""
    if isinstance(message, ToolMessage):  # « Fait » ou « Échec » (voir agent.pour_le_llm) : jamais les données
        return {
            "role": "tool",
            "parts": [{"type": "tool_call_response", "id": message.tool_call_id, "response": str(message.content)}],
        }
    if isinstance(message, AIMessage) and message.tool_calls:
        return {"role": "assistant", "parts": _appels(message)}
    return _texte("assistant" if isinstance(message, AIMessage) else "user", str(message.content))


def _appels(message: AIMessage) -> list[dict]:
    return [
        {"type": "tool_call", "id": appel.get("id"), "name": appel["name"], "arguments": _masquer_tout(appel["args"])}
        for appel in message.tool_calls
    ]


def _entree_du_llm(messages: list[AnyMessage]) -> dict[str, str]:
    """Le prompt système et la conversation telle que le LLM la relit (voir agent.pour_le_llm), en mode contenu."""
    systeme = [str(m.content) for m in messages if isinstance(m, SystemMessage)]
    attributs = {
        "gen_ai.input.messages": json.dumps(
            [_message(m) for m in messages if not isinstance(m, SystemMessage)], ensure_ascii=False
        )
    }
    if systeme:
        attributs["gen_ai.system_instructions"] = json.dumps(
            [{"type": "text", "content": texte} for texte in systeme], ensure_ascii=False
        )
    return attributs


# Les durées qu'Ollama renvoie avec chaque réponse (en nanosecondes). Le chargement explique un premier message lent :
# le modèle était sorti de la mémoire.
DUREES_OLLAMA = {"load_duration": "chargement", "prompt_eval_duration": "lecture", "eval_duration": "generation"}


def _sortie_du_llm(reponse: AIMessage) -> dict[str, Any]:
    usage = reponse.usage_metadata or {}
    meta = reponse.response_metadata or {}
    attributs: dict[str, Any] = {"wakil.outils_choisis": [appel["name"] for appel in reponse.tool_calls]}
    if usage:
        attributs["gen_ai.usage.input_tokens"] = usage["input_tokens"]
        attributs["gen_ai.usage.output_tokens"] = usage["output_tokens"]
    if modele := meta.get("model_name") or meta.get("model"):
        attributs["gen_ai.response.model"] = modele
    if meta.get("done_reason"):
        attributs["gen_ai.response.finish_reasons"] = [meta["done_reason"]]
    for cle, nom in DUREES_OLLAMA.items():
        if isinstance(meta.get(cle), int):
            attributs[f"wakil.ollama.{nom}_ms"] = round(meta[cle] / 1e6, 1)
    if contenu():
        parties = _appels(reponse) if reponse.tool_calls else _texte("assistant", str(reponse.content))["parts"]
        attributs["gen_ai.output.messages"] = json.dumps(
            [{"role": "assistant", "parts": parties, "finish_reason": meta.get("done_reason") or "stop"}],
            ensure_ascii=False,
        )
    return attributs


def appeler_le_llm(llm, messages: list[AnyMessage], *, modele: str, temperature: float, jetons_max: int) -> AIMessage:
    """llm.invoke(messages) dans une span « chat <modèle> » : paramètres, tokens lus et écrits, outils choisis, durées
    d'Ollama ; en mode contenu, le prompt et la réponse (masqués)."""
    attributs: dict[str, Any] = {
        "gen_ai.operation.name": "chat",
        "gen_ai.provider.name": "ollama",
        "gen_ai.request.model": modele,
        "gen_ai.request.temperature": temperature,
        "gen_ai.request.max_tokens": jetons_max,
    }
    if contenu():
        attributs |= _entree_du_llm(messages)
    with traceur.start_as_current_span(
        f"chat {modele}",
        kind=SpanKind.CLIENT,
        attributes=attributs,
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            reponse = llm.invoke(messages)
        except Exception as panne:
            echec(span, panne)
            raise
        span.set_attributes(_sortie_du_llm(reponse))
        return reponse
