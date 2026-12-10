"""Le graphe de Wakil : le LLM choisit l'outil, le code appelle la banque et écrit la réponse.

Pour un paiement ou un virement, le graphe s'arrête (interrupt) et attend la réponse du client :
aucune opération sans un « oui » explicite.
"""

import os
import re
import unicodedata
import uuid
from typing import Annotated, Literal, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_ollama import ChatOllama
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command, interrupt

from app import outils, reponses, traces

SYSTEME = (
    "Tu es Wakil, l'assistant de la Banque Atlas Démo (banque fictive). "
    "Le client écrit en darija marocaine, en lettres arabes ou latines, souvent mélangée au français. "
    "Si la demande concerne son compte, appelle l'outil adapté ; s'il demande plusieurs choses sur son compte, "
    "appelle un outil pour chacune. "
    "Pour payer une facture, faire un virement ou bloquer une carte, appelle l'outil avec ses paramètres : le client "
    "confirmera toujours avant que la banque n'exécute quoi que ce soit. N'invente jamais un montant ni un bénéficiaire. "
    "Pour une question générale sur la banque ou sur toi (frais, plafond, délais, bénéficiaires, carte perdue, codes, "
    "découvert, ce que tu sais faire), appelle question_faq. "
    "Sinon, si la demande est hors sujet, réponds en darija que tu ne t'occupes que de la banque."
)


def lire(nom: str, cle: str | None = None):
    """Fabrique la lecture d'un outil du serveur MCP : une fonction qui garde nom et cle, et n'attend plus que le
    client et les paramètres choisis par le LLM (le mois des dépenses). cle : la liste est rangée sous ce nom
    (« transactions », « factures »)."""

    def lecture(client_id: int, arguments: dict | None = None):
        donnees = outils.appeler(client_id, nom, arguments or {})
        return donnees[cle] if cle else donnees

    return lecture


# Liste fermée : le LLM ne peut choisir que parmi ces outils, dont le serveur MCP donne la description et le schéma.
# OUTILS lisent ; OPERATIONS déplacent de l'argent, donc passent par la carte de confirmation.
# Pour les dépenses, le LLM choisit seulement le mois et la catégorie : les totaux sont calculés par la banque.
OUTILS = {
    "consulter_solde": (lire("consulter_solde"), reponses.solde),
    "consulter_plafond": (lire("consulter_plafond"), reponses.plafond),
    "lister_transactions": (lire("lister_transactions"), reponses.transactions),  # avec le relevé si un mois est donné
    "lister_factures": (lire("lister_factures", "factures"), reponses.factures),
    "lister_beneficiaires": (lire("lister_beneficiaires"), reponses.beneficiaires),
    "analyser_depenses": (lire("analyser_depenses"), reponses.depenses),
    "consulter_cartes": (lire("consulter_cartes", "cartes"), reponses.cartes),
}
# Wakil peut seulement bloquer une carte : le déblocage et l'opposition se font dans l'espace (décision du 31/10/2026).
OPERATIONS = {"payer_facture": "paiement", "faire_virement": "virement", "bloquer_carte": "blocage"}
LECTURES_MAX = 3  # « le solde, les factures w les bénéficiaires » : au plus 3 lectures pour un même message
# La FAQ : l'outil du serveur MCP de la FAQ (apps/rag-faq), qui retrouve la fiche qui répond. Son paramètre est rempli
# par l'application avec la phrase du client, jamais par le LLM (voir outils.REMPLIS_PAR_L_APPLICATION).
OUTIL_FAQ = "question_faq"
SALUTATIONS = {"salam", "slm", "salam 3likom", "salam alaykom", "سلام", "السلام عليكم"}
# Accusés de réception et remerciements : ni une demande, ni du hors-sujet.
POLITESSES = {
    "mzyan", "mzn", "mzyane", "مزيان", "merci", "merci bcp", "merci beaucoup", "chokran", "choukran", "شكرا",
    "ok", "okay", "d'accord", "dacc", "safi", "tres bien", "très bien", "top", "barak allah fik", "lah yjazik bikhir",
}  # fmt: skip
# Réponses à « Wach nconfirmi ? ». Liste fermée, lue par le code : le LLM ne décide jamais d'une confirmation.
OUI = {"oui", "oui, confirmer", "ah", "iyeh", "iyyeh", "wakha", "yes", "ok", "confirmer", "نعم", "اه", "واخا"}
NON = {"non", "non, annuler", "la", "lla", "no", "annuler", "لا"}

