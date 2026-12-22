"""
Gestion des projets/chantiers et séparation des données par projet.

Les chantiers sont stockés dans la table Supabase `projets` (ils ne sont plus
écrits en dur) : un responsable de chantier peut donc en créer de nouveaux
depuis la plateforme. Le registre est gardé dans st.session_state (jamais
dans une variable globale du module, partagée entre tous les utilisateurs).
"""

import json
import re
import unicodedata

import streamlit as st

import securite

PROJET_PAR_DEFAUT = "LGV_CASA_SUD"

# Repli si la table `projets` est inaccessible (jamais d'écriture depuis ici).
_PROJETS_REPLI = {
    "LGV_CASA_SUD": {"nom": "LGV CASA SUD", "client": "TGCC"},
    "GARE_LGV_CASA_SUD": {"nom": "Gare LGV Casa Sud", "client": "SOGEA"},
}

ROLES_CREATEURS_PROJET = ("admin", "responsable_chantier")

# ------------------------------------------------------------------------------
# SIGNATAIRES DES PV (propres à chaque chantier)
# ------------------------------------------------------------------------------
FONCTIONS_SIGNATAIRES = (
    "Chef de laboratoire",
    "Responsable d'essai",
    "Coordinateur d'essai",
    "L'ingénieur chargé de dossier",
    "Responsable de dossier",
)
MAX_SIGNATAIRES = 5
# Intitulé de la case de visa sur le PV (celui de « Chef de laboratoire » est
# conservé tel qu'il figurait déjà sur les PV de LGV CASA SUD)
_TITRES_VISA = {
    "Chef de laboratoire": "Visa Chef du laboratoire",
    "Responsable d'essai": "Visa Responsable d'essai",
    "Coordinateur d'essai": "Visa Coordinateur d'essai",
    "L'ingénieur chargé de dossier": "Visa Ingénieur chargé de dossier",
    "Responsable de dossier": "Visa Responsable de dossier",
}
# Ordre d'affichage sur le PV, de gauche à droite
_ORDRE_VISA = (
    "L'ingénieur chargé de dossier",
    "Responsable de dossier",
    "Responsable d'essai",
    "Coordinateur d'essai",
    "Chef de laboratoire",
)
# Signataires historiques de LGV CASA SUD (repris tant qu'aucun n'est enregistré)
SIGNATAIRES_LGV = [
    {"nom": "O.IKKEN", "fonction": "Responsable d'essai"},
    {"nom": "H.BAALLAL", "fonction": "Chef de laboratoire"},
]


def nettoyer_signataires(brut):
    """Liste [{"nom", "fonction"}] valide (nom non vide, fonction reconnue,
    3 maximum). Accepte une liste ou un JSON sous forme de texte."""
    if isinstance(brut, str):
        try:
            brut = json.loads(brut)
        except Exception:
            return []
    if not isinstance(brut, list):
        return []
    res = []
    for e in brut:
        if not isinstance(e, dict):
            continue
        nom = str(e.get("nom") or "").strip()
        fonction = str(e.get("fonction") or "").strip()
        if nom and fonction in FONCTIONS_SIGNATAIRES:
            res.append({"nom": nom, "fonction": fonction})
    return res[:MAX_SIGNATAIRES]


# ------------------------------------------------------------------------------
# BÉTONS UTILISÉS SUR LE CHANTIER (classe + dosage + type de ciment)
# ------------------------------------------------------------------------------
CLASSES_BETON_CHANTIER = (
    "C20/25", "C25/30", "C30/37", "C35/45", "C40/50", "C45/55", "C50/60", "C55/67",
)


def nettoyer_betons(brut):
    """Liste [{"classe", "dosage", "ciment"}] valide, sans doublon.
    Accepte une liste ou un JSON sous forme de texte."""
    if isinstance(brut, str):
        try:
            brut = json.loads(brut)
        except Exception:
            return []
    res = []
    for e in brut if isinstance(brut, list) else []:
        if not isinstance(e, dict):
            continue
        b = {k: str(e.get(k) or "").strip() for k in ("classe", "dosage", "ciment")}
        if b["classe"] in CLASSES_BETON_CHANTIER and b not in res:  # seule la classe est obligatoire
            res.append(b)
    return sorted(res, key=lambda b: CLASSES_BETON_CHANTIER.index(b["classe"]))


def editeur_betons(existants, cle):
    """Tableau de choix des bétons. Renvoie les lignes saisies (non validées)."""
    st.markdown("**🧱 Bétons du chantier** — Classe, dosage et type de ciment")
    st.caption(
        "Cochez les bétons utilisés. Le dosage (kg/m³) et le ciment sont facultatifs. "
        "Pour un 2e dosage d'une même classe, ajoutez une ligne en bas du tableau."
    )
    existants = existants or []
    lignes = [{"utiliser": True, **b} for b in existants]
    deja = {b["classe"] for b in existants}
    lignes += [{"utiliser": False, "classe": c, "dosage": "", "ciment": ""}
               for c in CLASSES_BETON_CHANTIER if c not in deja]
    lignes.sort(key=lambda x: CLASSES_BETON_CHANTIER.index(x["classe"]))
    return st.data_editor(
        lignes, key=cle, num_rows="dynamic", hide_index=True, use_container_width=True,
        column_config={
            "utiliser": st.column_config.CheckboxColumn("Utiliser", default=True),
            "classe": st.column_config.SelectboxColumn(
                "Classe", options=list(CLASSES_BETON_CHANTIER), required=True),
            "dosage": st.column_config.TextColumn("Dosage (kg/m³)"),
            "ciment": st.column_config.TextColumn("Type de ciment"),
        },
    )


