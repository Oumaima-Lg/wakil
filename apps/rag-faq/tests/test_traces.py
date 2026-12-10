"""La span de recherche de la FAQ : la fiche trouvée et son score, jamais la question du client."""

import json

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import faq

EXPORTATEUR = InMemorySpanExporter()
QUESTION = "ch7al kaykhlles l virement ?"


@pytest.fixture(scope="module", autouse=True)
def fournisseur_en_memoire():
    """Le fournisseur de spans global ne se pose qu'une fois par processus (règle d'OpenTelemetry) : celui des tests."""
    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        fournisseur = TracerProvider()
        fournisseur.add_span_processor(SimpleSpanProcessor(EXPORTATEUR))
        trace.set_tracer_provider(fournisseur)


@pytest.mark.parametrize(("similarite", "trouvee"), [(0.72, True), (0.41, False)])
def test_la_recherche_garde_la_fiche_et_son_score_sans_la_question(monkeypatch, similarite, trouvee):
    EXPORTATEUR.clear()
    monkeypatch.setattr(faq, "classer", lambda question, nombre: [faq.Trouvaille("frais", "Frais", "…", similarite)])

    faq.chercher(QUESTION)

    (span,) = EXPORTATEUR.get_finished_spans()
    assert span.name == "retrieval faq"
    assert span.attributes["gen_ai.operation.name"] == "retrieval"
    assert json.loads(span.attributes["gen_ai.retrieval.documents"]) == [{"id": "frais", "score": similarite}]
    assert span.attributes["wakil.faq.trouvee"] is trouvee
    assert span.attributes["wakil.faq.seuil"] == faq.SEUIL
    assert QUESTION not in json.dumps(dict(span.attributes), ensure_ascii=False)