# Le LLM est créé au premier message, avec les outils que les serveurs MCP annoncent (tools/list).
llm = None
MODELE = os.environ.get("WAKIL_MODELE", "qwen3:4b-instruct")
TEMPERATURE = 0
JETONS_MAX = 100  # assez pour un appel d'outil ; son texte libre ne nous sert pas


def le_llm():
    global llm
    if llm is None:
        descriptions, complet = outils.descriptions_pour_le_llm({*OUTILS, OUTIL_FAQ}, set(OPERATIONS))
        modele = ChatOllama(model=MODELE, temperature=TEMPERATURE, num_predict=JETONS_MAX).bind_tools(descriptions)
        if not complet:
            return modele  # le serveur de la FAQ ne répondait pas : on redemandera la liste au prochain message
        llm = modele
    return llm


HISTORIQUE = 3  # le LLM relit les 3 derniers messages du client (voir pour_le_llm) : assez pour « c'est tout ? »


class Etat(TypedDict, total=False):
    client_id: int  # vient de la session, jamais du LLM
    messages: Annotated[list[AnyMessage], add_messages]  # l'historique : chaque case AJOUTE au lieu de remplacer
    # Les champs suivants ne valent que pour le message en cours (remis à zéro par nouveau_tour).
    demande: str
    outil: str | None
    arguments: dict  # les paramètres choisis par le LLM (fournisseur, bénéficiaire, montant)
    lectures: list[dict]  # les lectures qui restent à faire pour ce message : {"outil", "arguments"}
    resultat: dict | list | None
    operation: dict | None  # l'opération vérifiée à blanc, qui attend la réponse du client
    cle: str | None  # la clé d'idempotence de cette opération : une par carte, jamais envoyée au navigateur
    confirmation: Literal["oui", "non"] | None
    # Ce qu'est devenue l'opération, pour que le front mette la carte à jour.
    issue: Literal["faite", "annulee", "incomprise", "refusee", "erreur"] | None
    erreur: bool
    reponse: str


def nouveau_tour(demande: str, client_id: int, facture_id: int | None = None) -> dict:
    """Entrée d'un nouveau message. Sans cette remise à zéro, la mémoire garderait l'erreur ou l'outil du message précédent.

    facture_id : le client a cliqué « Payer avec Wakil » sur une facture précise. L'intention est sûre : on ne la fait
    pas deviner au LLM, on va droit à la vérification à blanc (et à la confirmation, toujours obligatoire).
    """
    tour = {
        "client_id": client_id,
        "messages": [HumanMessage(demande)],
        "demande": demande,
        "outil": None,
        "arguments": {},
        "lectures": [],
        "resultat": None,
        "operation": None,
        "cle": None,
        "confirmation": None,
        "issue": None,
        "erreur": False,
        "reponse": "",
    }
    if facture_id is not None:
        tour |= {"outil": "payer_facture", "arguments": {"facture_id": facture_id}}
    return tour


def config(client_id: int, conversation_id: str) -> dict:
    """Le fil de conversation est rangé sous l'id du client : un autre client ne peut pas le relire, même en devinant l'id."""
    return {"configurable": {"thread_id": f"{client_id}:{conversation_id}"}}


def carte_en_attente(graphe, conf: dict) -> str | None:
    """L'identifiant de la carte « Wach nconfirmi ? » qui attend une réponse, s'il y en a une."""
    interruptions = graphe.get_state(conf).interrupts
    return interruptions[0].id if interruptions else None


def prochaine_entree(graphe, demande: str, client_id: int, conf: dict, facture_id: int | None = None) -> dict | Command:
    """Si une opération attend « Wach nconfirmi ? », le message du client est sa réponse : on reprend le graphe là où
    il s'était arrêté (Command(resume=…)). Sinon, c'est une nouvelle demande.

    Un clic sur « Payer avec Wakil » est toujours une nouvelle demande : la carte en attente, s'il y en a une, est
    abandonnée (LangGraph repart du début avec la nouvelle entrée)."""
    if facture_id is None and carte_en_attente(graphe, conf):
        return Command(resume=demande)
    return nouveau_tour(demande, client_id, facture_id)