def valider_betons(lignes):
    """(liste des bétons cochés, message d'erreur ou None)."""
    choisis = [x for x in (lignes or []) if x.get("utiliser")]
    if any(not str(x.get("classe") or "").strip() for x in choisis):
        return [], "Béton coché sans classe : choisissez la classe."
    return nettoyer_betons(choisis), None


def libelle_beton(b):
    """Ex. « C30/37 TL350 CPJ45 » (valeur enregistrée dans `classe_beton`)."""
    dosage = b["dosage"]
    if dosage.isdigit():
        dosage = f"TL{dosage}"
    return " ".join(x for x in (b["classe"], dosage, b["ciment"]) if x)


def libelles_betons(projet_id=None):
    """Bétons définis pour le chantier ([] si aucun)."""
    pid = projet_id or projet_actif(st.session_state.get("user") or {})
    return [libelle_beton(b) for b in (get_projets().get(pid) or {}).get("betons") or []]


# ------------------------------------------------------------------------------
# CENTRALES À BÉTON DU CHANTIER
# ------------------------------------------------------------------------------
def nettoyer_centrales(brut):
    """Liste de noms de centrales, sans vide ni doublon (casse ignorée)."""
    if isinstance(brut, str):
        try:
            brut = json.loads(brut)
        except Exception:
            return []
    res = []
    for e in brut if isinstance(brut, list) else []:
        nom = str(e or "").strip()
        if nom and nom.upper() not in [r.upper() for r in res]:
            res.append(nom)
    return res


def editeur_centrales(existantes, cle):
    """Tableau de choix des centrales. Renvoie la liste des centrales cochées."""
    st.markdown("**🏭 Centrales à béton du chantier**")
    st.caption("Cochez les centrales utilisées. Pour une nouvelle centrale, "
               "ajoutez une ligne en bas du tableau et saisissez son nom.")
    existantes = existantes or []
    # Propositions : centrales déjà définies sur les autres chantiers
    connues = ["TG PREFA"]
    for info in get_projets().values():
        connues += info.get("centrales") or []
    lignes = [{"utiliser": n.upper() in [e.upper() for e in existantes], "centrale": n}
              for n in nettoyer_centrales(existantes + connues)]
    saisie = st.data_editor(
        lignes, key=cle, num_rows="dynamic", hide_index=True, use_container_width=True,
        column_config={
            "utiliser": st.column_config.CheckboxColumn("Utiliser", default=True),
            "centrale": st.column_config.TextColumn("Centrale à béton"),
        },
    )
    return nettoyer_centrales([x.get("centrale") for x in saisie if x.get("utiliser")])


def centrales_chantier(projet_id=None):
    """Centrales définies pour le chantier ([] si aucune)."""
    pid = projet_id or projet_actif(st.session_state.get("user") or {})
    return list((get_projets().get(pid) or {}).get("centrales") or [])


# ==============================================================================
# REGISTRE DES PROJETS (table Supabase `projets`)
# ==============================================================================
def charger_projets(supabase, force=False):
    """Charge le registre depuis Supabase dans la session (1 appel par session,
    sauf force=True, par exemple après la création d'un chantier)."""
    if not force and "projets_registre" in st.session_state:
        return st.session_state["projets_registre"]
    registre = {}
    source = "base"
    try:
        if not supabase:
            raise RuntimeError("Supabase non configuré")
        lignes_projets = fetch_all(supabase.table("projets").select("*").order("id"))
        for row in lignes_projets:
            if row.get("actif", True):
                registre[row["id"]] = {
                    "nom": row.get("nom") or row["id"],
                    "client": row.get("client") or "-",
                    "num_dossier": row.get("num_dossier") or "",
                    "ref_pv": row.get("ref_pv") or "",
                    "num_reception_depart": row.get("num_reception_depart"),
                    "logo_chantier": row.get("logo_chantier") or "",
                    "type_labo": row.get("type_labo") or "",
                    "intitule": row.get("intitule") or "",
                    "signataires": nettoyer_signataires(row.get("signataires")),
                    "betons": nettoyer_betons(row.get("betons")),
                    "centrales": nettoyer_centrales(row.get("centrales")),
                    "cree_par": row.get("cree_par"),
                }
    except Exception:
        # Table `projets` inaccessible (absente, réseau...) : registre de
        # secours en lecture seule. Une table lue avec succès mais VIDE n'est
        # PAS remplacée par le secours (sinon un chantier supprimé
        # réapparaîtrait).
        registre = {k: dict(v) for k, v in _PROJETS_REPLI.items()}
        source = "repli"
    st.session_state["projets_registre_source"] = source
    st.session_state["projets_registre"] = registre
    return registre


def get_projets():
    """Registre des projets de la session (dict id -> {nom, client, ...})."""
    if "projets_registre" in st.session_state:
        return st.session_state["projets_registre"]
    return {k: dict(v) for k, v in _PROJETS_REPLI.items()}


def registre_en_secours():
    """True si la table `projets` n'a pas pu être lue (registre de secours)."""
    return st.session_state.get("projets_registre_source") == "repli"


def _slug_projet(nom):
    s = unicodedata.normalize("NFKD", nom).encode("ascii", "ignore").decode()
    s = re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_").upper()
    return s[:40]


