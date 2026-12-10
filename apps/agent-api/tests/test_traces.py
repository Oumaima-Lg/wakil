"""Les traces de Wakil (app/traces.py) : ce qu'elles contiennent, et surtout ce qu'elles ne contiennent jamais.

Les spans sont gardées en mémoire (InMemorySpanExporter) au lieu de partir vers Phoenix : on peut lire chaque attribut.
"""

import json
import uuid

import pytest
from langchain_core.messages import AIMessage
from langgraph.types import Command
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from app import agent, outils, reponses, traces
from tests.sse import evenements
from tests.test_operations import FauxServeurMcp

EXPORTATEUR = InMemorySpanExporter()
RIB = "0117 8000 0012 3456 7890 1234"


@pytest.fixture(scope="module", autouse=True)
def fournisseur_en_memoire():
    """Le fournisseur de spans global ne se pose qu'une fois par processus (règle d'OpenTelemetry) : celui des tests."""
    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        fournisseur = TracerProvider()
        fournisseur.add_span_processor(SimpleSpanProcessor(EXPORTATEUR))  # chaque span, dès qu'elle se termine
        trace.set_tracer_provider(fournisseur)


@pytest.fixture
def spans():
    """Les spans terminées pendant le test, par nom."""
    EXPORTATEUR.clear()

    def lire():
        return {span.name: span for span in EXPORTATEUR.get_finished_spans()}

    return lire


def tout_le_texte(spans: dict) -> str:
    """Tout ce que les spans portent (attributs, événements), en un seul texte : pour y chercher une fuite."""
    morceaux = []
    for span in spans.values():
        morceaux.append(json.dumps(dict(span.attributes), ensure_ascii=False, default=str))
        morceaux += [json.dumps(dict(e.attributes or {}), ensure_ascii=False, default=str) for e in span.events]
        morceaux.append(span.status.description or "")
    return "\n".join(morceaux)


@pytest.fixture
def virement(faux_llm, monkeypatch):
    """Une demande de virement à Fatima, jusqu'à la carte « Wach nconfirmi ? » : le faux serveur MCP vérifie à blanc."""
    faux_llm("faire_virement", {"beneficiaire": "Fatima", "montant": 500})
    serveur = FauxServeurMcp()
    monkeypatch.setattr(outils, "appeler", serveur.appeler)
    return serveur


def test_chaque_case_du_tour_est_une_span_et_le_llm_est_dans_comprendre(faux_llm, tour, spans, monkeypatch):
    faux_llm("consulter_solde")
    monkeypatch.setitem(
        agent.OUTILS, "consulter_solde", (lambda client_id, arguments: {"solde": "2350.00"}, reponses.solde)
    )

    tour("chhal bqa f compte dyali ?")

    vues = spans()
    assert {"verifier_carte", "comprendre", "chat qwen3:4b-instruct", "executer_outil", "repondre"} <= set(vues)
    llm, comprendre = vues["chat qwen3:4b-instruct"], vues["comprendre"]
    assert llm.parent.span_id == comprendre.context.span_id  # l'appel au LLM se range sous sa case
    assert llm.attributes["gen_ai.operation.name"] == "chat"
    assert llm.attributes["gen_ai.request.model"] == "qwen3:4b-instruct"
    assert llm.attributes["gen_ai.request.temperature"] == 0
    assert llm.attributes["wakil.outils_choisis"] == ("consulter_solde",)
    assert comprendre.attributes["wakil.outil"] == "consulter_solde"
    assert comprendre.attributes["openinference.span.kind"] == "CHAIN"


def test_les_donnees_de_la_banque_n_entrent_jamais_dans_les_traces(virement, tour, spans):
    """Par défaut, aucun texte : ni le message du client, ni la réponse, ni ce que la banque a renvoyé."""
    etat = tour(f"sifet 500 DH l Fatima, RIB {RIB}")

    texte = tout_le_texte(spans())
    assert "Fatima" not in texte  # le bénéficiaire choisi par le LLM, ni dans le message ni dans les paramètres
    assert "Lahlou" not in texte  # son nom complet, trouvé par le serveur MCP
    assert "8633" not in texte  # son RIB masqué
    assert "1850" not in texte  # le nouveau solde de la vérification à blanc
    assert "0117" not in texte and "1234" not in texte  # le RIB écrit par le client
    assert "sifet" not in texte  # le message lui-même
    assert etat["operation"]["beneficiaire"] == "Fatima Lahlou"  # … alors que le tour, lui, les avait bien
    assert spans()["comprendre"].attributes["wakil.parametres"] == ("beneficiaire", "montant")  # les noms seulement


def test_en_mode_contenu_on_voit_le_message_et_le_choix_du_llm_chiffres_longs_masques(
    virement, tour, spans, monkeypatch
):
    monkeypatch.setenv("WAKIL_TRACES_CONTENU", "oui")

    tour(f"sifet 500 DH l Fatima, RIB {RIB}")

    vues = spans()
    llm = vues["chat qwen3:4b-instruct"]
    entree = json.loads(llm.attributes["gen_ai.input.messages"])
    sortie = json.loads(llm.attributes["gen_ai.output.messages"])
    assert entree[-1] == {"role": "user", "parts": [{"type": "text", "content": "sifet 500 DH l Fatima, RIB ****1234"}]}
    assert sortie[0]["parts"][0]["name"] == "faire_virement"
    assert sortie[0]["parts"][0]["arguments"] == {"beneficiaire": "Fatima", "montant": 500}
    assert "Banque Atlas Démo" in llm.attributes["gen_ai.system_instructions"]  # le prompt système
    texte = tout_le_texte(vues)
    assert "0117" not in texte  # le RIB, même en mode contenu
    assert "Lahlou" not in texte and "8633" not in texte and "1850" not in texte  # la banque, jamais


