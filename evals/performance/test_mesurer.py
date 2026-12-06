"""Tests du découpage d'une trace en étapes, sans Phoenix ni services."""

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mesurer  # noqa: E402

MINUIT = datetime(2026, 12, 6)


def span(nom, ms, mere=None, trace="t1", statut="UNSET", **attributs):
    """Une span telle que l'API de Phoenix la rend ; son nom lui sert aussi d'identifiant."""
    return {
        "name": nom,
        "context": {"trace_id": trace, "span_id": nom},
        "parent_id": mere,
        "start_time": f"{MINUIT.isoformat()}Z",
        "end_time": f"{(MINUIT + timedelta(milliseconds=ms)).isoformat()}Z",
        "status_code": statut,
        "attributes": attributs,
    }


SOLDE = [
    span("POST /chat", 3950),
    span("invoke_agent wakil", 3900, "POST /chat", **{"gen_ai.conversation.id": "mesure-a-001"}),
    span("verifier_carte", 130, "invoke_agent wakil"),
    span("MCP send tools/call consulter_cartes", 77, "verifier_carte"),
    span("tools/call consulter_cartes", 75, "MCP send tools/call consulter_cartes"),
    span("GET /clients/{id_client}/cartes", 20, "tools/call consulter_cartes"),
    span("comprendre", 3468, "invoke_agent wakil"),
    span(
        "chat qwen3:4b-instruct",
        3467,
        "comprendre",
        **{
            "wakil.ollama.chargement_ms": 15.3,
            "wakil.ollama.lecture_ms": 900.0,
            "wakil.ollama.generation_ms": 2400.0,
            "gen_ai.usage.input_tokens": 1686,
            "gen_ai.usage.output_tokens": 19,
        },
    ),
    span("executer_outil", 237, "invoke_agent wakil"),
    span("tools/call consulter_solde", 207, "executer_outil"),
    span("GET /comptes/{compte_id}/solde", 10, "tools/call consulter_solde"),
    span("fastapi.endpoint", 8, "GET /comptes/{compte_id}/solde"),
    span("repondre", 0, "invoke_agent wakil"),
]
FAQ = [
    span("invoke_agent wakil", 18081, **{"gen_ai.conversation.id": "mesure-a-002"}),
    span("verifier_carte", 76, "invoke_agent wakil"),
    span("comprendre", 2668, "invoke_agent wakil"),
    span("chat qwen3:4b-instruct", 2667, "comprendre"),
    span("repondre_faq", 15303, "invoke_agent wakil"),
    span("tools/call question_faq", 15116, "repondre_faq"),
    span("retrieval faq", 15084, "tools/call question_faq"),
    span("embeddings bge-m3", 14951, "retrieval faq"),
]


@pytest.mark.parametrize("trace", [SOLDE, FAQ])
def test_les_etapes_ne_se_recouvrent_pas_et_leur_somme_est_la_duree_du_message(trace):
    etapes = mesurer.decouper(trace)

    assert sum(etapes[cle] for cle in mesurer.ETAPES) == pytest.approx(etapes["total_ms"])
    assert all(etapes[cle] >= 0 for cle in mesurer.ETAPES)


def test_une_lecture_du_compte():
    etapes = mesurer.decouper(SOLDE)

    assert etapes["parcours"] == "Lecture du compte"
    assert etapes["total_ms"] == 3900  # le tour de l'agent, pas la requête HTTP qui l'entoure
    assert etapes["llm_ms"] == 3467
    assert etapes["banque_ms"] == 30  # 20 + 10 : les deux requêtes reçues par bank-api, sans leurs sous-étapes
    assert etapes["mcp_ms"] == 130 + 237 - 30  # les cases qui appellent un outil, moins la banque
    assert (etapes["tokens_lus"], etapes["tokens_ecrits"]) == (1686, 19)
    assert etapes["embeddings_ms"] == etapes["pgvector_ms"] == 0


def test_une_question_de_faq():
    etapes = mesurer.decouper(FAQ)

    assert etapes["parcours"] == "Question de FAQ"
    assert etapes["embeddings_ms"] == 14951
    assert etapes["pgvector_ms"] == 15084 - 14951  # la recherche, sans le calcul du vecteur
    assert etapes["banque_ms"] == 0


def test_un_message_sans_llm_ni_outil():
    etapes = mesurer.decouper([span("invoke_agent wakil", 12), span("saluer", 1, "invoke_agent wakil")])

    assert etapes["parcours"] == "Salut ou politesse (sans LLM)"
    assert etapes["llm_ms"] == 0
    assert etapes["reste_ms"] == 12


def test_seules_les_traces_du_passage_sont_relues():
    autre = [span("invoke_agent wakil", 50, trace="t2", **{"gen_ai.conversation.id": "conversation-d-un-client"})]
    traces = mesurer.traces_du_passage([*SOLDE, *autre], "mesure-a")

    assert list(traces) == ["mesure-a-001"]
    assert len(traces["mesure-a-001"]) == len(SOLDE)


@pytest.mark.parametrize(("p", "attendu"), [(0, 10), (50, 30), (95, 48), (100, 50)])
def test_centile(p, attendu):
    assert mesurer.centile([50, 10, 40, 20, 30], p) == pytest.approx(attendu)


def test_pas_de_p95_sur_trop_peu_de_messages():
    assert mesurer.colonnes([1000.0] * 19) == "19 | 1,0 s | – | 1,0 s"
    assert mesurer.colonnes([1000.0] * 20) == "20 | 1,0 s | 1,0 s | 1,0 s"
    assert mesurer.colonnes([]) == "0 | – | – | –"


def test_les_questions_tiennent_en_un_message_et_gardent_leur_ordre():
    """Une seule question par conversation : aucune carte n'attend de réponse, donc rien ne peut être confirmé."""
    assert all(q["avant"] == "[]" and q["paquet"] == "test" for q in mesurer.questions())
    assert [q["question"] for q in mesurer.questions()] == [q["question"] for q in mesurer.questions()]
    assert len(mesurer.questions()) > 100