def creer_projet(supabase, nom, client, createur, num_dossier="", intitule="", signataires=None, ref_pv="", type_labo="", num_reception_depart=None, logo=None, betons=None, centrales=None):
    """Crée un chantier. Retourne (True, projet_id) ou (False, message).
    Réservé aux rôles admin / responsable_chantier (vérifié ici, pas
    seulement dans l'interface)."""
    user = st.session_state.get("user") or {}
    if user.get("role") not in ROLES_CREATEURS_PROJET:
        return False, "Votre rôle ne permet pas de créer un chantier."
    nom = (nom or "").strip()
    client = (client or "").strip()
    num_dossier = (num_dossier or "").strip()
    intitule = (intitule or "").strip()
    ref_pv = (ref_pv or "").strip()
    type_labo = (type_labo or "").strip()
    signataires = nettoyer_signataires(signataires)
    if len(nom) < 3:
        return False, "Le nom du chantier doit contenir au moins 3 caractères."
    if not client:
        return False, "Le client est obligatoire."
    if not signataires:
        return False, ("Indiquez au moins une personne qui signe les PV "
                       "(nom et fonction).")
    betons, err_betons = valider_betons(betons)
    if err_betons:
        return False, err_betons
    pid = _slug_projet(nom)
    if not pid:
        return False, "Nom de chantier invalide."
    if not supabase:
        return False, "Client Supabase non configuré."
    try:
        existe = supabase.table("projets").select("id, cree_par").eq("id", pid).execute()
        if existe.data:
            if existe.data[0].get("cree_par") == createur:
                # Le chantier a déjà été créé par cette même personne (création
                # précédente dont l'accès n'avait pas été enregistré) : on le
                # reprend au lieu de bloquer.
                st.session_state["_creation_reprise"] = True
                charger_projets(supabase, force=True)
                return True, pid
            return False, (f"Un chantier avec l'identifiant {pid} existe déjà"
                           " (créé par une autre personne). Choisissez un autre nom.")
        ligne = {"id": pid, "nom": nom, "client": client, "num_dossier": num_dossier,
                 "cree_par": createur, "actif": True}
        ligne["signataires"] = signataires
        if betons:  # colonne `betons` (jsonb)
            ligne["betons"] = betons
        if nettoyer_centrales(centrales):  # colonne `centrales` (jsonb)
            ligne["centrales"] = nettoyer_centrales(centrales)
        if intitule:  # colonne facultative : n'est envoyée que si renseignée
            ligne["intitule"] = intitule
        if ref_pv:  # colonne facultative `ref_pv` (préfixe du « RE N° » des PV)
            ligne["ref_pv"] = ref_pv
        if type_labo and type_labo != TYPE_LABO_DEFAUT:  # colonne facultative `type_labo`
            ligne["type_labo"] = type_labo
        depart = _entier_positif(num_reception_depart)
        if depart:  # colonne facultative `num_reception_depart` (1er N° de réception)
            ligne["num_reception_depart"] = depart
        if logo:  # colonne facultative `logo_chantier` (image PNG en base64)
            ligne["logo_chantier"] = preparer_logo(logo)
        supabase.table("projets").insert(ligne).execute()
    except ValueError as e:  # logo invalide
        return False, str(e)
    except Exception as e:
        return False, _msg_erreur_projets(e)
    charger_projets(supabase, force=True)
    return True, pid


# ==============================================================================
# ACCÈS PAR UTILISATEUR
# ==============================================================================
def liste_projets_utilisateur(user_info):
    """Projets auxquels l'utilisateur a accès (l'admin les voit tous).
    Les identifiants inconnus du registre sont ignorés."""
    if not user_info:
        return []
    registre = get_projets()
    if user_info.get("role") == "admin":
        return list(registre.keys())
    projets = [p for p in (user_info.get("projets_autorises") or []) if p in registre]
    # Un responsable de chantier voit toujours les chantiers qu'il a créés,
    # même si l'enregistrement de son accès en base a échoué.
    if user_info.get("role") == "responsable_chantier":
        for pid, info in registre.items():
            if info.get("cree_par") and info.get("cree_par") == user_info.get("username") \
                    and pid not in projets:
                projets.append(pid)
    return projets


def projet_actif(user_info):
    """Projet actif de la session (choisi via le sélecteur), avec repli sur
    le premier projet autorisé."""
    projets_dispo = liste_projets_utilisateur(user_info)
    if not projets_dispo:
        return None
    choix = st.session_state.get("projet_actif")
    if choix in projets_dispo:
        return choix
    return projets_dispo[0]


def afficher_selecteur_projet(user_info):
    """Sélecteur de projet actif (barre latérale). Silencieux s'il n'y a
    qu'un seul projet, mais fixe quand même le projet actif en session."""
    projets_dispo = liste_projets_utilisateur(user_info)
    registre = get_projets()
    if not projets_dispo:
        st.session_state["projet_actif"] = None
        return
    if len(projets_dispo) == 1:
        st.session_state["projet_actif"] = projets_dispo[0]
        return

    labels = [libelle_projet(p) for p in projets_dispo]
    courant = st.session_state.get("projet_actif")
    index_defaut = projets_dispo.index(courant) if courant in projets_dispo else 0

    st.markdown("---")
    # Sélection demandée par le code (ex : chantier qui vient d'être créé) :
    # doit être posée AVANT la création du widget.
    a_selectionner = st.session_state.pop("_projet_a_selectionner", None)
    if a_selectionner in projets_dispo:
        st.session_state["selecteur_projet_actif"] = libelle_projet(a_selectionner)
    elif st.session_state.get("selecteur_projet_actif") not in labels:
        st.session_state.pop("selecteur_projet_actif", None)
    choix_label = st.selectbox(
        "📁 Projet actif", labels, index=index_defaut, key="selecteur_projet_actif"
    )
    st.session_state["projet_actif"] = projets_dispo[labels.index(choix_label)]


def libelle_projet(projet_id):
    """Nom, client et N° de dossier (s'il existe), pour les listes déroulantes."""
    info = get_projets().get(projet_id)
    if not info:
        return projet_id or "-"
    txt = f"{info['nom']} ({info['client']})"
    if info.get("num_dossier"):
        txt += f" - Dossier {info['num_dossier']}"
    return txt


def client_projet(projet_id=None):
    """Client du projet (par défaut : le projet actif de la session)."""
    pid = projet_id or projet_actif(st.session_state.get("user") or {})
    return (get_projets().get(pid) or {}).get("client") or "-"


