"""Les traces OpenTelemetry du serveur MCP de la banque, envoyées à Phoenix (docs/observabilite.md).

Une trace suit un message du client de service en service ; chaque étape est une « span » (sa durée et quelques
attributs). Le SDK MCP crée lui-même la span de chaque appel d'outil (« tools/call consulter_solde » : le nom de
l'outil, jamais ses arguments), rattachée à la trace de l'agent grâce au « traceparent » reçu dans le _meta de l'appel.
Ce fichier dit seulement où envoyer les spans ; banque.py transmet le traceparent à bank-api. Sans
OTEL_EXPORTER_OTLP_ENDPOINT, rien n'est envoyé, et les spans ne coûtent presque rien.
"""

import os

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor


def activer(service: str) -> None:
    """Envoie les spans du service au collecteur OTLP (Phoenix), par lots et en arrière-plan : une requête n'attend
    jamais l'envoi de ses traces. L'adresse est lue dans OTEL_EXPORTER_OTLP_ENDPOINT (« /v1/traces » ajouté)."""
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    fournisseur = TracerProvider(resource=Resource.create({"service.name": service}))
    fournisseur.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(fournisseur)
