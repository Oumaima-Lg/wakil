"""La trace d'une page de l'espace continue jusqu'à bank-api : l'en-tête « traceparent » part avec chaque appel à la banque."""

from contextlib import contextmanager

from opentelemetry import context, trace
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags

from app import banque

TRACE, SPAN = 0x4BF92F3577B34DA6A3CE929D0E0E4736, 0x00F067AA0BA902B7


@contextmanager
def dans_une_trace():
    """Comme pendant une requête du navigateur : une span en cours (celle que FastAPI crée pour la requête)."""
    span = NonRecordingSpan(SpanContext(TRACE, SPAN, is_remote=False, trace_flags=TraceFlags(TraceFlags.SAMPLED)))
    jeton = context.attach(trace.set_span_in_context(span))
    try:
        yield
    finally:
        context.detach(jeton)


def test_l_appel_a_la_banque_porte_la_trace_en_cours(monkeypatch):
    monkeypatch.setattr(banque, "jeton_pour_la_banque", lambda client_id: "jeton-de-test")

    with dans_une_trace():
        entetes = banque._entetes(1)

    # Le format W3C : version, identifiant de la trace, de la span en cours, puis « 01 » (trace gardée).
    assert entetes["traceparent"] == f"00-{TRACE:032x}-{SPAN:016x}-01"
    assert entetes["Authorization"] == "Bearer jeton-de-test"


def test_hors_d_une_trace_aucun_traceparent(monkeypatch):
    monkeypatch.setattr(banque, "jeton_pour_la_banque", lambda client_id: "jeton-de-test")

    assert "traceparent" not in banque._entetes(1)