# Valeurs historiques du chantier LGV CASA SUD (reprises telles quelles tant que
# l'intitulé / le N° de dossier ne sont pas renseignés pour ce chantier).
def chantier_pv(defaut_lgv, projet_id=None):
    """Texte de la case « Chantier » des PV : intitulé du projet, sinon son
    nom ; pour LGV CASA SUD sans intitulé, le texte historique `defaut_lgv`."""
    pid = projet_id or projet_actif(st.session_state.get("user") or {})
    info = get_projets().get(pid) or {}
    if info.get("intitule"):
        return info["intitule"]
    if pid == PROJET_PAR_DEFAUT:
        return defaut_lgv
    return info.get("nom") or "-"


TYPES_LABO = ["Laboratoire de Contrôle Externe", "Laboratoire de Contrôle Extérieur"]
TYPE_LABO_DEFAUT = TYPES_LABO[0]


def type_labo(projet_id=None):
    """Intitulé du laboratoire affiché sur les PV de béton du chantier
    (« Laboratoire de Contrôle Externe » par défaut)."""
    pid = projet_id or projet_actif(st.session_state.get("user") or {})
    valeur = ((get_projets().get(pid) or {}).get("type_labo") or "").strip()
    return valeur if valeur in TYPES_LABO else TYPE_LABO_DEFAUT


def preparer_logo(donnees):
    """Image envoyée (PNG/JPG, 2 Mo max) -> PNG réduit (400x200 max) en base64.
    Lève ValueError avec un message lisible si le fichier est invalide."""
    import base64
    import io

    if not donnees:
        return None
    if len(donnees) > 2 * 1024 * 1024:
        raise ValueError("Logo trop volumineux (2 Mo maximum).")
    try:
        from PIL import Image

        img = Image.open(io.BytesIO(donnees))
        img.load()
    except Exception:
        raise ValueError("Fichier image invalide (PNG ou JPG attendu).")
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA")
    img.thumbnail((400, 200))
    sortie = io.BytesIO()
    img.save(sortie, "PNG", optimize=True)
    return base64.b64encode(sortie.getvalue()).decode("ascii")


def logo_chantier_b64(projet_id=None):
    """Logo du chantier (PNG en base64), ou "" s'il n'y en a pas."""
    pid = projet_id or projet_actif(st.session_state.get("user") or {})
    return (get_projets().get(pid) or {}).get("logo_chantier") or ""


def logo_chantier_bytes(projet_id=None):
    """Logo du chantier décodé (octets PNG), ou None."""
    import base64

    b64 = logo_chantier_b64(projet_id)
    try:
        return base64.b64decode(b64) if b64 else None
    except Exception:
        return None


def _entier_positif(valeur):
    """Entier >= 1, ou None (vide, 0, texte invalide)."""
    try:
        n = int(float(str(valeur).strip().replace(",", ".")))
    except (TypeError, ValueError):
        return None
    return n if n >= 1 else None


def num_reception_depart(projet_id=None):
    """N° de démarrage des réceptions défini pour le chantier (ou None)."""
    pid = projet_id or projet_actif(st.session_state.get("user") or {})
    return _entier_positif((get_projets().get(pid) or {}).get("num_reception_depart"))


def fetch_all(query, taille=1000):
    """Exécute une requête Supabase en la paginant (.range) et renvoie TOUTES
    les lignes sous forme de liste. Contourne le plafond « Max rows » de
    l'API (1000 lignes par défaut), qui tronque les résultats sans erreur.

    `query` : requête de lecture construite SANS .execute().
    Elle doit avoir un .order() stable (ex. .order("id")), sinon des lignes
    peuvent être sautées ou répétées d'une page à l'autre. Si le tri porte
    sur une colonne non unique, ajouter .order("id") en second critère.
    `taille` doit rester <= au réglage « Max rows » de Supabase."""
    lignes, debut = [], 0
    while True:
        res = query.range(debut, debut + taille - 1).execute()
        bloc = res.data or []
        lignes.extend(bloc)
        if len(bloc) < taille:  # dernière page
            break
        debut += taille
    return lignes


def prochain_num_reception(supabase, projet_id):
    """Prochain N° de réception du chantier : le plus grand des deux entre le
    N° de démarrage défini sur le chantier (1 par défaut) et le plus grand N°
    purement numérique déjà utilisé dans suivi_betonnage + 1. Les anciennes
    références non numériques (ex. « B/395 », « TEST05 ») sont ignorées.
    Retourne un entier, ou None si la base est inaccessible."""
    try:
        plus_grand = 0
        lignes = fetch_all(
            supabase.table("suivi_betonnage")
            .select("num_reception")
            .eq("projet_id", projet_id)
            .order("id")
        )
        for ligne in lignes:
            val = str(ligne.get("num_reception") or "").strip()
            if val.isdigit():
                plus_grand = max(plus_grand, int(val))
        return max(num_reception_depart(projet_id) or 1, plus_grand + 1)
    except Exception:
        return None


def ref_pv(defaut_lgv, projet_id=None):
    """Préfixe du « RE N° » des PV (ex. 25/260/LGV/ B/) : celui saisi à la
    création du chantier ; pour LGV CASA SUD sans valeur, la valeur historique
    `defaut_lgv` ; pour un autre chantier sans valeur, « - »."""
    pid = projet_id or projet_actif(st.session_state.get("user") or {})
    info = get_projets().get(pid) or {}
    if info.get("ref_pv"):
        return info["ref_pv"]
    return defaut_lgv if pid == PROJET_PAR_DEFAUT else "-"


def dossier_pv(defaut_lgv, projet_id=None):
    """N° de dossier des PV : celui du projet ; pour LGV CASA SUD sans N°
    renseigné, la valeur historique `defaut_lgv`."""
    pid = projet_id or projet_actif(st.session_state.get("user") or {})
    info = get_projets().get(pid) or {}
    if info.get("num_dossier"):
        return info["num_dossier"]
    return defaut_lgv if pid == PROJET_PAR_DEFAUT else "-"