def dire(texte: str, outil: str | None = None, echec: bool = False) -> dict:
    """La réponse de Wakil, ajoutée aussi à la mémoire. outil : celui que le LLM avait choisi pour ce tour ; c'est tout
    ce que le LLM relira de cette réponse (voir pour_le_llm). echec : l'outil n'a pas pu aboutir (banque injoignable)."""
    marques = ({"outil": outil} | ({"echec": True} if echec else {})) if outil else {}
    return {"reponse": texte, "messages": [AIMessage(texte, additional_kwargs=marques)]}


# Ce que le LLM relit à la place d'une réponse de Wakil : l'outil appelé, puis « fait », sans le texte ni les données.
FAIT = "Fait : la réponse a été affichée au client."
# Un appel qui n'a pas abouti n'est pas relu comme « fait » : sinon, quand le client redemande la même chose, le LLM croit
# que c'est déjà traité et ne rappelle pas l'outil (vu le 31/10/2026 : « bloqui liya la carte » refusé après une panne).
ECHEC = "Échec : la banque n'a pas répondu, rien n'a été fait."


def pour_le_llm(messages: list[AnyMessage]) -> list[AnyMessage]:
    """La conversation telle que le LLM la relit : les messages du client et, pour chaque réponse de Wakil, seulement
    l'outil qui avait été choisi, au format standard des appels d'outils (appel, puis résultat « fait »).

    Le texte des réponses reste en mémoire et dans le chat, mais le LLM ne le relit jamais :
    - un petit modèle imite ce qu'il voit : relisant des réponses en phrases, il répondait par une phrase au lieu de
      choisir un outil (mesuré le 27/10/2026 : la même question allait à la FAQ seule, et au refus après une réponse) ;
    - les réponses contiennent les données du compte, comme les libellés des opérations : un texte piégé dans un
      libellé ne peut pas atteindre le LLM par ce chemin.
    Voir l'appel d'outil passé lui montre aussi que la demande d'avant est traitée : « w les transactions ? » après le
    solde n'est plus confondu avec la question du solde. Une réponse sans outil (salut, refus) n'est pas relue.
    """
    lus: list[AnyMessage] = []
    for numero, message in enumerate(messages):
        if isinstance(message, HumanMessage):
            lus.append(message)
        elif outil := message.additional_kwargs.get("outil"):
            appel = f"tour-{numero}"
            lus += [
                AIMessage("", tool_calls=[{"name": outil, "args": {}, "id": appel}]),
                ToolMessage(ECHEC if message.additional_kwargs.get("echec") else FAIT, tool_call_id=appel),
            ]
    # Les HISTORIQUE derniers messages du client, avec ce qui les suit.
    debuts = [i for i, message in enumerate(lus) if isinstance(message, HumanMessage)][-HISTORIQUE:]
    return lus[debuts[0] :] if debuts else lus


def simplifier(texte: str) -> str:
    """« Fatima », « fatima » et « Fâtima » se valent : minuscules, sans accents, sans ponctuation autour."""
    sans_accents = "".join(c for c in unicodedata.normalize("NFD", texte) if unicodedata.category(c) != "Mn")
    return sans_accents.lower().strip().strip("!?.,;:، ")


def avant_comprendre(etat: Etat) -> Literal["verifier_carte", "saluer", "remercier"]:
    """Aiguillage de départ : une salutation ou une politesse ne passent pas par le LLM ; toute autre demande (ou un
    bouton « Payer avec Wakil ») passe d'abord par la vérification de la carte."""
    texte = etat["demande"].strip().lower().rstrip("!?.، ")
    if etat.get("outil") not in OPERATIONS and texte in SALUTATIONS:
        return "saluer"
    if etat.get("outil") not in OPERATIONS and texte in POLITESSES:
        return "remercier"
    return "verifier_carte"


def carte_qui_bloque(client_id: int) -> dict | None:
    """La carte du client si elle met Wakil en mode sécurité : celle qui sert encore est bloquée, ou toutes ses cartes
    sont en opposition (pas encore de nouvelle carte). None si tout va bien, ou si la banque ne répond pas : la demande
    suit alors son cours, et c'est l'outil appelé qui signalera la panne."""
    try:
        cartes = outils.appeler(client_id, "consulter_cartes", {})["cartes"]
    except outils.OutilsIndisponibles:
        return None
    actuelle = next((c for c in cartes if c["statut"] != "opposee"), cartes[-1] if cartes else None)
    return actuelle if actuelle and actuelle["statut"] != "active" else None


