"""Serveur MCP de la Banque Atlas Démo : les outils de Wakil, utilisables par tout client MCP.

Ce fichier ne fait que le branchement MCP (noms, descriptions et annotations des outils, client, confirmation) ; le
déroulé d'un paiement ou d'un virement est dans operations.py.

Lancer (depuis apps/mcp-tools, bank-api démarrée) : uv run --env-file ../../.env uvicorn app.serveur:app --port 8002
Voir les outils dans l'inspecteur MCP officiel (télécharge un paquet Node) :
  uv run --with "mcp[cli]" mcp dev app/serveur.py:serveur
L'inspecteur passe alors par stdio, sans en-tête HTTP : il liste les outils, mais les appeler répond « le jeton du
client manque ». Pour les appeler, s'y connecter en HTTP (http://127.0.0.1:8002/mcp) avec un jeton de session valide.

Deux règles de sécurité, valables pour n'importe quel client MCP (pas seulement Wakil) :
- le client vient du jeton de session signé par portail-api, relayé dans l'en-tête Authorization (voir jetons.py),
  jamais d'un argument que le LLM pourrait choisir ; à durcir en S6 (serveur joignable seulement par agent-api) ;
- un outil qui déplace de l'argent ne l'exécute que si l'appel porte la confirmation du client dans son _meta
  (« wakil/confirmation »). Sans elle, il ne fait qu'une vérification à blanc : rien ne bouge.
"""

import os
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field

from app import analyse, banque, jetons, operations, traces

# Le SDK MCP crée une span par message (tools/call, tools/list) ; elles partent vers Phoenix si les traces sont envoyées.
traces.activer("mcp-tools")

serveur = MCPServer(
    "banque-atlas-demo",
    instructions="Outils de la Banque Atlas Démo (banque fictive) pour l'assistant Wakil. Données 100 % fictives.",
)

# Les annotations disent au client ce que fait l'outil. Un client bien fait demande l'accord de l'humain avant un
# outil « destructive » ; l'agent Wakil, lui, n'accepte que des outils dont les annotations correspondent à ce qu'il
# attend (voir agent-api/app/outils.py).
LECTURE = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
OPERATION = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
CONFIRMATION = "wakil/confirmation"
IDEMPOTENCE = "wakil/idempotence"


def client_de(ctx: Context) -> int:
    """Le client connecté, lu dans le jeton de session qu'agent-api relaie depuis le navigateur. Un en-tête qu'on
    écrirait soi-même (l'ancien X-Client-Id) ne suffit plus."""
    try:
        return jetons.client_du_jeton((ctx.headers or {}).get("authorization"))
    except jetons.JetonInvalide as refus:
        raise ToolError(f"Client inconnu : {refus}") from None


def confirme(ctx: Context) -> bool:
    """Vrai seulement si l'application a joint la confirmation du client à cet appel."""
    meta = ctx.request_context.meta or {}
    return meta.get(CONFIRMATION) == "oui"


def cle_idempotence(ctx: Context) -> str | None:
    """La clé unique de l'opération, jointe par l'application (Wakil : la carte « Wach nconfirmi ? »). La banque la
    garde : un appel rejoué avec la même clé ne paie ni ne vire deux fois."""
    cle = (ctx.request_context.meta or {}).get(IDEMPOTENCE)
    return cle if isinstance(cle, str) else None


@serveur.tool(title="Consulter le solde", annotations=LECTURE, structured_output=True)
def consulter_solde(ctx: Context) -> dict[str, Any]:
    """Donne le solde actuel du compte du client."""
    return banque.solde(client_de(ctx))


@serveur.tool(title="Plafond de virement", annotations=LECTURE, structured_output=True)
def consulter_plafond(ctx: Context) -> dict[str, Any]:
    """Donne le plafond de virement du compte du client : le montant maximum d'un seul virement."""
    return {"plafond_virement": banque.compte(client_de(ctx))["plafond_virement"]}


@serveur.tool(title="Dernières opérations", annotations=LECTURE, structured_output=True)
def lister_transactions(
    ctx: Context,
    mois: Annotated[
        Annotated[int, Field(ge=1, le=12)] | None,
        Field(description="Le numéro du mois (1 à 12), seulement si le client demande un mois précis ou son relevé."),
    ] = None,
) -> dict[str, Any]:
    """Liste les dernières opérations du compte du client (dépenses, virements reçus), ou le relevé d'un mois."""
    if mois is None:
        return {"transactions": banque.transactions(client_de(ctx))}
    return analyse.releve(client_de(ctx), mois)


@serveur.tool(title="Mes cartes", annotations=LECTURE, structured_output=True)
def consulter_cartes(ctx: Context) -> dict[str, Any]:
    """Donne les cartes bancaires du client et leur état : active, bloquée ou en opposition."""
    champs = ("numero_masque", "expiration", "statut", "motif_opposition")
    return {"cartes": [{champ: carte[champ] for champ in champs} for carte in banque.cartes(client_de(ctx))]}


@serveur.tool(title="Factures à payer", annotations=LECTURE, structured_output=True)
def lister_factures(ctx: Context) -> dict[str, Any]:
    """Montre les factures impayées du client, sans rien payer."""
    return {"factures": banque.factures_impayees(client_de(ctx))}