def _signataires_effectifs(projet_id=None):
    pid = projet_id or projet_actif(st.session_state.get("user") or {})
    info = get_projets().get(pid) or {}
    sig = info.get("signataires") or []
    if sig:
        return sig
    if pid == PROJET_PAR_DEFAUT:
        return SIGNATAIRES_LGV
    # Chantier sans signataire enregistré : cases de visa vides (à signer à
    # la main) plutôt que les noms d'un autre chantier.
    return [{"nom": "", "fonction": "Responsable d'essai"},
            {"nom": "", "fonction": "Chef de laboratoire"}]


def visas_pv(projet_id=None):
    """Cases de visa du PV, de gauche à droite : liste de (titre, nom)."""
    ordre = {f: i for i, f in enumerate(_ORDRE_VISA)}
    tri = sorted(_signataires_effectifs(projet_id), key=lambda e: ordre.get(e["fonction"], 9))
    return [(_TITRES_VISA[e["fonction"]], e["nom"]) for e in tri]


def colonnes_visas(n):
    """Colonnes Excel (1 à 8, début-fin) occupées par n cases de visa."""
    return {
        1: [(3, 6)],
        2: [(2, 4), (6, 8)],
        3: [(1, 2), (4, 5), (7, 8)],
        4: [(1, 2), (3, 4), (5, 6), (7, 8)],
        5: [(1, 2), (3, 4), (5, 5), (6, 7), (8, 8)],
    }[max(1, min(n, 5))]


def nom_signataire(fonction, projet_id=None):
    """Nom du signataire ayant cette fonction sur le chantier ('' si aucun)."""
    for e in _signataires_effectifs(projet_id):
        if e["fonction"] == fonction:
            return e["nom"]
    return ""


def nom_projet(projet_id):
    """Libellé lisible d'un identifiant de projet (pour affichage)."""
    info = get_projets().get(projet_id)
    return info["nom"] if info else (projet_id or "-")


def filtrer_par_projet(query, user_info, colonne="projet_id"):
    """Filtre `.in_(colonne, [...])` selon les projets autorisés. Aucun
    projet autorisé => filtre impossible (jamais "tout")."""
    if not user_info:
        return query.in_(colonne, ["__aucun_projet_autorise__"])
    projets = liste_projets_utilisateur(user_info)
    if not projets:
        return query.in_(colonne, ["__aucun_projet_autorise__"])
    return query.in_(colonne, projets)


def filtrer_projet_actif(query, colonne="projet_id"):
    """Restreint une requête Supabase au SEUL projet actif de la session.
    À utiliser sur toute lecture faite à partir d'un identifiant (id,
    betonnage_id, scan QR...)."""
    pid = projet_actif(st.session_state.get("user") or {})
    if not pid:
        return query.eq(colonne, "__aucun_projet_autorise__")
    return query.eq(colonne, pid)


# ==============================================================================
# DROITS, MODIFICATION ET SUPPRESSION D'UN CHANTIER
# ==============================================================================
def peut_modifier_projet(user_info, projet_id):
    """Admin : tous les chantiers. Responsable de chantier : ceux auxquels
    il a accès."""
    if not user_info:
        return False
    if user_info.get("role") == "admin":
        return True
    return (
        user_info.get("role") == "responsable_chantier"
        and projet_id in liste_projets_utilisateur(user_info)
    )


def peut_supprimer_projet(user_info, projet_id):
    """Admin : tous les chantiers. Responsable de chantier : uniquement ceux
    qu'il a lui-même créés (la suppression efface aussi les données)."""
    if not user_info:
        return False
    if user_info.get("role") == "admin":
        return True
    info = get_projets().get(projet_id) or {}
    return (
        user_info.get("role") == "responsable_chantier"
        and bool(info.get("cree_par"))
        and info.get("cree_par") == user_info.get("username")
    )


def _msg_erreur_projets(e):
    txt = str(e)
    if "centrales" in txt:
        return ("Colonne manquante dans la table `projets` : exécutez le script "
                f"ajout_centrales_projets.sql dans Supabase. ({txt})")
    if "betons" in txt:
        return ("Colonne manquante dans la table `projets` : exécutez le script "
                f"ajout_betons_projets.sql dans Supabase. ({txt})")
    if "signataires" in txt or "intitule" in txt or "num_dossier" in txt or "ref_pv" in txt or "type_labo" in txt or "num_reception_depart" in txt or "logo_chantier" in txt:
        return ("Colonne manquante dans la table `projets` : exécutez le script "
                f"ajout_table_projets.sql dans Supabase. ({txt})")
    return f"Erreur Supabase : {txt}"


def _projet_en_base(supabase, projet_id):
    res = supabase.table("projets").select("id").eq("id", projet_id).execute()
    return bool(res.data)