def verifier_carte(etat: Etat) -> dict:
    """Mode sécurité (choix d'Oumaima, 31/10/2026) : tant que la carte est bloquée ou en opposition, Wakil ne fait rien
    (ni lecture ni opération) et dit comment la débloquer ou en commander une nouvelle, dans l'espace. Une vraie banque
    laisse en général le compte utilisable quand seule la carte est bloquée : c'est un choix volontaire de la démo."""
    carte = carte_qui_bloque(etat["client_id"])
    if carte is None:
        return {}
    return dire(reponses.mode_securite(carte))


def apres_verification(etat: Etat) -> Literal["preparer_operation", "comprendre", "__end__"]:
    if etat.get("reponse"):  # mode sécurité : Wakil a déjà répondu
        return END
    return "preparer_operation" if etat.get("outil") in OPERATIONS else "comprendre"


def saluer(etat: Etat) -> dict:
    return dire(reponses.SALUT)


def remercier(etat: Etat) -> dict:
    return dire(reponses.POLITESSE)


def choisir(appels: list[dict]) -> dict:
    """Ce que Wakil fait des appels d'outils du LLM. Des règles fixes, lues par le code :
    - une opération parmi les appels : la première, seule (une carte de confirmation à la fois) ;
    - sinon, les lectures du compte, dans l'ordre, sans doublon, au plus LECTURES_MAX ;
    - sinon, la FAQ.
    Un nom d'outil inventé par le LLM est ignoré : s'il ne reste rien, c'est « aucun outil ».
    """
    connus = [{"outil": a["name"], "arguments": a.get("args") or {}} for a in appels
              if a["name"] in {*OUTILS, *OPERATIONS, OUTIL_FAQ}]  # fmt: skip
    operation = next((a for a in connus if a["outil"] in OPERATIONS), None)
    lectures = []
    for appel in connus:
        if appel["outil"] in OUTILS and appel not in lectures:
            lectures.append(appel)
    if operation is None and lectures:
        lectures = lectures[:LECTURES_MAX]
        return {"outil": lectures[0]["outil"], "arguments": lectures[0]["arguments"], "lectures": lectures}
    choisi = operation or next((a for a in connus if a["outil"] == OUTIL_FAQ), None)
    return {**(choisi or {"outil": None, "arguments": {}}), "lectures": []}


def sans_invention(outil: str | None, arguments: dict, demande: str) -> dict:
    """Le code vérifie ce que le LLM a rempli : les 4 chiffres d'une carte ne sont gardés que s'ils sont écrits dans le
    message du client. qwen3:4b met « 1234 » quand le client ne donne rien (mesuré le 31/10/2026) : sans ces chiffres,
    le serveur MCP prend la seule carte active, et la carte de confirmation montre toujours le vrai numéro."""
    if outil != "bloquer_carte" or "carte" not in arguments:
        return arguments
    chiffres = re.sub(r"\D", "", str(arguments["carte"]))[-4:]
    if chiffres and chiffres in re.sub(r"\D", "", demande):
        return arguments
    return {nom: valeur for nom, valeur in arguments.items() if nom != "carte"}


def comprendre(etat: Etat) -> dict:
    """Le LLM lit la demande, avec la conversation récente pour le contexte (voir pour_le_llm), et choisit un ou
    plusieurs outils (et leurs paramètres), ou aucun. Le code retire ensuite ce que le client n'a pas écrit."""
    message = traces.appeler_le_llm(
        le_llm(),
        [SystemMessage(SYSTEME), *pour_le_llm(etat["messages"])],
        modele=MODELE,
        temperature=TEMPERATURE,
        jetons_max=JETONS_MAX,
    )
    choix = choisir(message.tool_calls)
    return choix | {"arguments": sans_invention(choix["outil"], choix["arguments"], etat["demande"])}


def apres_comprendre(etat: Etat) -> Literal["executer_outil", "preparer_operation", "repondre_faq", "refuser"]:
    if etat["outil"] in OPERATIONS:
        return "preparer_operation"
    if etat["outil"] == OUTIL_FAQ:
        return "repondre_faq"
    return "executer_outil" if etat["outil"] else "refuser"


