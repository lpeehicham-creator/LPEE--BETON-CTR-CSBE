import streamlit as st
import pandas as pd
from datetime import datetime, date
from audit_log import enregistrer_modification, afficher_historique_modifications
import projets_config
import scan_bl

# ==============================================================================
# CLASSES DE BÉTON
# ==============================================================================
# Classes avec dosage / adjuvant, proposées en plus de la liste de base.
CLASSES_BETON_SUPPLEMENTAIRES = [
    "C20/25 TL250",
    "C25/30 TL 350",
    "C30/37 TL350 PM",
    "C30/37 TL400 PM",
    "C30/37 TL 375 PM",
    "C35/45 TL 350 PM",
    "C35/45 TL 400",
    "C40/50 TL 400",
    "C40/50 TL 400 PM",
    "C55/67 TL 450 FS",
]


def _cle_tri_classe(classe):
    """Tri par résistance (C20, C25, …), puis par dosage TL (250, 350, 400…), puis PM."""
    import re

    c = str(classe).strip().upper()
    nombre = int(c[1:3]) if c.startswith("C") and c[1:3].isdigit() else 999
    m = re.search(r"TL\s*(\d+)", c)
    dosage = int(m.group(1)) if m else 0
    return (nombre, dosage, " PM" in f" {c}", c)


def classes_beton_disponibles(base, courante=None):
    """Liste de base + C20/25 + classes avec dosage, sans doublon, triée par résistance.
    `courante` : classe déjà enregistrée sur une fiche (ajoutée si absente de la liste)."""
    toutes = []
    for c in list(base) + ["C20/25"] + CLASSES_BETON_SUPPLEMENTAIRES + ([courante] if courante else []):
        c = str(c).strip()
        if c and c not in toutes:
            toutes.append(c)
    return sorted(toutes, key=_cle_tri_classe)


# ==============================================================================
# TRAÇABILITÉ : qui a modifié quoi (lecture du journal d'audit)
# ==============================================================================
_TABLE_JOURNAL = "journal_modifications_iso17025"

_LIBELLES_CHAMPS = {
    "date_livraison": "Date de livraison", "bl_num": "N° BL", "ouvrage": "Ouvrage", "partie_ouvrage": "Partie d'ouvrage",
    "quantite_m3": "Quantité (m³)", "client": "Client", "classe_beton": "Classe de béton",
    "centrale_beton": "Centrale", "meteo": "Météo", "heure_fin_coulage": "Heure fin coulage",
    "heure_arrivee": "Heure d'arrivée", "temperature": "Température béton",
    "temperature_ambiante": "Température ambiante", "affaissement": "Affaissement",
    "prelevement": "Prélèvement", "nb_eprouvettes": "Nb d'éprouvettes",
    "observations": "Observations", "technicien": "Technicien",
    "num_reception": "N° de réception", "projet_id": "Chantier",
}


def _valeur_txt(v):
    return "-" if v is None or str(v).strip() == "" else str(v)


def _en_dict(brut):
    """Valeurs du journal (dict ou texte JSON) -> dict, sinon {}."""
    import json
    if isinstance(brut, dict):
        return brut
    if isinstance(brut, str) and brut.strip().startswith("{"):
        try:
            d = json.loads(brut)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}
    return {}


def _lignes_lisibles(ligne, bl_par_id):
    """Une ligne du journal -> une ou plusieurs lignes d'affichage
    (une par champ modifié)."""
    quand = str(ligne.get("horodatage") or ligne.get("date_modification") or "-")[:19].replace("T", " ")
    rec = str(ligne.get("enregistrement_id") or "")
    base = {
        "Date/Heure": quand,
        "Fiche (BL)": bl_par_id.get(rec, f"ID {rec}" if rec else "-"),
        "Modifié par": _valeur_txt(ligne.get("utilisateur")),
        "Action": _valeur_txt(ligne.get("action")),
    }
    champ = ligne.get("champ_modifie")
    if champ:  # journal « une ligne par champ »
        return [{**base,
                 "Champ": _LIBELLES_CHAMPS.get(champ, champ),
                 "Ancienne valeur": _valeur_txt(ligne.get("ancienne_valeur")),
                 "Nouvelle valeur": _valeur_txt(ligne.get("nouvelle_valeur"))}]
    anciennes = _en_dict(ligne.get("anciennes_valeurs"))
    nouvelles = _en_dict(ligne.get("nouvelles_valeurs"))
    lignes = []
    for k in nouvelles:
        if k in anciennes and str(anciennes.get(k)) == str(nouvelles.get(k)):
            continue  # champ inchangé
        lignes.append({**base,
                       "Champ": _LIBELLES_CHAMPS.get(k, k),
                       "Ancienne valeur": _valeur_txt(anciennes.get(k)) if anciennes else "-",
                       "Nouvelle valeur": _valeur_txt(nouvelles.get(k))})
    if not lignes:  # création / suppression / aucun détail exploitable
        lignes.append({**base, "Champ": "-", "Ancienne valeur": "-", "Nouvelle valeur": "-"})
    return lignes