def modifier_projet(supabase, projet_id, nom, client, num_dossier, intitule="", signataires=None, ref_pv=None, type_labo=None, num_reception_depart=None, logo=None, supprimer_logo=False, betons=None, centrales=None):
    """Modifie nom, client et N° de dossier. L'identifiant ne change jamais
    (les données y sont rattachées). Retourne (ok, message)."""
    user = st.session_state.get("user") or {}
    if not peut_modifier_projet(user, projet_id):
        return False, "Vous n'avez pas le droit de modifier ce chantier."
    nom, client, num_dossier = (nom or "").strip(), (client or "").strip(), (num_dossier or "").strip()
    intitule = (intitule or "").strip()
    if len(nom) < 3:
        return False, "Le nom du chantier doit contenir au moins 3 caractères."
    if not client:
        return False, "Le client est obligatoire."
    if signataires is not None:
        signataires = nettoyer_signataires(signataires)
        if not signataires:
            return False, ("Indiquez au moins une personne qui signe les PV "
                           "(nom et fonction).")
    if betons is not None:  # None = inchangé
        betons, err_betons = valider_betons(betons)
        if err_betons:
            return False, err_betons
    try:
        if not _projet_en_base(supabase, projet_id):
            return False, ("Ce chantier n'est pas enregistré dans la table `projets` "
                           "(exécutez ajout_table_projets.sql).")
        valeurs = {"nom": nom, "client": client, "num_dossier": num_dossier}
        if intitule != ((get_projets().get(projet_id) or {}).get("intitule") or ""):
            valeurs["intitule"] = intitule or None  # seulement si modifié
        if signataires is not None and signataires != (
                (get_projets().get(projet_id) or {}).get("signataires") or []):
            valeurs["signataires"] = signataires
        if betons is not None and betons != (
                (get_projets().get(projet_id) or {}).get("betons") or []):
            valeurs["betons"] = betons or None
        if centrales is not None:  # None = inchangé
            centrales = nettoyer_centrales(centrales)
            if centrales != ((get_projets().get(projet_id) or {}).get("centrales") or []):
                valeurs["centrales"] = centrales or None
        if ref_pv is not None:
            ref_pv = (ref_pv or "").strip()
            if ref_pv != ((get_projets().get(projet_id) or {}).get("ref_pv") or ""):
                valeurs["ref_pv"] = ref_pv or None  # seulement si modifié
        if type_labo is not None:
            type_labo = (type_labo or "").strip()
            actuel = (get_projets().get(projet_id) or {}).get("type_labo") or ""
            if type_labo != (actuel or TYPE_LABO_DEFAUT):
                valeurs["type_labo"] = None if type_labo == TYPE_LABO_DEFAUT else type_labo
        if num_reception_depart is not None:  # None = inchangé ; 0 = aucun N° de départ
            nouveau_depart = _entier_positif(num_reception_depart)
            actuel_depart = _entier_positif((get_projets().get(projet_id) or {}).get("num_reception_depart"))
            if nouveau_depart != actuel_depart:
                valeurs["num_reception_depart"] = nouveau_depart
        if supprimer_logo:
            valeurs["logo_chantier"] = None
        elif logo:
            valeurs["logo_chantier"] = preparer_logo(logo)
        supabase.table("projets").update(valeurs).eq("id", projet_id).execute()
    except ValueError as e:  # logo invalide
        return False, str(e)
    except Exception as e:
        return False, _msg_erreur_projets(e)
    charger_projets(supabase, force=True)
    return True, "Chantier mis à jour."


def compter_donnees_projet(supabase, projet_id):
    """(nb fiches de bétonnage, nb éprouvettes) du chantier, None si inconnu."""
    def _n(table):
        try:
            r = supabase.table(table).select("id", count="exact").eq("projet_id", projet_id).limit(1).execute()
            return r.count
        except Exception:
            return None
    return _n("suivi_betonnage"), _n("suivi_controle_beton")


def supprimer_projet(supabase, projet_id):
    """Supprime DÉFINITIVEMENT un chantier et toutes ses données (fiches de
    bétonnage et éprouvettes), puis retire l'accès à tous les utilisateurs
    (pour qu'un chantier recréé plus tard avec le même nom ne redonne pas
    l'accès aux anciens utilisateurs). Retourne (ok, message)."""
    user = st.session_state.get("user") or {}
    if not peut_supprimer_projet(user, projet_id):
        return False, "Vous n'avez pas le droit de supprimer ce chantier."
    try:
        if not _projet_en_base(supabase, projet_id):
            return False, ("Ce chantier n'est pas enregistré dans la table `projets` "
                           "(exécutez ajout_table_projets.sql).")
        supabase.table("suivi_controle_beton").delete().eq("projet_id", projet_id).execute()
        supabase.table("suivi_betonnage").delete().eq("projet_id", projet_id).execute()
        supabase.table("projets").delete().eq("id", projet_id).execute()
        # Retirer ce chantier des accès de tous les utilisateurs
        lignes_users = fetch_all(
            supabase.table("app_users").select("username, projets_autorises").order("username")
        )
        for row in lignes_users:
            liste = [p.strip() for p in (row.get("projets_autorises") or "").split(",") if p.strip()]
            if projet_id in liste:
                liste.remove(projet_id)
                supabase.table("app_users").update(
                    {"projets_autorises": ",".join(liste)}
                ).eq("username", row["username"]).execute()
    except Exception as e:
        return False, f"Erreur Supabase : {e}"
    charger_projets(supabase, force=True)
    if st.session_state.get("projet_actif") == projet_id:
        st.session_state["projet_actif"] = None
    return True, "Chantier supprimé."


# ==============================================================================
# ACCÈS DU CRÉATEUR (table app_users)
# ==============================================================================
def compte_en_base(supabase, username):
    """True si le compte existe dans la table app_users (nécessaire pour
    enregistrer l'accès à un nouveau chantier)."""
    try:
        res = supabase.table("app_users").select("username").eq("username", username).execute()
        return bool(res.data)
    except Exception:
        return False


def attribuer_acces(supabase, username, projet_id):
    """Ajoute projet_id aux chantiers autorisés de l'utilisateur (mise à jour
    ciblée : ne touche ni au mot de passe ni au rôle). Retourne (ok, erreur)."""
    try:
        res = supabase.table("app_users").select("projets_autorises").eq("username", username).execute()
        if not res.data:
            return False, f"Le compte {username} n'existe pas dans la table app_users."
        actuels = [p.strip() for p in (res.data[0].get("projets_autorises") or "").split(",") if p.strip()]
        if projet_id not in actuels:
            actuels.append(projet_id)
        supabase.table("app_users").update(
            {"projets_autorises": ",".join(actuels)}
        ).eq("username", username).execute()
        return True, None
    except Exception as e:
        return False, str(e)