def executer_outil(etat: Etat) -> dict:
    """Le code appelle la prochaine lecture (serveur MCP) pour le client de la session."""
    suivante, *reste = etat["lectures"]
    lecture, _ = OUTILS[suivante["outil"]]
    faite = {**suivante, "lectures": reste}  # outil et arguments de cette lecture-ci, pour repondre et pour le front
    try:
        return {**faite, "resultat": lecture(etat["client_id"], suivante["arguments"]), "erreur": False}
    except outils.OutilsIndisponibles:
        return {**faite, "resultat": None, "erreur": True}


def repondre(etat: Etat) -> dict:
    """Le code met le résultat de la banque en phrase : une réponse par lecture."""
    if etat.get("erreur"):
        return dire(reponses.ERREUR, etat["outil"], echec=True)
    _, formuler = OUTILS[etat["outil"]]
    return dire(formuler(etat["resultat"]), etat["outil"])


def apres_repondre(etat: Etat) -> Literal["executer_outil", "__end__"]:
    """La lecture suivante, s'il en reste ; une banque en panne arrête tout (inutile de répéter l'erreur)."""
    return "executer_outil" if etat.get("lectures") and not etat.get("erreur") else END


def refuser(etat: Etat) -> dict:
    return dire(reponses.REFUS)


def repondre_faq(etat: Etat) -> dict:
    """La fiche de la FAQ la plus proche de la phrase du client (ses mots, pas ceux du LLM), citée telle quelle.

    La recherche est faite par le serveur MCP de la FAQ (apps/rag-faq), qui ne reçoit pas l'identité du client.
    """
    try:
        fiche = outils.appeler(None, OUTIL_FAQ, {"question": etat["demande"]})["fiche"]
    except outils.OutilsIndisponibles:
        return {"erreur": True, **dire(reponses.FAQ_INDISPONIBLE, OUTIL_FAQ, echec=True)}
    if fiche is None:  # aucune fiche assez proche : on le dit au lieu d'en citer une qui ne répond pas
        return dire(reponses.FAQ_INTROUVABLE, OUTIL_FAQ)
    return {"resultat": fiche, **dire(reponses.faq(fiche["titre"], fiche["texte"]), OUTIL_FAQ)}


def preparer_operation(etat: Etat) -> dict:
    """Demande au serveur MCP une vérification à blanc : il retrouve la facture ou le bénéficiaire, et la banque
    vérifie ses règles sans rien exécuter (l'appel ne porte pas la confirmation du client).

    Le résultat devient la carte « Wach nconfirmi ? ». Si quelque chose manque ou si la banque refuse déjà (solde,
    plafond…), Wakil le dit tout de suite au lieu de faire confirmer une opération vouée à l'échec.
    """
    type_operation = OPERATIONS[etat["outil"]]
    try:
        apercu = outils.appeler(etat["client_id"], etat["outil"], etat.get("arguments") or {})
    except outils.RefusOutil as refus:
        return dire(reponses.refus(type_operation, refus.detail), etat["outil"])
    except outils.OutilsIndisponibles:
        return {"erreur": True, **dire(reponses.ERREUR, etat["outil"], echec=True)}

    operation = {"type": type_operation, **apercu}
    operation |= {
        "intro": reponses.INTRO[type_operation],
        "question": reponses.QUESTION[type_operation],
        "texte": reponses.confirmation(operation),  # le tout en une phrase : historique du LLM, terminal
    }
    # La question entre dans l'historique ; la réponse du client y entrera à la reprise.
    question = AIMessage(operation["texte"], additional_kwargs={"outil": etat["outil"]})
    # Une clé par carte, gardée avec la conversation : si l'appel du « oui » est rejoué (double clic, agent redémarré
    # après que la banque a exécuté), la banque renvoie la même réponse au lieu de payer une seconde fois.
    return {"operation": operation, "cle": f"wakil-{uuid.uuid4().hex}", "messages": [question]}


def apres_preparation(etat: Etat) -> Literal["demander_confirmation", "__end__"]:
    return "demander_confirmation" if etat.get("operation") else END