@serveur.tool(title="Bénéficiaires", annotations=LECTURE, structured_output=True)
def lister_beneficiaires(ctx: Context) -> dict[str, Any]:
    """Liste les bénéficiaires enregistrés par le client, avec leur nombre, pour les voir ou les compter."""
    liste = [{"nom": b["nom"], "rib_masque": b["rib_masque"]} for b in banque.beneficiaires(client_de(ctx))]
    return {"beneficiaires": liste, "nombre": len(liste)}


@serveur.tool(title="Analyser les dépenses", annotations=LECTURE, structured_output=True)
def analyser_depenses(
    ctx: Context,
    periode: Annotated[
        analyse.Periode,
        Field(description="ce_mois (le mois en cours, par défaut) ou mois_dernier (le mois précédent)."),
    ] = "ce_mois",
    categorie: Annotated[
        analyse.Categorie | None,
        Field(
            description="Seulement si le client nomme une catégorie : courses, restaurant, cafe, pharmacie, taxi, "
            "carburant, vetements, retraits (au guichet), factures, virements (envoyés)."
        ),
    ] = None,
) -> dict[str, Any]:
    """Calcule combien le client a dépensé et reçu sur un mois, en tout ou dans une catégorie, avec ses plus grosses
    dépenses. En darija, le client dit « chhal srefti », « fin mchaw flousi » ou « شحال صرفت ». Les totaux sont
    calculés par la banque."""
    return analyse.depenses(client_de(ctx), periode, categorie)


@serveur.tool(title="Payer une facture", annotations=OPERATION, structured_output=True)
def payer_facture(
    ctx: Context,
    fournisseur: Annotated[
        Literal["eau_electricite", "internet", "mobile", "toutes"] | None,
        Field(
            description="eau_electricite pour l'eau ou l'électricité, internet, mobile (téléphone), "
            "ou toutes si le client veut tout payer."
        ),
    ] = None,
    montant: Annotated[
        float | str | None,
        Field(
            description="Le montant de la facture, seulement si le client la désigne ainsi (« la facture de 249 DH »)."
        ),
    ] = None,
    facture_id: Annotated[
        int | None, Field(description="Identifiant exact de la facture, donné par l'application : jamais à deviner.")
    ] = None,
) -> dict[str, Any]:
    """Paye une facture impayée du client (eau et électricité, internet, mobile). En darija, le client dit
    « khelless », « khalles », « nkhelless » ou « خلص ». Sans la confirmation du client, l'outil vérifie seulement :
    rien n'est payé."""
    return operations.payer_facture(
        client_de(ctx), fournisseur, facture_id, confirme(ctx), montant, cle=cle_idempotence(ctx)
    )


@serveur.tool(title="Faire un virement", annotations=OPERATION, structured_output=True)
def faire_virement(
    ctx: Context,
    beneficiaire: Annotated[str | None, Field(description="Le prénom ou le nom du bénéficiaire, tel qu'écrit.")] = None,
    montant: Annotated[float | str | None, Field(description="Le montant en dirhams (DH).")] = None,
    beneficiaire_id: Annotated[
        int | None, Field(description="Identifiant exact du bénéficiaire, donné par l'application : jamais à deviner.")
    ] = None,
) -> dict[str, Any]:
    """Vire de l'argent à un bénéficiaire déjà enregistré par le client. En darija, le client dit « sifet », « sift »,
    « 7awel » ou « صيفط ». Sans la confirmation du client, l'outil vérifie seulement : rien n'est viré."""
    return operations.faire_virement(
        client_de(ctx), beneficiaire, montant, beneficiaire_id, confirme(ctx), cle=cle_idempotence(ctx)
    )


@serveur.tool(title="Bloquer une carte", annotations=OPERATION, structured_output=True)
def bloquer_carte(
    ctx: Context,
    carte: Annotated[
        str | None, Field(description="Les 4 derniers chiffres de la carte, seulement s'ils sont donnés.")
    ] = None,
    carte_id: Annotated[
        int | None, Field(description="Identifiant exact de la carte, donné par l'application : jamais à deviner.")
    ] = None,
) -> dict[str, Any]:
    """Bloque temporairement la carte bancaire du client (perdue, égarée, un doute). En darija, le client dit
    « bloqui l'carte » ou « sedd l'carte ». Ne débloque jamais : le déblocage et l'opposition se font dans l'espace du
    client. Sans la confirmation du client, l'outil vérifie seulement : rien n'est bloqué."""
    return operations.bloquer_carte(client_de(ctx), carte, carte_id, confirme(ctx))


# Protection contre le « DNS rebinding » (une page web qui ferait parler le navigateur à un serveur MCP local) : le
# serveur n'accepte que les requêtes adressées à un nom connu (en-tête Host). Par défaut localhost seulement ; dans Docker
# ou sur Azure, le nom du service s'y ajoute par MCP_HOTES_AUTORISES (séparés par des virgules, « mcp-tools:* » pour tous
# les ports).
def securite(hotes_autorises: str) -> TransportSecuritySettings:
    hotes = [hote.strip() for hote in hotes_autorises.split(",") if hote.strip()]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*", *hotes],
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"],
    )


# L'application web (ASGI) que lance uvicorn. Sans état (spécification MCP 2026-07-28) : chaque requête se suffit à
# elle-même, plusieurs copies du serveur peuvent tourner côte à côte (Azure Container Apps, S6).
app = serveur.streamable_http_app(
    stateless_http=True, json_response=True, transport_security=securite(os.environ.get("MCP_HOTES_AUTORISES", ""))
)