# ==============================================================================
# ÉQUIPE DU CHANTIER (comptes que le responsable de chantier peut gérer)
# ==============================================================================
# Rôles qu'un responsable de chantier peut attribuer, modifier ou retirer. Le
# rôle `admin` ne peut être donné que par un administrateur.
ROLES_EQUIPE = {
    "laboratoire": "Technicien(ne) laboratoire (essais + bétonnage)",
    "coordinateur_essais": "Coordinateur(trice) des essais (mêmes accès qu'un(e) technicien(ne) laboratoire)",
    "responsable_dossier": "Responsable de dossier (mêmes accès qu'un(e) technicien(ne) laboratoire)",
    "ingenieur_dossier": "L'ingénieur(e) chargé(e) de dossier (mêmes accès qu'un(e) technicien(ne) laboratoire)",
    "chef_laboratoire": "Chef(fe) du laboratoire (mêmes accès qu'un(e) technicien(ne) laboratoire)",
    "restricted_betonnage": "Opérateur(trice) bétonnage (saisie du suivi de bétonnage)",
    "user": "Consultation (lecture seule)",
}


# Rôles proposés à l'AJOUT d'un membre : en plus de ROLES_EQUIPE, un responsable
# de chantier peut ajouter un autre responsable de chantier (pour valider les PV
# du même chantier). Ce collègue n'est ensuite modifiable / retirable que par un
# administrateur (il n'est pas dans ROLES_EQUIPE), ce qui évite qu'un responsable
# change le mot de passe ou supprime l'accès d'un collègue de même niveau.
ROLES_EQUIPE_AJOUT = {
    "responsable_chantier": "Responsable de chantier (valide les PV, gère le chantier)",
    **ROLES_EQUIPE,
}


def _liste_projets_texte(texte):
    return [p.strip() for p in (texte or "").split(",") if p.strip()]


def projets_gerables(user_info):
    """Chantiers dont l'utilisateur peut gérer l'équipe (admin, responsable
    de chantier : ceux auxquels il a accès)."""
    if not user_info or user_info.get("role") not in ROLES_CREATEURS_PROJET:
        return []
    return liste_projets_utilisateur(user_info)


def _utilisateur_session():
    return st.session_state.get("user") or {}


def _lire_compte(supabase, username):
    res = supabase.table("app_users").select(
        "username, role, can_edit, projets_autorises"
    ).eq("username", username).execute()
    if not res.data:
        return None
    row = res.data[0]
    return {
        "username": row["username"],
        "role": row.get("role"),
        "can_edit": bool(row.get("can_edit")),
        "projets": _liste_projets_texte(row.get("projets_autorises")),
    }


def lister_equipe(supabase, projet_id):
    """Comptes ayant accès à ce chantier (hors administrateurs). Chaque entrée :
    username, role, can_edit, partage (compte aussi rattaché à un chantier que
    le responsable ne gère pas), gerable (rôle d'équipe, modifiable)."""
    user = _utilisateur_session()
    gerables = set(projets_gerables(user))
    if projet_id not in gerables:
        return []
    try:
        res = supabase.table("app_users").select(
            "username, role, can_edit, projets_autorises"
        ).execute()
    except Exception:
        return []
    membres = []
    for row in res.data or []:
        projets = _liste_projets_texte(row.get("projets_autorises"))
        role = row.get("role")
        if projet_id not in projets or role == "admin":
            continue
        membres.append({
            "username": row["username"],
            "role": role,
            "can_edit": bool(row.get("can_edit")),
            "partage": bool(set(projets) - gerables),
            "gerable": role in ROLES_EQUIPE and row["username"] != user.get("username"),
        })
    return sorted(membres, key=lambda m: m["username"])


def _verifier_gestion(projet_id=None):
    user = _utilisateur_session()
    gerables = projets_gerables(user)
    if not gerables:
        return None, "Vous n'avez pas le droit de gérer une équipe."
    if projet_id is not None and projet_id not in gerables:
        return None, "Vous ne gérez pas ce chantier."
    return user, None


def ajouter_membre(supabase, username, password, role, can_edit, projets, noms_reserves=()):
    """Crée un NOUVEAU compte rattaché uniquement aux chantiers `projets`
    (qui doivent tous être gérés par l'appelant). Retourne (ok, message)."""
    user, err = _verifier_gestion()
    if err:
        return False, err
    username = (username or "").strip().upper()
    password = password or ""
    projets = list(dict.fromkeys(projets or []))
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{2,29}", username):
        return False, ("Nom d'utilisateur invalide : 3 à 30 caractères (lettres, "
                       "chiffres, point, tiret).")
    if username in {n.upper() for n in noms_reserves}:
        return False, "Ce nom d'utilisateur est réservé. Choisissez-en un autre."
    err_mdp = securite.valider_mot_de_passe(password, username)
    if err_mdp:
        return False, err_mdp
    if role not in ROLES_EQUIPE_AJOUT:
        return False, "Rôle non autorisé pour un responsable de chantier."
    if not projets:
        return False, "Sélectionnez au moins un chantier."
    gerables = set(projets_gerables(user))
    if any(p not in gerables for p in projets):
        return False, "Vous ne gérez pas ce chantier."
    try:
        if _lire_compte(supabase, username):
            return False, (f"Le nom {username} existe déjà. Pour donner accès à ce chantier à un "
                           "compte existant, utilisez « Ajouter un compte existant ».")
        supabase.table("app_users").insert({
            "username": username, "password": securite.hasher_mot_de_passe(password), "role": role,
            "can_edit": bool(can_edit), "projets_autorises": ",".join(projets),
        }).execute()
    except Exception as e:
        return False, f"Erreur Supabase : {e}"
    return True, f"Compte {username} créé et rattaché au chantier."