def demander_confirmation(etat: Etat) -> dict:
    """Le graphe s'arrête ici (interrupt) jusqu'à la réponse du client, même si le serveur redémarre entre-temps.

    À la reprise, cette case recommence depuis le début : rien avant interrupt() ne doit avoir d'effet. C'est pour cela
    que la vérification à blanc est dans la case d'avant.
    """
    reponse = str(interrupt(etat["operation"]))  # ⏸ la valeur part au front ; à la reprise, c'est la réponse du client
    mot = simplifier(reponse)
    decision = "oui" if mot in OUI else "non" if mot in NON else None
    return {"confirmation": decision, "messages": [HumanMessage(reponse)]}


def apres_confirmation(etat: Etat) -> Literal["executer_operation", "annuler"]:
    return "executer_operation" if etat.get("confirmation") == "oui" else "annuler"


def executer_operation(etat: Etat) -> dict:
    """Le client a dit oui : l'appel porte sa confirmation, la banque exécute pour de vrai et revérifie ses règles.

    On renvoie les identifiants exacts de la carte (facture, bénéficiaire) : c'est bien l'opération affichée qui part.
    """
    operation, client_id = etat["operation"], etat["client_id"]
    # À la reprise, la case « comprendre » n'est pas rejouée : on redonne l'outil pour l'événement envoyé au front.
    outil = {"outil": etat["outil"]}
    if operation["type"] == "paiement":
        arguments = {"facture_id": operation["facture_id"]}
    elif operation["type"] == "blocage":
        arguments = {"carte_id": operation["carte_id"]}
    else:
        arguments = {"beneficiaire_id": operation["beneficiaire_id"], "montant": operation["montant"]}
    try:
        resultat = outils.appeler(client_id, etat["outil"], arguments, confirme=True, cle=etat.get("cle"))
    except outils.RefusOutil as refus:  # la situation a changé entre la carte et le « oui »
        return {**outil, "issue": "refusee", **dire(reponses.refus(operation["type"], refus.detail), etat["outil"])}
    except outils.OutilsIndisponibles:
        return {**outil, "issue": "erreur", "erreur": True, **dire(reponses.ERREUR_OPERATION, etat["outil"])}
    return {
        **outil,
        "issue": "faite",
        "resultat": resultat,
        **dire(reponses.operation_faite(operation["type"], resultat), etat["outil"]),
    }


def annuler(etat: Etat) -> dict:
    """« La », ou une réponse qui n'est ni oui ni non : on ne touche à rien."""
    outil = {"outil": etat["outil"]}
    if etat.get("confirmation") == "non":
        return {**outil, "issue": "annulee", **dire(reponses.ANNULEE[etat["operation"]["type"]], etat["outil"])}
    return {**outil, "issue": "incomprise", **dire(reponses.CONFIRMATION_INCOMPRISE, etat["outil"])}


graphe = StateGraph(Etat)
# Chaque case porte le nom de sa fonction, et elle est observée (traces.case) : une span par passage, avec sa durée et
# l'outil choisi, sans les données du client.
for fonction in (
    verifier_carte,
    saluer,
    remercier,
    comprendre,
    executer_outil,
    repondre,
    refuser,
    repondre_faq,
    preparer_operation,
    demander_confirmation,
    executer_operation,
    annuler,
):
    graphe.add_node(fonction.__name__, traces.case(fonction))
graphe.add_conditional_edges(START, avant_comprendre)
graphe.add_conditional_edges("verifier_carte", apres_verification)
graphe.add_conditional_edges("comprendre", apres_comprendre)
graphe.add_edge("executer_outil", "repondre")
graphe.add_conditional_edges("repondre", apres_repondre)
graphe.add_conditional_edges("preparer_operation", apres_preparation)
graphe.add_conditional_edges("demander_confirmation", apres_confirmation)
for fin in ("saluer", "remercier", "refuser", "repondre_faq", "executer_operation", "annuler"):
    graphe.add_edge(fin, END)


def construire(memoire: BaseCheckpointSaver):
    """Le graphe prêt à tourner, avec l'endroit où il range ses conversations (le « checkpointer »)."""
    return graphe.compile(checkpointer=memoire)


# Par défaut, en mémoire vive (tests, terminal). agent-api le remplace par PostgreSQL au démarrage (voir memoire.py).
wakil = construire(InMemorySaver())