def test_la_carte_de_confirmation_n_est_pas_une_panne(virement, spans):
    conf = agent.config(1, str(uuid.uuid4()))
    agent.wakil.invoke(agent.nouveau_tour("sifet 500 DH l Fatima", 1), conf)

    attente = spans()["demander_confirmation"]
    assert attente.attributes["wakil.en_attente_du_client"] is True
    assert attente.status.status_code is not StatusCode.ERROR  # interrupt() arrête le graphe, sans erreur

    agent.wakil.invoke(Command(resume="oui"), conf)

    assert spans()["executer_operation"].attributes["wakil.issue"] == "faite"
    assert virement.vrais_appels  # le « oui » a bien fait partir le virement


def test_une_panne_est_notee_sans_son_message(tour, spans, monkeypatch):
    """Le message d'une erreur peut contenir des données (ici un solde) : seul son type entre dans la trace."""

    class LLMEnPanne:
        def invoke(self, messages):
            raise RuntimeError("solde 98765.43")

    monkeypatch.setattr(agent, "llm", LLMEnPanne())

    with pytest.raises(RuntimeError):
        tour("chhal bqa f compte dyali ?")

    vues = spans()
    for nom in ("chat qwen3:4b-instruct", "comprendre"):
        assert vues[nom].status.status_code is StatusCode.ERROR
        assert vues[nom].attributes["error.type"] == "RuntimeError"
    assert "98765" not in tout_le_texte(vues)


def test_les_durees_et_les_tokens_d_ollama_sont_notes(tour, spans, monkeypatch):
    class LLMAvecMesures:
        def invoke(self, messages):
            return AIMessage(
                content="",
                tool_calls=[{"name": "consulter_solde", "args": {}, "id": "1"}],
                usage_metadata={"input_tokens": 812, "output_tokens": 14, "total_tokens": 826},
                response_metadata={
                    "model_name": "qwen3:4b-instruct",
                    "done_reason": "stop",
                    "load_duration": 31_500_000_000,  # 31,5 s : le modèle était sorti de la mémoire
                    "prompt_eval_duration": 1_250_000_000,
                    "eval_duration": 400_000_000,
                },
            )

    monkeypatch.setattr(agent, "llm", LLMAvecMesures())
    monkeypatch.setitem(
        agent.OUTILS, "consulter_solde", (lambda client_id, arguments: {"solde": "2350.00"}, reponses.solde)
    )

    tour("chhal bqa f compte dyali ?")

    llm = spans()["chat qwen3:4b-instruct"].attributes
    assert (llm["gen_ai.usage.input_tokens"], llm["gen_ai.usage.output_tokens"]) == (812, 14)
    assert llm["gen_ai.response.finish_reasons"] == ("stop",)
    assert llm["wakil.ollama.chargement_ms"] == 31500.0
    assert (llm["wakil.ollama.lecture_ms"], llm["wakil.ollama.generation_ms"]) == (1250.0, 400.0)


def test_par_l_api_tout_le_tour_tient_dans_une_seule_trace(salma, faux_llm, spans, monkeypatch):
    """Le graphe tourne dans un autre fil que la requête /chat : sans la copie du contexte, ses spans formeraient une
    trace à part."""
    faux_llm("consulter_solde")
    monkeypatch.setitem(
        agent.OUTILS, "consulter_solde", (lambda client_id, arguments: {"solde": "2350.00"}, reponses.solde)
    )
    conversation = str(uuid.uuid4())

    reponse = salma.post("/chat", json={"conversation_id": conversation, "texte": "chhal bqa f compte dyali ?"})

    assert evenements(reponse)[-1] == ("fin", {})
    vues = spans()
    tour_ = vues["invoke_agent wakil"]
    assert tour_.attributes["gen_ai.conversation.id"] == conversation  # une conversation = une session dans Phoenix
    assert tour_.attributes["gen_ai.agent.name"] == "wakil"
    assert tour_.attributes["wakil.entree"] == "demande"
    assert tour_.attributes["wakil.outil"] == "consulter_solde"
    assert tour_.parent is not None  # rangé sous la span de la requête HTTP, créée par FastAPI
    assert len({span.context.trace_id for span in vues.values()}) == 1
    assert vues["comprendre"].parent.span_id == tour_.context.span_id


@pytest.mark.parametrize(
    ("texte", "masque"),
    [
        (f"RIB {RIB}", "RIB ****1234"),
        ("carte 4539148803436467 perdue", "carte ****6467 perdue"),
        ("appelle le 06.12.34.56.78", "appelle le ****5678"),
        ("sifet 5000 DH", "sifet 5000 DH"),  # un montant reste lisible
        ("facture de 456.78 DH", "facture de 456.78 DH"),
    ],
)
def test_masquer_ne_garde_que_les_4_derniers_chiffres_des_longs_numeros(texte, masque):
    assert traces.masquer(texte) == masque


def test_sans_adresse_aucun_envoi(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    avant = trace.get_tracer_provider()

    traces.activer("agent-api")

    assert trace.get_tracer_provider() is avant