def _lire_journal(supabase, ids, limite=500):
    """Entrées du journal pour les fiches `ids` (par paquets), plus récentes d'abord."""
    resultat = []
    ids = [str(i) for i in ids]
    for debut in range(0, len(ids), 100):
        res = (
            supabase.table(_TABLE_JOURNAL).select("*")
            .eq("table_concernee", "suivi_betonnage")
            .in_("enregistrement_id", ids[debut:debut + 100])
            .order("horodatage", desc=True)
            .limit(limite)
            .execute()
        )
        resultat.extend(res.data or [])
    resultat.sort(key=lambda l: str(l.get("horodatage") or ""), reverse=True)
    return resultat[:limite]


def afficher_tracabilite(supabase, enregistrements, rec_id=None):
    """Tableau « qui a modifié quoi ». `rec_id` : une seule fiche ; sinon tout le
    chantier (liste `enregistrements`)."""
    titre = ("🕓 Traçabilité de ce contrôle (qui a modifié quoi)" if rec_id is not None
             else "🕓 Traçabilité des modifications du chantier (qui a modifié quoi)")
    with st.expander(titre, expanded=False):
        try:
            bl_par_id = {str(r["id"]): str(r.get("bl_num") or "-") for r in enregistrements}
            ids = [rec_id] if rec_id is not None else list(bl_par_id.keys())
            lignes = _lire_journal(supabase, ids)
        except Exception as e:
            st.warning(f"Traçabilité indisponible : {e}")
            return
        affichage = [l for ligne in lignes for l in _lignes_lisibles(ligne, bl_par_id)]
        if not affichage:
            st.caption("Aucune modification enregistrée.")
            return
        st.dataframe(pd.DataFrame(affichage), use_container_width=True, hide_index=True)


def configurer_acces_terrain(supabase_client):
    """Ajoute le code attendu par la politique RLS de suivi_betonnage.

    Le client est créé dans app.py. Selon la version de supabase-py, les
    en-têtes HTTP sont exposés à des emplacements différents ; cette fonction
    les met donc à jour de façon compatible avant chaque utilisation du module.
    """
    if supabase_client is None:
        return False

    code_acces = st.secrets.get("CODE_ACCES_TERRAIN", "lpee2026")
    entete = {"x-code-acces-terrain": str(code_acces)}
    cibles = []

    postgrest = getattr(supabase_client, "postgrest", None)
    if postgrest is not None:
        cibles.extend([
            getattr(postgrest, "session", None),
            getattr(postgrest, "_client", None),
            postgrest,
        ])

    configure = False
    for cible in cibles:
        headers = getattr(cible, "headers", None)
        if headers is not None:
            try:
                headers.update(entete)
                configure = True
            except Exception:
                pass
    return configure


# ---------------------------------------------------------------------------
# Traçabilité : le nom d'utilisateur de la session est inscrit automatiquement
# dans la colonne `saisi_par` à chaque création / modification d'un bétonnage.
# Si la colonne n'existe pas encore en base (voir ajout_colonne_saisi_par.sql),
# la traçabilité est simplement désactivée, sans erreur.
# ---------------------------------------------------------------------------
TABLE_TRACEE = "suivi_betonnage"


def _colonne_trace_disponible(supabase):
    cache = st.session_state.get("_trace_col_betonnage")
    if cache is not None:
        return cache
    try:
        supabase.table(TABLE_TRACEE).select("saisi_par").limit(1).execute()
        dispo = True
    except Exception:
        dispo = False
    st.session_state["_trace_col_betonnage"] = dispo
    return dispo


class _TableTracee:
    def __init__(self, table, utilisateur):
        self._table, self._user = table, utilisateur

    def _marquer(self, payload):
        if isinstance(payload, list):
            return [self._marquer(p) for p in payload]
        if isinstance(payload, dict):
            return {**payload, "saisi_par": self._user}
        return payload

    def insert(self, payload, *a, **k):
        return self._table.insert(self._marquer(payload), *a, **k)

    def update(self, payload, *a, **k):
        return self._table.update(self._marquer(payload), *a, **k)

    def upsert(self, payload, *a, **k):
        return self._table.upsert(self._marquer(payload), *a, **k)

    def __getattr__(self, nom):
        return getattr(self._table, nom)