def rattacher_compte(supabase, username, projet_id):
    """Donne accès à ce chantier à un compte EXISTANT qui n'a plus accès à
    aucun chantier (par exemple un membre retiré d'une équipe). Un compte
    déjà utilisé sur un autre chantier ne peut pas être rattaché ici : sinon
    le responsable de cet autre chantier perdrait la main sur son propre
    membre. Dans ce cas, c'est un administrateur qui fait le lien."""
    user, err = _verifier_gestion(projet_id)
    if err:
        return False, err
    username = (username or "").strip().upper()
    indisponible = (f"Aucun compte disponible nommé {username or '…'} (introuvable, ou déjà "
                    "utilisé sur un autre chantier : demandez à un administrateur).")
    if not username or username == user.get("username"):
        return False, "Nom d'utilisateur invalide."
    try:
        compte = _lire_compte(supabase, username)
        if not compte or compte["role"] not in ROLES_EQUIPE or compte["projets"]:
            return False, indisponible
        supabase.table("app_users").update(
            {"projets_autorises": projet_id}
        ).eq("username", username).execute()
    except Exception as e:
        return False, f"Erreur Supabase : {e}"
    return True, f"{username} a maintenant accès à ce chantier."


def comptes_a_ajouter(supabase, projet_id):
    """Comptes existants que l'appelant peut ajouter à ce chantier : ceux qui
    sont déjà sur un de ses chantiers, ou sur aucun. Un compte utilisé
    uniquement chez un autre responsable reste réservé à l'administrateur."""
    user, err = _verifier_gestion(projet_id)
    if err:
        return []
    gerables = set(projets_gerables(user))
    try:
        res = supabase.table("app_users").select("username, role, projets_autorises").execute()
    except Exception:
        return []
    noms = []
    for row in res.data or []:
        projets = set(_liste_projets_texte(row.get("projets_autorises")))
        if (row.get("role") in ROLES_EQUIPE_AJOUT and row["username"] != user.get("username")
                and projet_id not in projets and (not projets or projets & gerables)):
            noms.append(row["username"])
    return sorted(noms)


def ajouter_compte_existant(supabase, username, projet_id):
    """Ajoute ce chantier aux accès d'un compte existant (mot de passe et rôle
    inchangés, autres chantiers conservés). Retourne (ok, message)."""
    if username not in comptes_a_ajouter(supabase, projet_id):
        return False, "Ce compte ne peut pas être ajouté : demandez à un administrateur."
    ok, err = attribuer_acces(supabase, username, projet_id)
    if not ok:
        return False, f"Erreur Supabase : {err}"
    return True, f"{username} a maintenant accès à ce chantier."


def _compte_gerable(supabase, username, exclusif):
    """(compte, erreur) : compte à rôle d'équipe, différent de l'appelant ;
    si `exclusif`, doit appartenir uniquement à des chantiers gérés par l'appelant."""
    user, err = _verifier_gestion()
    if err:
        return None, err
    username = (username or "").strip().upper()
    if username == user.get("username"):
        return None, "Vous ne pouvez pas modifier votre propre compte ici."
    compte = _lire_compte(supabase, username)
    if not compte:
        return None, f"Aucun compte {username} trouvé."
    if compte["role"] not in ROLES_EQUIPE:
        return None, "Ce compte ne peut pas être géré par un responsable de chantier."
    if exclusif and set(compte["projets"]) - set(projets_gerables(user)):
        return None, ("Ce compte est aussi rattaché à un autre chantier : seul un "
                      "administrateur peut le modifier ou le supprimer. Vous pouvez "
                      "seulement le retirer de votre chantier.")
    return compte, None


def modifier_membre(supabase, username, role, can_edit, nouveau_mdp=""):
    """Change le rôle / le droit de modification / le mot de passe d'un membre
    qui n'appartient qu'à des chantiers du responsable."""
    try:
        compte, err = _compte_gerable(supabase, username, exclusif=True)
        if err:
            return False, err
        if role not in ROLES_EQUIPE:
            return False, "Rôle non autorisé pour un responsable de chantier."
        valeurs = {"role": role, "can_edit": bool(can_edit)}
        if nouveau_mdp:
            err_mdp = securite.valider_mot_de_passe(nouveau_mdp, compte["username"])
            if err_mdp:
                return False, err_mdp
            valeurs["password"] = securite.hasher_mot_de_passe(nouveau_mdp)
        supabase.table("app_users").update(valeurs).eq("username", compte["username"]).execute()
    except Exception as e:
        return False, f"Erreur Supabase : {e}"
    return True, f"Compte {compte['username']} mis à jour."


def retirer_membre(supabase, username, projet_id):
    """Retire l'accès à CE chantier (les autres chantiers du compte restent)."""
    try:
        user, err = _verifier_gestion(projet_id)
        if err:
            return False, err
        compte, err = _compte_gerable(supabase, username, exclusif=False)
        if err:
            return False, err
        if projet_id not in compte["projets"]:
            return False, f"{compte['username']} n'a pas accès à ce chantier."
        restants = [p for p in compte["projets"] if p != projet_id]
        supabase.table("app_users").update(
            {"projets_autorises": ",".join(restants)}
        ).eq("username", compte["username"]).execute()
    except Exception as e:
        return False, f"Erreur Supabase : {e}"
    return True, f"{compte['username']} n'a plus accès à ce chantier."


def supprimer_compte_membre(supabase, username):
    """Supprime définitivement un compte qui n'appartient qu'à des chantiers
    du responsable."""
    try:
        compte, err = _compte_gerable(supabase, username, exclusif=True)
        if err:
            return False, err
        supabase.table("app_users").delete().eq("username", compte["username"]).execute()
    except Exception as e:
        return False, f"Erreur Supabase : {e}"
    return True, f"Compte {compte['username']} supprimé."
