"""Appels à bank-api. Chaque fonction reçoit le client de la requête MCP (lu dans le jeton de session), jamais un
argument choisi par le LLM. La banque reçoit un jeton de 60 secondes signé par mcp-tools (voir jetons.py)."""

import os
from datetime import date
from decimal import Decimal

import httpx
from opentelemetry.propagate import inject

from app import jetons

BANK_API_URL = os.environ.get("BANK_API_URL", "http://127.0.0.1:8000")


class RefusBanque(Exception):
    """La banque refuse l'opération (409). detail : {"code", "message", montants…} (voir bank-api/app/operations.py)."""

    def __init__(self, detail: dict):
        super().__init__(detail.get("message", "Refus de la banque"))
        self.detail = detail


def _entetes(client_id: int) -> dict[str, str]:
    """Le jeton pour la banque, et l'en-tête « traceparent » de la trace en cours (s'il y en a une) : la span de la
    banque se range sous celle de l'outil MCP, dans la trace du message du client (docs/observabilite.md)."""
    entetes = {"Authorization": f"Bearer {jetons.jeton_pour_la_banque(client_id)}"}
    inject(entetes)
    return entetes


def _get(client_id: int, chemin: str, **params):
    reponse = httpx.get(f"{BANK_API_URL}{chemin}", params=params, headers=_entetes(client_id), timeout=10)
    reponse.raise_for_status()  # une erreur 4xx ou 5xx devient une exception
    return reponse.json()


def _post(client_id: int, chemin: str, simulation: bool, json: dict | None = None, cle: str | None = None) -> dict:
    """cle : la clé d'idempotence de l'opération ; rejouée, la banque renvoie la même réponse sans rien refaire."""
    entetes = _entetes(client_id)
    if cle and not simulation:
        entetes["Idempotency-Key"] = cle
    reponse = httpx.post(
        f"{BANK_API_URL}{chemin}",
        params={"simulation": "true"} if simulation else None,
        json=json,
        headers=entetes,
        timeout=10,
    )
    if reponse.status_code == 409:
        raise RefusBanque(reponse.json()["detail"])
    reponse.raise_for_status()
    return reponse.json()


def compte(client_id: int) -> dict:
    """Dans la Banque Atlas Démo, chaque client a un seul compte : id, RIB masqué, plafond de virement."""
    return _get(client_id, f"/clients/{client_id}/comptes")[0]


def _compte_principal(client_id: int) -> int:
    return compte(client_id)["id"]


def solde(client_id: int) -> dict:
    return _get(client_id, f"/comptes/{_compte_principal(client_id)}/solde")


def transactions(client_id: int, limite: int = 5) -> list[dict]:
    return _get(client_id, f"/comptes/{_compte_principal(client_id)}/transactions", limite=limite)


def factures_impayees(client_id: int) -> list[dict]:
    return [f for f in _get(client_id, f"/clients/{client_id}/factures") if f["statut"] == "impayee"]


def beneficiaires(client_id: int) -> list[dict]:
    return _get(client_id, f"/clients/{client_id}/beneficiaires")


def cartes(client_id: int) -> list[dict]:
    return _get(client_id, f"/clients/{client_id}/cartes")


def releve(client_id: int, mois: str) -> dict:
    """Le relevé d'un mois (« 2026-09 ») : solde au début, opérations, totaux, solde à la fin."""
    return _get(client_id, f"/comptes/{_compte_principal(client_id)}/releves/{mois}")


def depenses(client_id: int, du: date, au: date) -> dict:
    """Entrées, sorties et sorties par catégorie entre deux dates incluses, calculées par la banque."""
    return _get(client_id, f"/comptes/{_compte_principal(client_id)}/depenses", du=du.isoformat(), au=au.isoformat())


# Opérations. simulation=True : vérification à blanc, la banque vérifie et calcule tout puis annule.
def payer(client_id: int, facture_id: int, simulation: bool, cle: str | None = None) -> dict:
    return _post(client_id, f"/factures/{facture_id}/payer", simulation, cle=cle)


def virer(client_id: int, beneficiaire_id: int, montant: Decimal, simulation: bool, cle: str | None = None) -> dict:
    corps = {"beneficiaire_id": beneficiaire_id, "montant": str(montant)}
    return _post(client_id, "/virements", simulation, json=corps, cle=cle)


def bloquer_carte(client_id: int, carte_id: int, simulation: bool) -> dict:
    return _post(client_id, f"/cartes/{carte_id}/blocage", simulation)