class _SupabaseTrace:
    def __init__(self, client, utilisateur):
        self._client, self._user = client, utilisateur

    def table(self, nom):
        t = self._client.table(nom)
        return _TableTracee(t, self._user) if nom == TABLE_TRACEE else t

    def __getattr__(self, nom):
        return getattr(self._client, nom)


def avec_tracabilite(supabase):
    """Renvoie un client Supabase qui marque automatiquement les écritures."""
    if isinstance(supabase, _SupabaseTrace):
        return supabase
    user = st.session_state.get("user") or {}
    utilisateur = str(user.get("username") or st.session_state.get("username") or "").strip()
    if not utilisateur or not _colonne_trace_disponible(supabase):
        return supabase
    return _SupabaseTrace(supabase, utilisateur)


def show(supabase):
    st.title("🏗️ Suivi et Contrôle Qualité Béton")

    # La table suivi_betonnage est protégée par une politique RLS Supabase.
    # La configuration est répétée ici pour couvrir les clients recréés après
    # une reconnexion Streamlit ou une synchronisation hors ligne.
    configurer_acces_terrain(supabase)
    supabase = avec_tracabilite(supabase)

    # Valeurs lues par le scan du BL : à appliquer AVANT la création des champs
    # du formulaire (Streamlit n'autorise la modification d'un champ qu'avant son affichage).
    scan_bl.appliquer_scan_en_attente()
    
    # Récupération des informations de session
    user_info = st.session_state.get("user", {})
    username = user_info.get("username", "")
    role = st.session_state.get("role", "")
    can_edit = st.session_state.get("can_edit", False) or (user_info.get("can_edit", False))
    is_admin = (role == "admin")
    is_baallal_admin = str(username).strip().upper() == "BAALLAL" and is_admin
    # Ces rôles peuvent supprimer les suivis de bétonnage de leur chantier actif
    # (la suppression est limitée à ce projet).
    ROLES_SUPPRESSION_BETONNAGE = (
        "responsable_chantier", "responsable_dossier", "coordinateur_essais",
        "ingenieur_dossier", "chef_laboratoire",
    )
    is_resp_chantier = (role in ROLES_SUPPRESSION_BETONNAGE)
    can_modifier = is_admin or can_edit
    can_supprimer = is_admin or is_resp_chantier

    # Projet actif : toutes les lectures/écritures de cette page sont
    # limitées à ce projet, pour garantir l'étanchéité entre chantiers.
    projet_id_actif = projets_config.projet_actif(user_info)
    if not projet_id_actif:
        st.error("⚠️ Aucun projet ne vous est autorisé. Contactez un administrateur.")
        return
    st.caption(f"📁 Projet actif : **{projets_config.nom_projet(projet_id_actif)}**")
    
    # ---------------------------------------------------------
    # 1. FORMULAIRE DE SAISIE
    # ---------------------------------------------------------
    st.subheader("Saisie d'un contrôle")

    # Scan du bon de livraison (photo ou import) : pré-remplit le formulaire ci-dessous
    scan_bl.afficher_scan_bl(
        supabase,
        projet_id_actif,
        projets_config.client_projet(projet_id_actif),
        projets_config.nom_projet(projet_id_actif),
    )
    
    date_livraison = st.date_input("Date de livraison", value=date.today(), key="saisie_date")
    
    col1, col2, col3 = st.columns(3)
    
    with col1:
        technicien = st.text_input("Nom du Technicien LPEE", value="Agent LPEE", key="saisie_tech")
        bl_num = st.text_input("N° BL", value="BL-2026-001", key="saisie_bl")
        ouvrage = st.text_input("Ouvrage", value="", placeholder="ex : Pont Oued Bouregreg", key="saisie_ouvrage")
        partie_ouvrage = st.text_input("Partie d'ouvrage", value="Voile / Semelle", key="saisie_partie_ouvrage")
        quantite_m3 = st.number_input("Quantité (m³)", min_value=0.0, value=8.0, step=0.5, key="saisie_qte")
        
    with col2:
        # Client = client du projet actif (clé liée au projet : sans ça, Streamlit
        # garde l'ancienne valeur affichée quand on change de chantier)
        client = st.text_input("Client", value=projets_config.client_projet(projet_id_actif), disabled=True, key=f"saisie_client_{projet_id_actif}")
        
        # Saisie des heures
        heure_fin = st.time_input("Heure de fin de production", value=datetime.strptime("08:00", "%H:%M").time(), key="saisie_h_fin")
        heure_arrivee = st.time_input("Heure d'arrivée au chantier", value=datetime.strptime("08:35", "%H:%M").time(), key="saisie_h_arr")
        
        # Calcul sécurisé de la durée en minutes
        dt_fin = datetime.combine(date.today(), heure_fin)
        dt_arr = datetime.combine(date.today(), heure_arrivee)
        duree_minutes = int((dt_arr - dt_fin).total_seconds() / 60)
        if duree_minutes < 0:
            duree_minutes += 1440  # Passage de minuit si besoin
        
        st.text_input("Durée de transport / attente (min)", value=f"{duree_minutes} min", disabled=True, key="saisie_duree")
        
        _betons_chantier = projets_config.libelles_betons(projet_id_actif)
        if _betons_chantier:
            _classes_saisie = _betons_chantier
            _index_classe = 0
            # Classe déjà en mémoire (scan du BL, autre chantier) : on la fait
            # correspondre à un béton de ce chantier.
            _val = st.session_state.get("saisie_classe")
            if _val is not None and _val not in _classes_saisie:
                _memes = [c for c in _classes_saisie if c.split()[0] == str(_val).split()[0]]
                if _memes:
                    st.session_state["saisie_classe"] = _memes[0]
                    if len(_memes) > 1:
                        st.warning(f"Plusieurs bétons {_val.split()[0]} sur ce chantier : vérifiez le dosage et le ciment.")
                else:
                    del st.session_state["saisie_classe"]
                    st.warning(f"La classe {_val} n'est pas prévue sur ce chantier : vérifiez la sélection.")
        else:
            # Aucun béton défini sur le chantier : liste générale, comme avant.
            _classes_base = list(scan_bl.CLASSES_BETON)
            _classes_saisie = classes_beton_disponibles(_classes_base)
            _index_classe = _classes_saisie.index(str(_classes_base[0])) if _classes_base and str(_classes_base[0]) in _classes_saisie else 0
        classe_beton = st.selectbox(
            "Classe / dosage / ciment" if _betons_chantier else "Classe",
            _classes_saisie,
            index=_index_classe,
            key="saisie_classe"
        )
        
    with col3:
        _centrales = projets_config.centrales_chantier(projet_id_actif)
        if _centrales:
            # Valeur déjà en mémoire (scan du BL, autre chantier) : on la fait
            # correspondre à une centrale de ce chantier.
            _val = st.session_state.get("saisie_centrale")
            if _val is not None and _val not in _centrales:
                def _cle(v):
                    return "".join(x for x in str(v).upper() if x.isalnum())
                _memes = [n for n in _centrales if _cle(_val) and (_cle(n) in _cle(_val) or _cle(_val) in _cle(n))]
                if len(_memes) == 1:
                    st.session_state["saisie_centrale"] = _memes[0]
                else:
                    del st.session_state["saisie_centrale"]
                    st.warning(f"Centrale « {_val} » non reconnue sur ce chantier : vérifiez la sélection.")
            centrale = st.selectbox("Centrale à Béton", _centrales, key="saisie_centrale")
        else:
            centrale = st.text_input("Centrale à Béton", value="TG PREFA", key="saisie_centrale")
        meteo = st.selectbox("Météo", ["Ensoleillé ☀️", "Nuageux ☁️", "Pluie 🌧️"], key="saisie_meteo")
        
        temp_beton = st.number_input("Température du Béton (°C)", value=20.0, step=0.1, format="%.1f", key="saisie_t_beton")
        temp_ambiante = st.number_input("Température Ambiante (°C)", value=25.0, step=0.1, format="%.1f", key="saisie_t_amb")
        affaissement = st.number_input("Affaissement (mm)", min_value=0, value=150, step=10, key="saisie_aff")
        
        prelevement = st.selectbox(
            "Prélèvement", 
            ["OUI", "NON"],
            key="saisie_prel"
        )
        
        is_non_prelevement = (prelevement == "NON")
        
        nb_eprouvettes = st.number_input(
            "Nb d'éprouvettes", 
            min_value=0, 
            value=0 if is_non_prelevement else 6,
            disabled=is_non_prelevement,
            key="saisie_eprov"
        )

    observations = st.text_area("Observations", value="Béton conforme", key="saisie_obs")

    # Bouton Enregistrer
    if st.button("💾 Enregistrer", key="btn_enregistrer"):
        bl_clean = bl_num.strip()
        
        if not bl_clean:
            st.error("⚠️ Le numéro BL ne peut pas être vide.")
        else:
            # Vérification si le N° BL existe déjà en base (au sein de ce projet)
            check_bl = supabase.table("suivi_betonnage").select("id").eq("bl_num", bl_clean).eq("projet_id", projet_id_actif).execute()
            
            if check_bl.data:
                st.error(f"❌ Le N° BL **{bl_clean}** existe déjà. Impossible d'ajouter un doublon !")
            else:
                data = {
                    "date_livraison": str(date_livraison),
                    "bl_num": bl_clean,
                    "ouvrage": ouvrage,
                    "partie_ouvrage": partie_ouvrage,
                    "quantite_m3": float(quantite_m3),
                    "client": client,
                    "classe_beton": classe_beton,
                    "centrale_beton": centrale,
                    "meteo": meteo,
                    "heure_fin_coulage": heure_fin.strftime("%H:%M"),
                    "heure_arrivee": heure_arrivee.strftime("%H:%M"),
                    "temperature": float(temp_beton),
                    "temperature_ambiante": float(temp_ambiante),
                    "affaissement": int(affaissement),
                    "prelevement": prelevement,
                    "nb_eprouvettes": 0 if prelevement == "NON" else int(nb_eprouvettes),
                    "observations": observations,
                    "technicien": technicien,
                    "projet_id": projet_id_actif,
                }

                # Prélèvement OUI : le N° de réception est attribué automatiquement
                # (suite numérique du chantier, à partir de son N° de démarrage).
                num_auto = None
                if prelevement == "OUI":
                    num_auto = projets_config.prochain_num_reception(supabase, projet_id_actif)
                    if num_auto is not None:
                        data["num_reception"] = str(num_auto)
                
                try:
                    res_ins = supabase.table("suivi_betonnage").insert(data).execute()
                    if res_ins.data:
                        nouvel_id = res_ins.data[0].get("id")
                        enregistrer_modification(
                            supabase,
                            table_concernee="suivi_betonnage",
                            enregistrement_id=nouvel_id,
                            action="CREATION",
                            nouvelles_valeurs=data,
                        )
                    st.success(
                        "Enregistrement réussi !"
                        + (f" N° de réception attribué : **{num_auto}**" if num_auto is not None else "")
                    )
                    st.rerun()
                except Exception as e:
                    if "row-level security" in str(e).lower():
                        st.error(
                            "Enregistrement refusé par la sécurité Supabase. "
                            "Vérifiez que CODE_ACCES_TERRAIN est configuré dans "
                            "les secrets Streamlit avec la même valeur que la "
                            "politique RLS de suivi_betonnage."
                        )
                    elif "partie_ouvrage" in str(e):
                        st.error("Colonne manquante : exécutez ajout_partie_ouvrage.sql dans Supabase.")
                    else:
                        st.error(f"Erreur d'enregistrement : {e}")

    # ---------------------------------------------------------
    # 2. AFFICHAGE DE L'HISTORIQUE ET ESPACE DE MODIFICATION
    # ---------------------------------------------------------
    st.markdown("---")
    st.subheader("📊 Historique")
    
    try:
        data_hist = projets_config.fetch_all(
            supabase.table("suivi_betonnage").select("*").eq("projet_id", projet_id_actif).order("id", desc=True)
        )
        if data_hist:
            df = pd.DataFrame(data_hist)
            
            # Nettoyage d'affichage de la colonne "prelevement" et mise à zéro systématique si NON
            if "prelevement" in df.columns:
                df["prelevement"] = df["prelevement"].apply(lambda x: "OUI" if "OUI" in str(x).upper() else ("NON" if "NON" in str(x).upper() else str(x)))
                
                # RÈGLE : Si Prélèvement est NON, Nb Éprouvettes doit être systématiquement 0
                if "nb_eprouvettes" in df.columns:
                    df.loc[df["prelevement"] == "NON", "nb_eprouvettes"] = 0

            # 1. Calcul de la colonne "Durée de transport (min)"
            if "heure_fin_coulage" in df.columns and "heure_arrivee" in df.columns:
                def calculer_duree(row):
                    try:
                        str_fin = str(row["heure_fin_coulage"]).split(".")[0]
                        str_arr = str(row["heure_arrivee"]).split(".")[0]
                        
                        fmt = "%H:%M:%S" if len(str_fin.split(":")) == 3 else "%H:%M"
                        h_fin = datetime.strptime(str_fin, fmt)
                        
                        fmt_arr = "%H:%M:%S" if len(str_arr.split(":")) == 3 else "%H:%M"
                        h_arr = datetime.strptime(str_arr, fmt_arr)
                        
                        diff = int((h_arr - h_fin).total_seconds() / 60)
                        if diff < 0:
                            diff += 1440
                        return diff
                    except:
                        return None
                
                df["Durée de transport"] = df.apply(calculer_duree, axis=1)

            # 2. Masquer les colonnes secondaires
            cols_to_drop = [
                col for col in ["created_at", "created", "heure_fin_coulage", "heure_fin", "client", "centrale_beton"] 
                if col in df.columns
            ]
            if cols_to_drop:
                df = df.drop(columns=cols_to_drop)

            # 3. Renommage des colonnes
            df = df.rename(columns={
                "id": "ID",
                "date_livraison": "Date Livraison",
                "heure_arrivee": "Heure d'arrivée",
                "bl_num": "N° BL",
                "ouvrage": "Ouvrage",
                "partie_ouvrage": "Partie d'ouvrage",
                "quantite_m3": "Quantité (m³)",
                "classe_beton": "Classe",
                "temperature": "Temp. Béton",
                "temperature_ambiante": "Temp. Ambiante",
                "affaissement": "Affaissement",
                "prelevement": "Prélèvement",
                "nb_eprouvettes": "Nb Éprouvettes",
                "observations": "Observations",
                "technicien": "Technicien",
                "saisi_par": "👤 Saisi par",
                "meteo": "Météo"
            })

            # 4. Positionnement spécifique des colonnes
            desired_first_cols = ["ID", "Date Livraison", "N° BL", "Nb Éprouvettes"]
            remaining_cols = [c for c in df.columns if c not in desired_first_cols]
            
            if "👤 Saisi par" in remaining_cols and "Technicien" in remaining_cols:
                remaining_cols.remove("👤 Saisi par")
                remaining_cols.insert(remaining_cols.index("Technicien") + 1, "👤 Saisi par")
            if "Partie d'ouvrage" in remaining_cols and "Ouvrage" in remaining_cols:
                remaining_cols.remove("Partie d'ouvrage")
                remaining_cols.insert(remaining_cols.index("Ouvrage") + 1, "Partie d'ouvrage")
            final_cols = [c for c in desired_first_cols if c in df.columns] + remaining_cols
            df = df[final_cols]

            # 5. Style d'alerte rouge pour les durées > 120 min
            def style_duree_transport(val):
                if pd.notna(val) and isinstance(val, (int, float)) and val > 120:
                    return 'background-color: #ffcdd2; color: #b71c1c; font-weight: bold;'
                return ''

            # Dictionnaire de formatage des nombres
            format_dict = {
                "Durée de transport": lambda x: f"{int(x)} min" if pd.notna(x) else "-",
                "Quantité (m³)": "{:.0f}",
                "Temp. Béton": "{:.1f}",
                "Temp. Ambiante": "{:.1f}",
                "Nb Éprouvettes": "{:.0f}"
            }

            styled_df = df.style.map(style_duree_transport, subset=["Durée de transport"]).format(format_dict)

            # 6. Affichage du tableau stylisé
            st.dataframe(styled_df, use_container_width=True, hide_index=True)

            # --- BLOC MODIFICATION ---
            if can_modifier or can_supprimer:
                st.markdown("---")
                st.subheader("🛠️ Espace Administration - Suivi Béton")
                
                record_options = {f"ID {r['id']} - BL: {r.get('bl_num', 'N/A')} - Ouvrage: {r.get('ouvrage', '')}{(' — ' + r['partie_ouvrage']) if r.get('partie_ouvrage') else ''}": r for r in data_hist}
                selected_key = st.selectbox("Sélectionner l'enregistrement à gérer", list(record_options.keys()), key="admin_select_record")
                selected_item = record_options[selected_key]
                rec_id = selected_item["id"]
                
                if can_modifier and can_supprimer:
                    col_ed, col_del = st.columns([2, 1])
                elif can_modifier:
                    col_ed = st.container()
                    col_del = None
                else:
                    col_ed = None
                    col_del = st.container()

                # --- BLOC DE MODIFICATION ---
                if can_modifier:
                    with col_ed:
                        with st.expander("📝 Modifier ce contrôle (Tous les champs)", expanded=True):
                            with st.form(f"edit_form_beton_{rec_id}"):
                                try:
                                    def_date = datetime.strptime(str(selected_item.get("date_livraison", date.today())), "%Y-%m-%d").date()
                                except:
                                    def_date = date.today()

                                def parse_heure_safe(val_str, default_str):
                                    try:
                                        clean_str = str(val_str).split(".")[0]
                                        fmt = "%H:%M:%S" if len(clean_str.split(":")) == 3 else "%H:%M"
                                        return datetime.strptime(clean_str, fmt).time()
                                    except:
                                        return datetime.strptime(default_str, "%H:%M").time()

                                def_h_fin = parse_heure_safe(selected_item.get("heure_fin_coulage"), "08:00")
                                def_h_arr = parse_heure_safe(selected_item.get("heure_arrivee"), "08:35")

                                new_date_livraison = st.date_input("Date de livraison", value=def_date, key=f"edit_date_{rec_id}")
                                new_technicien = st.text_input("Nom du Technicien LPEE", value=selected_item.get("technicien", "Agent LPEE"), key=f"edit_tech_{rec_id}")
                                new_bl = st.text_input("N° BL", value=selected_item.get("bl_num", ""), key=f"edit_bl_{rec_id}")
                                new_ouvrage = st.text_input("Ouvrage", value=selected_item.get("ouvrage", ""), key=f"edit_ouvrage_{rec_id}")
                                new_partie_ouvrage = st.text_input("Partie d'ouvrage", value=selected_item.get("partie_ouvrage") or "", key=f"edit_partie_ouvrage_{rec_id}")
                                new_quantite = st.number_input("Quantité (m³)", value=float(selected_item.get("quantite_m3", 0.0)), key=f"edit_qte_{rec_id}")
                            
                                new_heure_fin = st.time_input("Heure de fin de production", value=def_h_fin, key=f"edit_h_fin_{rec_id}")
                                new_heure_arrivee = st.time_input("Heure d'arrivée au chantier", value=def_h_arr, key=f"edit_h_arr_{rec_id}")
                            
                                current_classe = selected_item.get("classe_beton") or "C25/30"
                                # la classe déjà enregistrée est toujours proposée (elle ne change pas par erreur)
                                classes_list = list(projets_config.libelles_betons(projet_id_actif))
                                if not classes_list:
                                    classes_list = classes_beton_disponibles(
                                        ["C25/30", "C30/37", "C35/45", "C40/50", "C45/55", "C50/60", "C55/67"]
                                    )
                                if str(current_classe).strip() not in classes_list:
                                    classes_list.append(str(current_classe).strip())
                                idx_classe = classes_list.index(str(current_classe).strip())
                                new_classe = st.selectbox("Classe", classes_list, index=idx_classe, key=f"edit_classe_{rec_id}")
                            
                                _cur_centrale = str(selected_item.get("centrale_beton") or "").strip()
                                _centr_edit = projets_config.centrales_chantier(projet_id_actif)
                                if _centr_edit:
                                    if _cur_centrale not in _centr_edit:
                                        _centr_edit.append(_cur_centrale)  # valeur déjà enregistrée
                                    new_centrale = st.selectbox("Centrale à Béton", _centr_edit, index=_centr_edit.index(_cur_centrale), key=f"edit_centrale_{rec_id}")
                                else:
                                    new_centrale = st.text_input("Centrale à Béton", value=_cur_centrale, key=f"edit_centrale_{rec_id}")
                            
                                meteo_list = ["Ensoleillé ☀️", "Nuageux ☁️", "Pluie 🌧️"]
                                current_meteo = selected_item.get("meteo", "Ensoleillé ☀️")
                                idx_meteo = meteo_list.index(current_meteo) if current_meteo in meteo_list else 0
                                new_meteo = st.selectbox("Météo", meteo_list, index=idx_meteo, key=f"edit_meteo_{rec_id}")
                            
                                new_temp_beton = st.number_input("Température du Béton (°C)", value=float(selected_item.get("temperature", 20.0)), step=0.1, format="%.1f", key=f"edit_t_beton_{rec_id}")
                                new_temp_amb = st.number_input("Température Ambiante (°C)", value=float(selected_item.get("temperature_ambiante", 25.0)), step=0.1, format="%.1f", key=f"edit_t_amb_{rec_id}")
                                new_affaissement = st.number_input("Affaissement (mm)", value=int(selected_item.get("affaissement", 150)), step=10, key=f"edit_aff_{rec_id}")
                            
                                prelevement_list = ["OUI", "NON"]
                                raw_prel = str(selected_item.get("prelevement", "NON")).upper()
                                current_prel = "OUI" if "OUI" in raw_prel else "NON"
                                idx_prel = prelevement_list.index(current_prel)
                                new_prelevement = st.selectbox("Prélèvement", prelevement_list, index=idx_prel, key=f"edit_prel_{rec_id}")
                            
                                def_eprov = 0 if new_prelevement == "NON" else int(selected_item.get("nb_eprouvettes", 0))
                                new_nb_eprouvettes = st.number_input("Nb d'éprouvettes", value=def_eprov, min_value=0, key=f"edit_eprov_{rec_id}")
                                new_observations = st.text_area("Observations", value=selected_item.get("observations", ""), key=f"edit_obs_{rec_id}")
                            
                                if st.form_submit_button("💾 Enregistrer toutes les modifications"):
                                    new_bl_clean = new_bl.strip()
                                
                                    check_bl_edit = supabase.table("suivi_betonnage").select("id").eq("bl_num", new_bl_clean).eq("projet_id", projet_id_actif).neq("id", rec_id).execute()
                                
                                    if check_bl_edit.data:
                                        st.error(f"❌ Le N° BL **{new_bl_clean}** est déjà utilisé par un autre enregistrement.")
                                    else:
                                        try:
                                            nouvelles_valeurs_beton = {
                                                "date_livraison": str(new_date_livraison),
                                                "technicien": new_technicien,
                                                "bl_num": new_bl_clean,
                                                "ouvrage": new_ouvrage,
                                                "partie_ouvrage": new_partie_ouvrage,
                                                "quantite_m3": float(new_quantite),
                                                "heure_fin_coulage": new_heure_fin.strftime("%H:%M"),
                                                "heure_arrivee": new_heure_arrivee.strftime("%H:%M"),
                                                "classe_beton": new_classe,
                                                "centrale_beton": new_centrale,
                                                "meteo": new_meteo,
                                                "temperature": float(new_temp_beton),
                                                "temperature_ambiante": float(new_temp_amb),
                                                "affaissement": int(new_affaissement),
                                                "prelevement": new_prelevement,
                                                "nb_eprouvettes": 0 if new_prelevement == "NON" else int(new_nb_eprouvettes),
                                                "observations": new_observations
                                            }
                                            # Passage à OUI sans N° de réception : on l'attribue.
                                            _num_actuel = str(
                                                selected_item.get("num_reception")
                                                or selected_item.get("n_reception") or ""
                                            ).strip()
                                            if new_prelevement == "OUI" and _num_actuel in ("", "-", "None"):
                                                _num_auto = projets_config.prochain_num_reception(supabase, projet_id_actif)
                                                if _num_auto is not None:
                                                    nouvelles_valeurs_beton["num_reception"] = str(_num_auto)
                                            anciennes_valeurs_beton = {
                                                k: selected_item.get(k) for k in nouvelles_valeurs_beton
                                            }
                                            supabase.table("suivi_betonnage").update(nouvelles_valeurs_beton).eq("id", rec_id).eq("projet_id", projet_id_actif).execute()
                                            enregistrer_modification(
                                                supabase,
                                                table_concernee="suivi_betonnage",
                                                enregistrement_id=rec_id,
                                                action="MODIFICATION",
                                                anciennes_valeurs=anciennes_valeurs_beton,
                                                nouvelles_valeurs=nouvelles_valeurs_beton,
                                            )

                                            st.success("Modifications enregistrées avec succès !")
                                            st.rerun()
                                        except Exception as e:
                                            st.error(f"Erreur de mise à jour : {e}")

                # --- BLOC DE SUPPRESSION ---
                if can_supprimer:
                    with col_del:
                        st.markdown("##### ⚠️ Suppression")
                        if st.button("🗑️ Supprimer définitivement ce contrôle", type="primary", key=f"btn_supprimer_admin_{rec_id}"):
                            try:
                                enregistrer_modification(
                                    supabase,
                                    table_concernee="suivi_betonnage",
                                    enregistrement_id=rec_id,
                                    action="SUPPRESSION",
                                    anciennes_valeurs={k: v for k, v in selected_item.items() if k != "id"},
                                    commentaire="Suppression définitive de l'enregistrement",
                                )
                                supabase.table("suivi_betonnage").delete().eq("id", rec_id).eq("projet_id", projet_id_actif).execute()
                                st.success("Enregistrement supprimé avec succès.")
                                st.rerun()
                            except Exception as e:
                                st.error(f"Erreur de suppression : {e}")

                if is_baallal_admin:
                    afficher_historique_modifications(supabase, "suivi_betonnage", rec_id)
                else:
                    afficher_tracabilite(supabase, data_hist, rec_id=rec_id)
                afficher_tracabilite(supabase, data_hist)

        else:
            st.info("Aucune donnée enregistrée pour le moment.")
            
    except Exception as e:
        st.error(f"Erreur lors de la récupération de l'historique : {e}")
