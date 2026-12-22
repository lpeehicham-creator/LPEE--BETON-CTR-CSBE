import datetime
import hmac
import json
import os
import time
from fpdf import FPDF
from PIL import Image
import streamlit as st
import streamlit.components.v1 as components
import extra_streamlit_components as stx
from supabase import Client, create_client
import projets_config
import effets_ia
import securite

# Importation sécurisée du gestionnaire Hors-Ligne SQLite
try:
  from offline_manager import (
      get_pending_count,
      init_offline_db,
      insert_safe,
      sync_data_to_supabase,
  )

  init_offline_db()
  OFFLINE_SUPPORT = True
except ImportError:
  OFFLINE_SUPPORT = False

# ==========================================
# 1. CONFIGURATION DE LA PAGE & INJECTION PWA
# ==========================================
def chemin_logo_lpee():
  """Chemin du logo LPEE (à côté de app.py), quelle que soit la casse ou
  l'écriture du nom : « logo lpee.jpg », « Logo_LPEE.JPG », etc. None si absent."""
  dossier = os.path.dirname(os.path.abspath(__file__))
  cible = {"logolpee.jpg", "logolpee.jpeg", "logolpee.png"}
  try:
    for nom in os.listdir(dossier):
      if nom.lower().replace(" ", "").replace("_", "").replace("-", "") in cible:
        return os.path.join(dossier, nom)
  except OSError:
    pass
  return None


def chemin_image_connexion():
  """Chemin de « image.page-d'accueil.jpg » (à côté de app.py), tolérant sur la
  casse, les espaces, les tirets, l'apostrophe et l'extension (.jpg/.jpeg/.png)."""
  dossier = os.path.dirname(os.path.abspath(__file__))
  cible = {
      "image.pagedaccueil.jpg", "image.pagedaccueil.jpeg", "image.pagedaccueil.png",
      "pagedaccueil.jpg", "pagedaccueil.jpeg", "pagedaccueil.png",
  }
  try:
    for nom in os.listdir(dossier):
      brut = nom.lower()
      for c in (" ", "_", "-", "'", "\u2019", "`"):
        brut = brut.replace(c, "")
      if brut in cible:
        return os.path.join(dossier, nom)
  except OSError:
    pass
  return None


def _charger_logo_lpee():
  chemin = chemin_logo_lpee()
  if not chemin:
    return None
  try:
    return Image.open(chemin).convert("RGB")
  except Exception:
    return None


_LOGO_LPEE = _charger_logo_lpee()

st.set_page_config(
    page_title="LPEE - CTR-CSB",
    page_icon=_LOGO_LPEE if _LOGO_LPEE is not None else "🏗️",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ==========================================
# 1bis. CAPTURE DES PARAMÈTRES QR CODE (ex: ?rec=...&beton_id=...)
# ==========================================
# C'est ICI qu'il faut lire l'URL, et pas dans views/suivi_controle_beton.py :
# ce module est importé (pas exécuté directement), donc son bloc
# "if __name__ == '__main__':" ne s'exécute jamais dans l'app déployée.
_query_params = st.query_params
_qr_rec = _query_params.get("rec") or _query_params.get("num_reception")
_qr_bid = _query_params.get("beton_id") or _query_params.get("id")
_qr_ep = _query_params.get("ep")

if _qr_rec or _qr_bid:
    if _qr_rec:
        st.session_state["pending_qr_rec"] = str(_qr_rec).strip()
    if _qr_bid:
        st.session_state["pending_qr_bid"] = str(_qr_bid).strip()
    if _qr_ep:
        st.session_state["pending_qr_ep"] = str(_qr_ep).strip()

    # (Ré)armer la redirection automatique vers la page "Suivi Contrôle Béton"
    st.session_state["qr_page_applied"] = False

    # Nettoyer l'URL : sans ça, ce bloc s'exécuterait à nouveau à CHAQUE clic
    # / rerun et forcerait la page à chaque interaction (ce qui empêcherait
    # toute navigation manuelle une fois arrivé sur la bonne page).
    st.query_params.clear()

# ==========================================
# 1ter. "SE SOUVENIR DE MOI" — COOKIE VIA COMPOSANT (rapide, sans rechargement)
# ==========================================
# Permet de rester connecté sur le même appareil/navigateur, y compris après
# un scan QR Code qui ouvre une nouvelle session Streamlit (donc un
# session_state vide) : sans cookie, il faudrait ressaisir le mot de passe
# à CHAQUE scan.
#
# NOTE : une version précédente lisait/écrivait le cookie via un
# rechargement complet de la page (fiable, mais lent : ~30-40s à chaque
# scan QR). On revient donc au composant (rapide, pas de rechargement),
# avec deux corrections de timing pour fiabiliser sur Safari/iOS :
#  1) un premier passage "à vide" forcé pour laisser le composant le temps
#     de récupérer les cookies déjà présents avant toute vérification,
#  2) une courte pause après l'écriture d'un nouveau cookie, avant de
#     recharger la vue, pour laisser le temps au navigateur de l'enregistrer.
# SÉCURITÉ : aucune clé par défaut dans le code (elle serait lisible par tous et
# permettrait de forger un cookie administrateur). Sans secret REMEMBER_SECRET_KEY
# d'au moins 32 caractères, la fonction « Remember me » est DÉSACTIVÉE (la
# connexion par mot de passe, elle, reste disponible).
try:
    _cle_secrete = os.environ.get("REMEMBER_SECRET_KEY") or st.secrets.get("REMEMBER_SECRET_KEY")
except Exception:
    _cle_secrete = os.environ.get("REMEMBER_SECRET_KEY")
REMEMBER_SECRET_KEY = str(_cle_secrete or "")
REMEMBER_ACTIF = len(REMEMBER_SECRET_KEY) >= 32
REMEMBER_KEY_PAR_DEFAUT = not REMEMBER_ACTIF  # nom conservé : « clé non configurée »
REMEMBER_SESSION_DUREE = datetime.timedelta(hours=4)
REMEMBER_COOKIE_NAME = "remember_data"


def _generer_jeton_souvenir(username, role, can_edit, projets_autorises, issued_at_iso):
    """Jeton signé auto-suffisant (indépendant de la base utilisateurs),
    pour fonctionner avec les 3 chemins de connexion possibles (compte
    nommé, mots de passe maîtres administrateur / générique).
    L'horodatage de connexion (issued_at_iso) est inclus dans la signature
    afin de pouvoir vérifier côté serveur que la session ne dépasse pas
    REMEMBER_SESSION_DUREE, indépendamment de l'expiration du cookie
    navigateur (qu'un changement d'horloge sur l'appareil pourrait fausser).
    Les projets autorisés sont inclus dans la signature : sans ça, on
    pourrait modifier le cookie côté navigateur pour s'octroyer l'accès à
    un autre projet sans que la signature ne s'invalide."""
    import hashlib
    import hmac as hmac_lib
    projets_str = ",".join(sorted(projets_autorises or []))
    payload = f"{username}:{role}:{bool(can_edit)}:{projets_str}:{issued_at_iso}"
    return hmac_lib.new(
        REMEMBER_SECRET_KEY.encode(), payload.encode(), hashlib.sha256
    ).hexdigest()


cookie_manager = stx.CookieManager(key="lpee_ctr_csb_cookie_manager")

try:
    INACTIVITE_MAX_SECONDES = int(float(st.secrets.get("SESSION_INACTIVITE_MIN", 60)) * 60)
except Exception:
    INACTIVITE_MAX_SECONDES = 3600


@st.cache_resource
def _registre_echecs():
    """Registre partagé par toutes les sessions du serveur : 5 échecs de
    connexion sur un même identifiant => blocage de 15 minutes."""
    return securite.RegistreEchecs(seuil=5, duree_blocage=900, fenetre=900)


def _deconnecter(message=None):
    """Déconnexion réelle : vide la session ET supprime le cookie « Remember
    me » (sinon la page se reconnecterait toute seule pendant 4 h, ce qui est
    dangereux sur un poste partagé et fausse la traçabilité « qui a fait quoi »)."""
    st.session_state["user"] = None
    st.session_state["role"] = None
    st.session_state["can_edit"] = False
    st.session_state["_deconnecte"] = True  # bloque la reconnexion auto pendant ce rechargement
    st.session_state.pop("_derniere_activite", None)
    if message:
        st.session_state["_msg_session"] = message
    try:
        cookie_manager.delete(REMEMBER_COOKIE_NAME, key="del_remember_data")
    except Exception:
        try:  # repli : écraser le cookie par une valeur vide déjà expirée
            cookie_manager.set(
                REMEMBER_COOKIE_NAME, "", key="clear_remember_data",
                expires_at=datetime.datetime.now() - datetime.timedelta(days=1),
            )
        except Exception:
            pass
    time.sleep(0.4)  # laisser le navigateur appliquer la suppression (Safari/iOS)

# Premier passage forcé : sur Safari/iOS notamment, le composant (chargé
# dans un iframe) a besoin d'un premier aller-retour avant de renvoyer les
# cookies réellement présents. Sans ce passage, la vérification "se
# souvenir de moi" plus bas risquerait de s'exécuter avec une valeur encore
# vide et donc d'afficher l'écran de connexion à tort.
if "_cookies_bootstrap_ok" not in st.session_state:
    st.session_state["_cookies_bootstrap_ok"] = True
    st.rerun()



# Injection PWA dans le HEAD du document principal
pwa_code = """
<script>
const parentDoc = window.parent.document;

if (!parentDoc.querySelector('link[rel="manifest"]')) {
    const manifestLink = parentDoc.createElement('link');
    manifestLink.rel = 'manifest';
    manifestLink.href = '/manifest.json';
    parentDoc.head.appendChild(manifestLink);
}

if (!parentDoc.querySelector('meta[name="theme-color"]')) {
    const metaTheme = parentDoc.createElement('meta');
    metaTheme.name = 'theme-color';
    metaTheme.content = '#0066cc';
    parentDoc.head.appendChild(metaTheme);
}

if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js')
        .then((reg) => console.log('Service Worker PWA enregistré !', reg))
        .catch((err) => console.error('Erreur Service Worker PWA :', err));
}
</script>
"""
components.html(pwa_code, height=0, width=0)


# ==========================================
# 2. MODULE DE GÉNÉRATION PDF (FPDF2)
# ==========================================
class LPEEPDFReport(FPDF):

  def header(self):
    self.set_font("Helvetica", "B", 14)
    self.cell(
        0,
        8,
        "LABORATOIRE PUBLIC D'ESSAIS ET D'ÉTUDES - LPEE",
        border=False,
        new_x="LMARGIN",
        new_y="NEXT",
        align="C",
    )
    self.set_font("Helvetica", "B", 11)
    self.cell(
        0,
        6,
        "CENTRE TECHNIQUE RÉGIONAL - LGV CASA SUD (CTR-CSB)",
        border=False,
        new_x="LMARGIN",
        new_y="NEXT",
        align="C",
    )
    self.set_font("Helvetica", "I", 9)
    self.cell(
        0,
        5,
        "Rapport Officiel de Contrôle Qualité",
        border=False,
        new_x="LMARGIN",
        new_y="NEXT",
        align="C",
    )
    self.ln(3)
    self.line(10, 28, 200, 28)
    self.ln(5)

  def footer(self):
    self.set_y(-15)
    self.set_font("Helvetica", "I", 8)
    self.cell(
        0, 10, f"Page {self.page_no()}/{{nb}}", border=False, align="C"
    )


def generate_pdf_report(
    title: str, data_rows: list, headers: list = None
) -> bytes:
  """Génère un document PDF binaire prêt pour st.download_button."""
  pdf = LPEEPDFReport()
  pdf.alias_nb_pages()
  pdf.add_page()

  pdf.set_font("Helvetica", "B", 12)
  pdf.cell(0, 8, title, new_x="LMARGIN", new_y="NEXT")
  pdf.set_font("Helvetica", "", 9)
  pdf.cell(
      0,
      6,
      f"Édité le : {datetime.date.today().strftime('%d/%m/%Y')}",
      new_x="LMARGIN",
      new_y="NEXT",
  )
  pdf.ln(4)

  if headers:
    pdf.set_fill_color(220, 230, 242)
    pdf.set_font("Helvetica", "B", 9)
    col_width = 190 / len(headers)
    for h in headers:
      pdf.cell(col_width, 7, str(h), 1, 0, "C", fill=True)
    pdf.ln()

  pdf.set_font("Helvetica", "", 9)
  for row in data_rows:
    col_width = 190 / (len(headers) if headers else len(row))
    for item in row:
      pdf.cell(col_width, 6, str(item), 1, 0, "C")
    pdf.ln()

  return bytes(pdf.output())


# ==========================================
# 3. CONNEXION SUPABASE & GESTION BDD USERS
# ==========================================
try:
  # Aucune valeur par défaut dans le code : URL et clé viennent uniquement des
  # secrets Streamlit (.streamlit/secrets.toml en local).
  SUPABASE_URL = st.secrets["SUPABASE_URL"]
  SUPABASE_KEY = st.secrets["SUPABASE_KEY"]
  # Code partagé exigé par la politique RLS sur suivi_betonnage (voir le SQL
  # fourni pour la page hors-ligne). L'app principale doit envoyer le même
  # en-tête que offline_betonnage.html, sinon ses propres insertions seraient
  # bloquées par cette même règle de sécurité.
  CODE_ACCES_TERRAIN = st.secrets.get("CODE_ACCES_TERRAIN", "CHANGEZ_MOI_2026")

  # Création du client SANS argument supplémentaire (comme avant) : c'est le
  # passage d'un ClientOptions à create_client() qui faisait planter la
  # connexion selon les versions de la librairie supabase-py.
  supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

  # Ajout de l'en-tête APRÈS coup, de façon tolérante : si la structure
  # interne de la librairie diffère selon la version installée, l'app
  # continue de fonctionner normalement (juste sans cet en-tête ajouté).
  try:
    supabase.postgrest.session.headers.update(
        {"x-code-acces-terrain": CODE_ACCES_TERRAIN}
    )
  except Exception:
    try:
      supabase.postgrest._client.headers.update(
          {"x-code-acces-terrain": CODE_ACCES_TERRAIN}
      )
    except Exception:
      pass
except Exception:
  supabase = None

# Comptes historiques intégrés au code. Les mots de passe sont HACHÉS (jamais en
# clair) : voir securite.py. Un mot de passe modifié par l'utilisateur est
# enregistré (haché) dans la table app_users et remplace celui-ci.
DEFAULT_USERS = {
    "BAALLAL": {"password": "pbkdf2_sha256$600000$p+avS8OAIKvQCNis48bmWA==$j2lmEmR/7BPGBm0JMuiqwoChAPFUVOBVsSncbh5N64Q=", "role": "admin", "can_edit": True, "projets_autorises": ["LGV_CASA_SUD"]},
    "AMINA": {"password": "pbkdf2_sha256$600000$QwgkP2+Eo/70OLhVS3XGRw==$BvSBnb6TwQB9dthhyyBYNrQfjpz7fxKhRUqsctf9Y1Y=", "role": "laboratoire", "can_edit": True, "projets_autorises": ["LGV_CASA_SUD"]},
    "HANINE": {
        "password": "pbkdf2_sha256$600000$FfK0pOEOJB9Io8EYHpnYmA==$I8R18FvX7BWebamADySkaWBIve9uDmFUv0pNxrl9G6s=",
        "role": "laboratoire",
        "can_edit": False,
        "projets_autorises": ["LGV_CASA_SUD"],
    },
    "IKKEN": {"password": "pbkdf2_sha256$600000$8vJAe50FkWTH8nObrTIjgQ==$WIqqDlfL785O2AoR6/CR0nbzWFYkIXwQCMVjAovMtx0=", "role": "laboratoire", "can_edit": False, "projets_autorises": ["LGV_CASA_SUD"]},
    "HAMDANI": {
        "password": "pbkdf2_sha256$600000$yDntBDJ8JK3N/VR9vk2KGA==$UynJgmU/5ZDBoi5XCBY/021bo7rYoM3r+GwVJ38CNmI=",
        "role": "laboratoire",
        "can_edit": False,
        "projets_autorises": ["LGV_CASA_SUD"],
    },
    "ADAM": {
        "password": "pbkdf2_sha256$600000$qOanNWOd9NLmfIiY1ZoKFA==$E5zKAht4X5nLm10CCWzcx2n6aaImuICEji9p/VDLKiM=",
        "role": "restricted_betonnage",
        "can_edit": False,
        "projets_autorises": ["LGV_CASA_SUD"],
    },
    "LAHCEN": {
        "password": "pbkdf2_sha256$600000$7dMUX9agA/lDFQMRS7NVtw==$7w6/C/+OWQum8By3dNCECK5GIeiFmxyTvkhvCNmv9dI=",
        "role": "restricted_betonnage",
        "can_edit": False,
        "projets_autorises": ["LGV_CASA_SUD"],
    },
    "ELIDRISSI": {
        "password": "pbkdf2_sha256$600000$pLSOM2AB8ftcZ2Io1YrTvA==$NycBq9mL2yJFzrt+rqjzLH/bj974FRtnnCJkD/TCGd0=",
        "role": "restricted_betonnage",
        "can_edit": False,
        "projets_autorises": ["LGV_CASA_SUD"],
    },
}


# Mots de passe « maîtres » historiques, conservés HACHÉS (plus en clair dans le
# code). DÉSACTIVÉS par défaut : ils ne s'activent que si le secret
# MOTS_DE_PASSE_MAITRES vaut explicitement "oui" (déconseillé : ils permettent
# de se connecter sous n'importe quel nom, ce qui fausse la traçabilité).
MAITRE_ADMIN_HASH = "pbkdf2_sha256$600000$DYyayfl0+9MjoelPjW5z3Q==$mSNNZycey70SCnNbABMfRs/D7CdXgOc0nRylpOgrnmw="
MAITRE_GENERIQUE_HASH = "pbkdf2_sha256$600000$OvT+wtQTSUl1z7jC4vn59w==$B8mPKwLEnrBjINdlqXL/jfe+tjmjskHO2C/chr4zBHk="
try:
    MOTS_DE_PASSE_MAITRES_ACTIFS = str(st.secrets.get("MOTS_DE_PASSE_MAITRES", "non")).strip().lower() == "oui"
except Exception:
    MOTS_DE_PASSE_MAITRES_ACTIFS = False


# Marqueur posé en base pour « supprimer » un compte historique (DEFAULT_USERS) :
# ces comptes sont écrits dans le code, donc un simple DELETE en base ne suffit pas.
ROLE_SUPPRIME = "__supprime__"


def load_users():
  """Charge en temps réel les utilisateurs depuis Supabase."""
  users = DEFAULT_USERS.copy()
  if supabase:
    try:
      res = supabase.table("app_users").select("*").execute()
      if res.data:
        for row in res.data:
          if row.get("role") == ROLE_SUPPRIME:   # compte supprimé : masqué même s'il est dans le code
            users.pop(row["username"], None)
            continue
          projets_bruts = row.get("projets_autorises") or ""
          users[row["username"]] = {
              "password": row["password"],
              "role": row["role"],
              "can_edit": row.get("can_edit", False),
              "projets_autorises": [
                  p.strip() for p in projets_bruts.split(",") if p.strip()
              ],
          }
    except Exception:
      pass
  return users


def save_user_db(username, password, role, can_edit, projets_autorises=None):
  """Enregistre ou met à jour un utilisateur dans Supabase."""
  if not supabase:
    return False, "Client Supabase non configuré."
  try:
    # Jamais de mot de passe en clair en base. Une valeur déjà hachée (cas d'une
    # modification sans changement de mot de passe) est conservée telle quelle.
    mot_de_passe = password if securite.est_hache(password) else securite.hasher_mot_de_passe(password)
    supabase.table("app_users").upsert({
        "username": username,
        "password": mot_de_passe,
        "role": role,
        "can_edit": can_edit,
        "projets_autorises": ",".join(projets_autorises or []),
    }).execute()
    return True, None
  except Exception as e:
    return False, str(e)


def hacher_tous_les_mots_de_passe():
  """Convertit en haché tous les mots de passe encore en clair dans la table
  app_users. Retourne (nombre converti, erreur éventuelle)."""
  if not supabase:
    return 0, "Client Supabase non configuré."
  convertis = 0
  try:
    res = supabase.table("app_users").select("username, password").execute()
    for row in res.data or []:
      valeur = row.get("password")
      if valeur and not securite.est_hache(valeur):
        supabase.table("app_users").update(
            {"password": securite.hasher_mot_de_passe(valeur)}
        ).eq("username", row["username"]).execute()
        convertis += 1
    return convertis, None
  except Exception as e:
    return convertis, str(e)


def _mettre_a_jour_hash_en_base(username, mot_de_passe_saisi):
  """Après une connexion réussie avec un ancien mot de passe en clair :
  remplace-le en base par son haché (mise à jour ciblée du seul mot de passe)."""
  if not supabase:
    return
  try:
    supabase.table("app_users").update(
        {"password": securite.hasher_mot_de_passe(mot_de_passe_saisi)}
    ).eq("username", username).execute()
  except Exception:
    pass


def delete_user_db(username):
  """Supprime un utilisateur de Supabase."""
  if not supabase:
    return False, "Client Supabase non configuré."
  try:
    res = supabase.table("app_users").delete().eq("username", username).execute()
    if username in DEFAULT_USERS:
      # Compte historique du code : on pose un marqueur « supprimé » en base.
      supabase.table("app_users").upsert({
          "username": username,
          "password": securite.hasher_mot_de_passe(os.urandom(16).hex()),
          "role": ROLE_SUPPRIME,
          "can_edit": False,
          "projets_autorises": "",
      }).execute()
    elif not getattr(res, "data", None):
      return False, (
          "Aucune ligne supprimée : l'utilisateur est introuvable dans app_users ou la "
          "suppression est bloquée par les règles de sécurité (RLS) de Supabase."
      )
    # Vérification : le compte ne doit plus apparaître.
    if username in load_users():
      return False, "Le compte est toujours présent après la suppression."
    return True, None
  except Exception as e:
    return False, str(e)


# Chargement paresseux : on ne fait l'appel réseau Supabase que lorsque
# c'est réellement nécessaire (connexion manuelle ou auto-connexion réussie
# via cookie, plus bas). Le faire ici de façon systématique coûtait un
# aller-retour réseau inutile sur CHAQUE nouveau scan QR, y compris sur le
# passage "jetable" qui précède la vérification du cookie.
st.session_state.setdefault("users_db", {})

if "user" not in st.session_state:
  st.session_state["user"] = None
if "role" not in st.session_state:
  st.session_state["role"] = None
if "can_edit" not in st.session_state:
  st.session_state["can_edit"] = False

# ==========================================
# 3bis. AUTO-CONNEXION VIA COOKIE "SE SOUVENIR DE MOI"
# ==========================================
if (
    st.session_state["user"] is None
    and REMEMBER_ACTIF
    and not st.session_state.get("_deconnecte")
):
  _cookie_brut = cookie_manager.get(REMEMBER_COOKIE_NAME)
  if _cookie_brut:
    try:
      payload = json.loads(_cookie_brut)
      remembered_user = payload.get("u")
      remembered_role = payload.get("r")
      remembered_can_edit = bool(payload.get("e"))
      remembered_projets = payload.get("p") or []
      remembered_issued_at = payload.get("t")
      remembered_token = payload.get("k")

      jeton_valide = bool(remembered_token) and hmac.compare_digest(
          _generer_jeton_souvenir(
              remembered_user, remembered_role, remembered_can_edit,
              remembered_projets, remembered_issued_at
          ),
          str(remembered_token),
      )
      session_expiree = True
      if jeton_valide:
        issued_at_dt = datetime.datetime.fromisoformat(remembered_issued_at)
        session_expiree = (datetime.datetime.utcnow() - issued_at_dt) > REMEMBER_SESSION_DUREE

      if jeton_valide and not session_expiree:
        _users_cookie = load_users()
        _rec = _users_cookie.get(remembered_user)
        # Compte supprimé ou désactivé depuis la création du cookie : refus.
        # (Seule exception : session issue d'un mot de passe maître, si activé.)
        if _rec is not None or MOTS_DE_PASSE_MAITRES_ACTIFS:
          st.session_state["user"] = {
              "username": remembered_user,
              "role": remembered_role,
              "can_edit": remembered_can_edit,
              "projets_autorises": remembered_projets,
          }
          st.session_state["role"] = remembered_role
          st.session_state["can_edit"] = remembered_can_edit
          st.session_state["users_db"] = _users_cookie
          # Le cookie peut dater de plusieurs heures : on reprend rôle et
          # projets autorisés depuis la base (nouveau chantier créé, accès
          # retiré...) pour qu'ils soient toujours à jour.
          if _rec:
            st.session_state["user"]["role"] = _rec["role"]
            st.session_state["user"]["projets_autorises"] = _rec.get("projets_autorises", [])
            st.session_state["role"] = _rec["role"]
    except (ValueError, TypeError, AttributeError, KeyError):
      pass

# ==========================================
# 4. ÉCRAN DE CONNEXION
# ==========================================
if st.session_state["user"] is None:
  effets_ia.appliquer("connexion")
  col1, col2, col3 = st.columns([1, 2, 1])
  with col2:
    st.markdown("<br><br>", unsafe_allow_html=True)
    image_login_path = chemin_image_connexion()
    if image_login_path:
      try:
        st.image(Image.open(image_login_path).convert("RGB"), use_container_width=True)
      except Exception as e:
        st.error(f"Erreur lors de la lecture de l'image : {e}")
    _msg_session = st.session_state.pop("_msg_session", None)
    if _msg_session:
      st.warning(_msg_session)
    st.title("🔐 Accès Restreint - LPEE")
    effets_ia.pastille_statut("Connexion sécurisée")
    st.caption("Veuillez saisir vos identifiants pour accéder à la plateforme.")

    if st.session_state.get("pending_qr_rec") or st.session_state.get("pending_qr_bid"):
      st.info(
          "🎯 **Scan QR Code détecté !** Connectez-vous pour accéder"
          " directement à la fiche de contrôle scannée (Phase 2)."
      )

    with st.form("login_form", clear_on_submit=False):
      username_input = st.text_input("Nom d'utilisateur").strip().upper()
      password_input = st.text_input("Mot de passe", type="password")
      se_souvenir = st.checkbox(
          "🔒 Remember me (4h)",
          value=REMEMBER_ACTIF,
          disabled=not REMEMBER_ACTIF,
          help=None if REMEMBER_ACTIF else "Désactivé : secret REMEMBER_SECRET_KEY non configuré.",
      )
      submit_btn = st.form_submit_button(
          "Se connecter", use_container_width=True, type="primary"
      )

      def _connecter_et_memoriser(username, role, can_edit, projets_autorises):
        st.session_state["user"] = {
            "username": username, "role": role, "can_edit": can_edit,
            "projets_autorises": projets_autorises,
        }
        st.session_state["role"] = role
        st.session_state["can_edit"] = can_edit
        st.session_state.pop("_deconnecte", None)
        st.session_state["_derniere_activite"] = time.time()
        if se_souvenir and REMEMBER_ACTIF:
          issued_at_iso = datetime.datetime.utcnow().isoformat()
          token = _generer_jeton_souvenir(
              username, role, can_edit, projets_autorises, issued_at_iso
          )
          payload_json = json.dumps({
              "u": username, "r": role, "e": bool(can_edit),
              "p": projets_autorises, "t": issued_at_iso, "k": token,
          })
          expiration = datetime.datetime.now() + REMEMBER_SESSION_DUREE
          cookie_manager.set(
              REMEMBER_COOKIE_NAME, payload_json,
              key="set_remember_data", expires_at=expiration,
          )
          # Laisser le temps au navigateur (Safari/iOS en particulier) de
          # réellement écrire le cookie avant que le rerun ci-dessous ne
          # démonte le composant qui le gère.
          time.sleep(0.4)
        st.rerun()


      _blocage_restant = _registre_echecs().secondes_restantes(username_input) if submit_btn else 0
      if submit_btn and _blocage_restant > 0:
        st.error(
            "🔒 Trop de tentatives échouées pour ce compte. Réessayez dans"
            f" {(_blocage_restant + 59) // 60} minute(s)."
        )
      elif submit_btn:
        fresh_users = load_users()
        st.session_state["users_db"] = fresh_users

        if (
            username_input in fresh_users
            and securite.verifier_mot_de_passe(password_input, fresh_users[username_input]["password"])
        ):
          # Ancien mot de passe en clair en base : converti en haché au passage
          if securite.doit_etre_rehache(fresh_users[username_input]["password"]):
            _mettre_a_jour_hash_en_base(username_input, password_input)
          user_role = fresh_users[username_input]["role"]
          can_edit = fresh_users[username_input]["can_edit"]
          user_projets = fresh_users[username_input].get("projets_autorises", [])
          _registre_echecs().reinitialiser(username_input)
          _connecter_et_memoriser(username_input, user_role, can_edit, user_projets)
        elif MOTS_DE_PASSE_MAITRES_ACTIFS and securite.verifier_mot_de_passe(password_input, MAITRE_ADMIN_HASH):
          username = username_input if username_input else "ADMIN"
          # L'admin voit tous les projets (cf. projets_config.liste_projets_utilisateur) :
          # la liste explicite n'est donc pas nécessaire ici, mais on la
          # renseigne quand même pour la cohérence du jeton signé.
          _registre_echecs().reinitialiser(username_input)
          _connecter_et_memoriser(username, "admin", True, list(projets_config.charger_projets(supabase).keys()))
        elif MOTS_DE_PASSE_MAITRES_ACTIFS and securite.verifier_mot_de_passe(password_input, MAITRE_GENERIQUE_HASH):
          username = username_input if username_input else "USER"
          # Mot de passe "maître" générique historique : par prudence, il ne
          # donne accès qu'au projet d'origine, jamais automatiquement aux
          # nouveaux projets (qui nécessitent un compte nommé explicitement
          # autorisé, via Gestion Utilisateurs).
          _registre_echecs().reinitialiser(username_input)
          _connecter_et_memoriser(username, "user", False, [projets_config.PROJET_PAR_DEFAUT])
        else:
          _bloque_maintenant = _registre_echecs().enregistrer_echec(username_input)
          if _bloque_maintenant:
            st.error(
                "🔒 Trop de tentatives échouées : ce compte est bloqué"
                f" {_bloque_maintenant // 60} minutes."
            )
          else:
            st.error("❌ Nom d'utilisateur ou mot de passe incorrect.")
  st.stop()

# Registre des chantiers (table Supabase `projets`), chargé une fois par session
projets_config.charger_projets(supabase)

# Expiration de session par inactivité (postes de laboratoire partagés).
# Une session ouverte puis abandonnée ne reste pas utilisable indéfiniment.
_maintenant_ts = time.time()
_derniere_ts = st.session_state.get("_derniere_activite")
if _derniere_ts is not None and (_maintenant_ts - _derniere_ts) > INACTIVITE_MAX_SECONDES:
  _deconnecter(
      f"⏱️ Session expirée après {INACTIVITE_MAX_SECONDES // 60} minutes d'inactivité."
      " Veuillez vous reconnecter."
  )
  st.rerun()
st.session_state["_derniere_activite"] = _maintenant_ts

# Synchronisation du statut d'édition
current_username = st.session_state["user"]["username"]
if current_username in st.session_state["users_db"]:
  st.session_state["can_edit"] = st.session_state["users_db"][
      current_username
  ]["can_edit"]
  st.session_state["user"]["can_edit"] = st.session_state["can_edit"]

# ==========================================
# 5. CODE PRINCIPAL (Utilisateur connecté)
# ==========================================
if (
    st.session_state.get("role") == "user"
    or current_username in ["IKKEN", "HAMDANI"]
):
  st.markdown(
      """
        <style>
        .stDownloadButton { display: none !important; }
        </style>
        """,
      unsafe_allow_html=True,
  )

try:
  from views import (
      historique_pvs,
      suivi_Betonnage,
      suivi_controle_beton,
      synthese_Beton,
  )
except ImportError as e:
  st.error(f"❌ Erreur lors de l'importation des vues : {e}")
  st.stop()

# Menu latéral (Sidebar)
with st.sidebar:
  if _LOGO_LPEE is not None:
    st.image(_LOGO_LPEE, use_container_width=True)
  st.title("LPEE - CTR-CSB")
  current_role = st.session_state["role"]

  st.markdown(f"👤 **{current_username}**")

  projets_config.afficher_selecteur_projet(st.session_state["user"])

  if current_role == "responsable_chantier":
    st.info("Rôle : **RESPONSABLE DE CHANTIER**")
    st.markdown("---")
    available_pages = [
        "Accueil",
        "Chantiers",
        "Mon équipe",
        "Suivi Contrôle Béton",
        "Historique Complet & PVs",
        "Suivi de Bétonnage",
        "Synthèse Béton",
    ]
  elif current_role in ["laboratoire", "technicien", "coordinateur_essais", "responsable_dossier", "ingenieur_dossier", "chef_laboratoire"]:
    if current_role == "coordinateur_essais":
      st.info("Rôle : **COORDINATEUR(TRICE) DES ESSAIS**")
    elif current_role == "responsable_dossier":
      st.info("Rôle : **RESPONSABLE DE DOSSIER**")
    elif current_role == "ingenieur_dossier":
      st.info("Rôle : **L'INGÉNIEUR(E) CHARGÉ(E) DE DOSSIER**")
    elif current_role == "chef_laboratoire":
      st.info("Rôle : **CHEF(FE) DU LABORATOIRE**")
    elif current_username == "HANINE":
      st.info("Rôle : **RESPONSABLE DE DOSSIER**")
    elif current_username == "AMINA":
      st.info("Rôle : **TECHNICIENNE LABORATOIRE (Saisie/Modification)**")
    else:
      st.info("Rôle : **TECHNICIEN(NE) LABORATOIRE**")
    st.markdown("---")
    available_pages = [
        "Accueil",
        "Suivi Contrôle Béton",
        "Historique Complet & PVs",
        "Suivi de Bétonnage",
        "Synthèse Béton",
    ]
  elif current_role == "restricted_betonnage":
    st.info("Rôle : **OPÉRATEUR BÉTONNAGE**")
    st.markdown("---")
    available_pages = ["Suivi de Bétonnage"]
  elif current_role == "admin":
    st.info("Rôle : **ADMINISTRATEUR**")
    st.markdown("---")
    available_pages = [
        "Accueil",
        "Chantiers",
        "Gestion Utilisateurs",
        "Suivi de Bétonnage",
        "Suivi Contrôle Béton",
        "Historique Complet & PVs",
        "Synthèse Béton",
    ]
  elif current_role == "user":
    st.info("Rôle : **CONSULTATION (LECTURE SEULE)**")
    st.markdown("---")
    available_pages = [
        "Accueil",
        "Synthèse Béton",
        "Historique Complet & PVs",
    ]
  else:
    st.info(f"Rôle : **{current_role.upper()}**")
    st.markdown("---")
    available_pages = [
        "Accueil",
        "Synthèse Béton",
        "Historique Complet & PVs",
    ]

  # --- MODULE SYNCHRONISATION HORS LIGNE ---
  if OFFLINE_SUPPORT:
    st.markdown("---")
    pending_count = get_pending_count()
    if pending_count > 0:
      st.warning(f"📦 **{pending_count} fiche(s) en attente** (Hors Ligne)")
      if st.button(
          "🔄 Synchroniser vers Supabase",
          type="primary",
          use_container_width=True,
      ):
        if supabase:
          with st.spinner("Synchronisation des données en cours..."):
            synced_num, errors = sync_data_to_supabase(supabase)
            if synced_num > 0:
              st.success(
                  f"✅ {synced_num} fiche(s) envoyée(s) sur Supabase !"
              )
            if errors:
              for err in errors:
                st.error(err)
            st.rerun()
        else:
          st.error(
              "❌ Pas de connexion Internet détectée pour la synchronisation."
          )
    else:
      st.caption("🟢 Synchronisation : Données à jour.")

  st.markdown("---")

  # --- Redirection automatique vers "Suivi Contrôle Béton" (scan QR) ---
  st.session_state.setdefault("page_widget_seed", 0)
  st.session_state.setdefault("selected_page", None)

  qr_en_attente = bool(
      st.session_state.get("pending_qr_rec") or st.session_state.get("pending_qr_bid")
  )
  forcer_page_qr = qr_en_attente and not st.session_state.get("qr_page_applied", False)
  if forcer_page_qr:
    if "Suivi Contrôle Béton" in available_pages:
      st.session_state["selected_page"] = "Suivi Contrôle Béton"
      # Nouvelle clé => Streamlit traite le widget comme neuf et applique
      # obligatoirement l'index demandé (contrairement à un simple
      # pré-remplissage de session_state sur une clé déjà utilisée, qui peut
      # être ignoré si le widget a déjà un état côté navigateur).
      st.session_state["page_widget_seed"] += 1
    else:
      st.warning(
          "⚠️ Le scan QR pointe vers 'Suivi Contrôle Béton', mais votre rôle"
          " n'a pas accès à cette page."
      )
    st.session_state["qr_page_applied"] = True

  page_par_defaut = st.session_state.get("selected_page")
  if page_par_defaut not in available_pages:
    page_par_defaut = available_pages[0]
  index_par_defaut = available_pages.index(page_par_defaut)

  page = st.radio(
      "Menu Principal",
      available_pages,
      index=index_par_defaut,
      key=f"menu_radio_{st.session_state['page_widget_seed']}",
  )
  st.session_state["selected_page"] = page
  st.markdown("---")

  with st.expander("🔑 Changer mon mot de passe"):
    with st.form("change_pwd_form", clear_on_submit=True):
      old_pwd = st.text_input("Ancien mot de passe", type="password")
      new_pwd = st.text_input("Nouveau mot de passe", type="password")
      confirm_pwd = st.text_input("Confirmer le mot de passe", type="password")
      submit_pwd = st.form_submit_button(
          "Mettre à jour", use_container_width=True
      )

      if submit_pwd:
        user_record = st.session_state["users_db"].get(current_username)

        if not user_record:
          st.error(
              "❌ Changement impossible : vous êtes connecté avec un mot de passe"
              " générique. Demandez la création d'un compte nommé."
          )
        elif not securite.verifier_mot_de_passe(old_pwd, user_record["password"]):
          st.error("❌ L'ancien mot de passe est incorrect.")
        elif securite.valider_mot_de_passe(new_pwd, current_username):
          st.warning("⚠️ " + securite.valider_mot_de_passe(new_pwd, current_username))
        elif new_pwd != confirm_pwd:
          st.error("❌ Les nouveaux mots de passe ne correspondent pas.")
        else:
          success, err = save_user_db(
              current_username,
              new_pwd,
              user_record["role"],
              user_record["can_edit"],
              user_record.get("projets_autorises", []),
          )
          if success:
            st.session_state["users_db"] = load_users()
            st.success(
                "✅ Mot de passe modifié et synchronisé sur le serveur !"
            )
          else:
            st.error(f"❌ Erreur Supabase : {err}")

  st.markdown("---")
  if st.button("🚪 Déconnexion", use_container_width=True):
    # Déconnexion réelle : la session ET le cookie « Remember me » sont supprimés.
    _deconnecter()
    st.rerun()


def render_view(module, supabase_client):
  try:
    module.show(supabase_client, can_edit=st.session_state["can_edit"])
  except TypeError:
    try:
      module.show(supabase_client, user=st.session_state["user"])
    except TypeError:
      module.show(supabase_client)


# ==========================================
# 6. ROUTAGE DES VUES
# ==========================================
if page == "Accueil":
  effets_ia.appliquer("accueil")
  _nom_proj = projets_config.nom_projet(projets_config.projet_actif(st.session_state["user"]))
  st.title(f"🚚💧🌡️ Accueil - {_nom_proj}🔨🗜️🔬")
  effets_ia.pastille_statut("Plateforme en ligne")
  st.markdown("### Plateforme de Suivi et Contrôle Qualité - LPEE")

  st.markdown("---")
  # Image pleine largeur de la zone centrale (avant : colonne centrale à 50 %).
  with st.container():
    image_path = os.path.join(os.path.dirname(__file__), "LPEE sur chantier .JPG")
    if not os.path.exists(image_path):
      image_path = os.path.join(os.path.dirname(__file__), "LPEE")

    if os.path.exists(image_path):
      try:
        img = Image.open(image_path).convert("RGB")
        st.image(
            img,
            caption="LPEE sur chantier .JPG",
            use_container_width=True,
        )
      except Exception as e:
        st.error(f"Erreur lors de la lecture de l'image : {e}")
    else:
      st.warning("⚠️ L'image 'LPEE sur chantier .JPG' est introuvable à la racine.")

  st.markdown("---")
  st.markdown(f"""
    Bienvenue sur l'application centralisée de gestion des contrôles qualité pour le projet **{_nom_proj}**.

    Utilisez le menu de navigation latéral pour accéder aux différents modules de consultation et de suivi.
    """)

elif page == "Gestion Utilisateurs" and current_role == "admin":
  st.title("👥 Gestion des Utilisateurs & Mots de Passe")
  st.caption(
      "Consultez, ajoutez, modifiez et supprimez des utilisateurs de la"
      " plateforme (sauvegarde permanente Supabase)."
  )

  _flash_users = st.session_state.pop("flash_users", None)
  if _flash_users:
    st.success(_flash_users)

  # ---------------- Sécurité des mots de passe ----------------
  _flash_sec = st.session_state.pop("flash_securite", None)
  if _flash_sec:
    st.success(_flash_sec)
  _nb_clair = sum(
      1 for d in load_users().values() if not securite.est_hache(d["password"])
  )
  if _nb_clair:
    st.warning(
        f"⚠️ **{_nb_clair} compte(s)** ont encore un mot de passe **en clair** en base."
        " Cliquez ci-dessous pour les convertir en mots de passe hachés (les utilisateurs"
        " gardent exactement le même mot de passe)."
    )
    if st.button("🔐 Sécuriser tous les mots de passe (hachage)", type="primary"):
      _n, _err = hacher_tous_les_mots_de_passe()
      if _err:
        st.error(f"❌ Erreur Supabase après {_n} conversion(s) : {_err}")
      else:
        st.session_state["users_db"] = load_users()
        st.session_state["flash_securite"] = f"✅ {_n} mot(s) de passe converti(s) en haché."
        st.rerun()
  else:
    st.success("🔒 Tous les mots de passe sont hachés.")
  if REMEMBER_KEY_PAR_DEFAUT:
    st.info(
        "ℹ️ La fonction « Remember me » est désactivée : le secret **REMEMBER_SECRET_KEY**"
        " (chaîne aléatoire d'au moins 32 caractères) n'est pas défini dans les secrets"
        " Streamlit. La connexion par mot de passe fonctionne normalement."
    )
  if MOTS_DE_PASSE_MAITRES_ACTIFS:
    st.warning(
        "⚠️ Les mots de passe « maîtres » historiques sont **actifs** : ils donnent accès à"
        " tous les chantiers sans compte nommé. Pour les désactiver, ajoutez le secret"
        ' **MOTS_DE_PASSE_MAITRES = "non"** dans les secrets Streamlit.'
    )

  ROLES_LIST = ["laboratoire", "coordinateur_essais", "responsable_dossier", "ingenieur_dossier", "chef_laboratoire", "restricted_betonnage", "responsable_chantier", "admin", "user"]
  _registre = projets_config.get_projets()
  PROJETS_LIST = list(_registre.keys())
  PROJETS_LABELS = {
      p: f"{_registre[p]['nom']} ({_registre[p]['client']})" for p in PROJETS_LIST
  }

  col_add, col_edit, col_del = st.columns(3)

  with col_add:
    with st.expander("➕ Ajouter un utilisateur", expanded=False):
      with st.form("add_user_form", clear_on_submit=True):
        new_username = st.text_input("Nom d'utilisateur").strip().upper()
        new_password = st.text_input("Mot de passe", type="password")
        new_role = st.selectbox("Rôle", ROLES_LIST)
        new_can_edit = st.checkbox("Droit de modification (can_edit)")
        new_projets_labels = st.multiselect(
            "📁 Projets autorisés",
            options=[PROJETS_LABELS[p] for p in PROJETS_LIST],
            default=[],
            help="Optionnel. L'utilisateur ne pourra voir/saisir des données que"
                 " pour le(s) projet(s) coché(s) ici (sans effet pour un rôle"
                 " admin, qui voit toujours tous les projets). Si aucun projet"
                 " n'est choisi, un responsable de chantier pourra créer ses"
                 " propres chantiers depuis la page « Chantiers ».",
        )
        new_projets = [
            p for p in PROJETS_LIST if PROJETS_LABELS[p] in new_projets_labels
        ]
        submit_add = st.form_submit_button(
            "Ajouter l'utilisateur", use_container_width=True, type="primary"
        )

        if submit_add:
          if not new_username:
            st.error("❌ Le nom d'utilisateur ne peut pas être vide.")
          elif securite.valider_mot_de_passe(new_password, new_username):
            st.error("❌ " + securite.valider_mot_de_passe(new_password, new_username))
          elif new_username in st.session_state["users_db"]:
            st.warning(f"⚠️ L'utilisateur **{new_username}** existe déjà.")
          else:
            success, err = save_user_db(
                new_username, new_password, new_role, new_can_edit, new_projets
            )
            if success:
              st.session_state["users_db"] = load_users()
              st.success(
                  f"✅ Utilisateur **{new_username}** ajouté et synchronisé"
                  " sur le serveur !"
              )
              st.rerun()
            else:
              st.error(
                  f"❌ Erreur Supabase :\n\n`{err}`\n\n👉 *Vérifiez que RLS est"
                  " désactivé sur la table app_users dans Supabase.*"
              )

  with col_edit:
    with st.expander("✏️ Modifier un utilisateur", expanded=False):
      user_list = list(st.session_state["users_db"].keys())
      selected_user = st.selectbox(
          "Sélectionner un utilisateur", user_list, key="select_user_edit"
      )

      if selected_user:
        current_data = st.session_state["users_db"][selected_user]
        with st.form("edit_user_form"):
          mod_username = (
              st.text_input("Nom d'utilisateur", value=selected_user)
              .strip()
              .upper()
          )
          mod_password = st.text_input(
              "Nouveau mot de passe (laisser vide si inchangé)", type="password"
          )

          role_index = (
              ROLES_LIST.index(current_data["role"])
              if current_data["role"] in ROLES_LIST
              else 0
          )
          mod_role = st.selectbox("Rôle", ROLES_LIST, index=role_index)
          mod_can_edit = st.checkbox(
              "Droit de modification (can_edit)", value=current_data["can_edit"]
          )
          mod_projets_labels = st.multiselect(
              "📁 Projets autorisés",
              options=[PROJETS_LABELS[p] for p in PROJETS_LIST],
              default=[
                  PROJETS_LABELS[p]
                  for p in current_data.get("projets_autorises", [])
                  if p in PROJETS_LABELS
              ],
              help="Sans effet pour un rôle admin, qui voit toujours tous"
                   " les projets.",
          )
          mod_projets = [
              p for p in PROJETS_LIST if PROJETS_LABELS[p] in mod_projets_labels
          ]

          submit_edit = st.form_submit_button(
              "Enregistrer", use_container_width=True
          )

          if submit_edit:
            if not mod_username:
              st.error("❌ Le nom d'utilisateur ne peut pas être vide.")
            elif (
                mod_username != selected_user
                and mod_username in st.session_state["users_db"]
            ):
              st.error(
                  f"❌ Le nom d'utilisateur **{mod_username}** existe déjà."
              )
            elif mod_password != "" and securite.valider_mot_de_passe(mod_password, mod_username):
              st.error("❌ " + securite.valider_mot_de_passe(mod_password, mod_username))
            else:
              updated_password = (
                  mod_password
                  if mod_password != ""
                  else current_data["password"]
              )

              success, err = save_user_db(
                  mod_username, updated_password, mod_role, mod_can_edit, mod_projets
              )
              if success:
                if mod_username != selected_user:
                  delete_user_db(selected_user)
                  if selected_user == current_username:
                    st.session_state["user"]["username"] = mod_username

                st.session_state["users_db"] = load_users()
                st.success(
                    f"✅ Utilisateur **{mod_username}** mis à jour et"
                    " synchronisé !"
                )
                st.rerun()
              else:
                st.error(f"❌ Erreur Supabase :\n\n`{err}`")

  with col_del:
    with st.expander("🗑️ Supprimer un utilisateur", expanded=False):
      user_list = list(st.session_state["users_db"].keys())
      user_to_delete = st.selectbox(
          "Sélectionner l'utilisateur à supprimer",
          user_list,
          key="select_user_del",
      )

      if user_to_delete:
        if user_to_delete == current_username:
          st.warning(
              "⚠️ Vous ne pouvez pas supprimer votre propre compte connecté."
          )
        else:
          if st.button(
              "Supprimer définitivement",
              type="primary",
              use_container_width=True,
          ):
            success, err = delete_user_db(user_to_delete)
            if success:
              st.session_state["users_db"] = load_users()
              st.session_state["flash_users"] = (
                  f"🗑️ Utilisateur **{user_to_delete}** supprimé définitivement."
              )
              st.rerun()
            else:
              st.error(f"❌ Erreur Supabase :\n\n`{err}`")

  st.markdown("---")

  st.session_state["users_db"] = load_users()
  data_users = []
  for user, details in st.session_state["users_db"].items():
    projets_de_lutilisateur = (
        "Tous (admin)" if details["role"] == "admin"
        else ", ".join(
            projets_config.nom_projet(p) for p in details.get("projets_autorises", [])
        ) or "—"
    )
    data_users.append({
        "Utilisateur": user,
        "Mot de passe": (
            "🔒 Haché" if securite.est_hache(details["password"])
            else "⚠️ En clair (à sécuriser)"
        ),
        "Rôle": details["role"],
        "Droit de modification (can_edit)": details["can_edit"],
        "Projets autorisés": projets_de_lutilisateur,
    })

  st.dataframe(data_users, use_container_width=True)

elif page == "Chantiers" and current_role in projets_config.ROLES_CREATEURS_PROJET:
  st.title("🏗️ Mes Chantiers")
  _flash = st.session_state.pop("flash_chantier", None)
  if _flash:
    st.success(_flash)
  _reg = projets_config.get_projets()
  _user = st.session_state["user"]
  _mes = projets_config.liste_projets_utilisateur(_user)
  if projets_config.registre_en_secours():
    st.error(
        "⚠️ La table `projets` est inaccessible : registre de secours en lecture"
        " seule. La création, la modification et la suppression de chantiers"
        " échoueront. Vérifiez que `ajout_table_projets.sql` a été exécuté dans"
        " Supabase et que RLS ne bloque pas la table."
    )
  elif not _reg:
    st.warning(
        "Aucun chantier enregistré dans la table `projets`. Si vos chantiers"
        " existants ont disparu, exécutez la partie « INSERT » de"
        " `ajout_table_projets.sql`."
    )
  st.caption(
      "Vous ne voyez que les chantiers auxquels vous avez accès."
      if current_role != "admin"
      else "En tant qu'administrateur, vous voyez tous les chantiers."
  )
  if _mes:
    st.dataframe(
        [
            {
                "N° de dossier": _reg[p].get("num_dossier") or "-",
                "Réf. N° PV": _reg[p].get("ref_pv") or "-",
                "N° départ réception": _reg[p].get("num_reception_depart") or "-",
                "Laboratoire (PV)": _reg[p].get("type_labo") or projets_config.TYPE_LABO_DEFAUT,
                "Chantier": _reg[p]["nom"],
                "Client": _reg[p]["client"],
                "Identifiant": p,
                "Signataires PV": " | ".join(
                    f"{x['nom']} ({x['fonction']})" for x in _reg[p].get("signataires", [])
                ) or "-",
                "Bétons": " | ".join(projets_config.libelles_betons(p)) or "-",
                "Centrales": " | ".join(projets_config.centrales_chantier(p)) or "-",
                "Créé par": _reg[p].get("cree_par") or "-",
            }
            for p in _mes
        ],
        use_container_width=True,
        hide_index=True,
    )
  else:
    st.info("Aucun chantier pour le moment.")

  # ---------------- Création ----------------
  st.markdown("---")
  st.subheader("➕ Créer un nouveau chantier")
  with st.form("creer_chantier_form", clear_on_submit=True):
    nom_ch = st.text_input("Nom du chantier", placeholder="ex : Pont Oued Bouregreg")
    client_ch = st.text_input("Client", placeholder="ex : TGCC")
    dossier_ch = st.text_input("N° de dossier", placeholder="ex : 2026/0123")
    ref_pv_ch = st.text_input(
        "Réf. N° du PV (préfixe)",
        placeholder="ex : 25/260/LGV/ B/",
        help="Préfixe affiché dans la case « RE N° » des PV de ce chantier, devant la référence de contrôle.",
    )
    logo_ch = st.file_uploader(
        "Logo du chantier (facultatif)",
        type=["png", "jpg", "jpeg"],
        help="Affiché dans l'en-tête des PV de ce chantier, à droite du logo LPEE. "
             "PNG ou JPG, 2 Mo maximum.",
    )
    num_depart_ch = st.number_input(
        "N° de démarrage des réceptions",
        min_value=0, value=0, step=1,
        help="Premier N° de réception attribué automatiquement aux bétonnages avec "
             "prélèvement de ce chantier (les suivants s'incrémentent de 1). "
             "Laisser à 0 pour commencer à 1.",
    )
    type_labo_ch = st.selectbox(
        "Type de laboratoire (affiché sur les PV de béton)",
        projets_config.TYPES_LABO,
        index=0,
        help="Intitulé « Laboratoire de Contrôle … » imprimé dans l'en-tête des PV de ce chantier.",
    )
    intitule_ch = st.text_area(
        "Intitulé du chantier (facultatif)",
        placeholder="Texte complet affiché dans la case « Chantier » des PV",
        help="S'il est vide, le nom du chantier est utilisé sur les PV.",
    )
    st.markdown("**✍️ Signataires des PV** — Nom et fonction")
    st.caption(
        "Les personnes qui signent les PV de ce chantier (1 à 3). "
        "Les lignes sans nom sont ignorées."
    )
    signataires_ch = []
    for _i, _f_def in enumerate(["Responsable d'essai", "Chef de laboratoire", "Coordinateur d'essai"]):
      _cn, _cf = st.columns([3, 2])
      _nom_s = _cn.text_input(f"Nom {_i + 1}", key=f"sig_nom_new_{_i}", placeholder="ex : A.ALAMI")
      _fct_s = _cf.selectbox(
          f"Fonction {_i + 1}", projets_config.FONCTIONS_SIGNATAIRES,
          index=projets_config.FONCTIONS_SIGNATAIRES.index(_f_def), key=f"sig_fct_new_{_i}",
      )
      signataires_ch.append({"nom": _nom_s, "fonction": _fct_s})
    betons_ch = projets_config.editeur_betons([], "betons_new")
    centrales_ch = projets_config.editeur_centrales([], "centrales_new")
    submit_ch = st.form_submit_button("Créer le chantier", type="primary")
    if submit_ch:
      if current_role != "admin" and not projets_config.compte_en_base(supabase, current_username):
        st.error(
            "❌ Votre compte n'est pas enregistré dans la table app_users : un"
            " compte nommé est nécessaire pour créer un chantier."
        )
      else:
        ok, resultat = projets_config.creer_projet(
            supabase, nom_ch, client_ch, current_username, dossier_ch, intitule_ch,
            signataires_ch, ref_pv=ref_pv_ch, type_labo=type_labo_ch,
            num_reception_depart=num_depart_ch,
            logo=(logo_ch.getvalue() if logo_ch else None),
            betons=betons_ch,
            centrales=centrales_ch,
        )
        if not ok:
          st.error(f"❌ {resultat}")
        else:
          nouveau_pid = resultat
          reprise = st.session_state.pop("_creation_reprise", False)
          if current_role != "admin":
            ok_u, err_u = projets_config.attribuer_acces(supabase, current_username, nouveau_pid)
            if not ok_u:
              st.error(
                  f"⚠️ Chantier créé mais l'accès n'a pas pu être enregistré : {err_u}"
              )
              st.stop()
            st.session_state["users_db"] = load_users()
            _acces = st.session_state["user"].get("projets_autorises", [])
            if nouveau_pid not in _acces:
              st.session_state["user"]["projets_autorises"] = _acces + [nouveau_pid]
          st.session_state["projet_actif"] = nouveau_pid
          st.session_state["_projet_a_selectionner"] = nouveau_pid
          st.session_state["flash_chantier"] = (
              f"✅ Ce chantier existait déjà à votre nom : il est de nouveau rattaché à votre compte et sélectionné."
              if reprise else
              f"✅ Chantier « {nom_ch.strip()} » créé et sélectionné."
          )
          st.rerun()

  # ---------------- Modification ----------------
  _modifiables = [p for p in _mes if projets_config.peut_modifier_projet(_user, p)]
  if _modifiables:
    st.markdown("---")
    st.subheader("✏️ Modifier un chantier")
    pid_mod = st.selectbox(
        "Chantier à modifier", _modifiables,
        format_func=projets_config.libelle_projet, key="select_chantier_modif",
    )
    info_mod = _reg[pid_mod]
    with st.form(f"modifier_chantier_form_{pid_mod}"):
      nom_m = st.text_input("Nom du chantier", value=info_mod["nom"])
      client_m = st.text_input("Client", value=info_mod["client"])
      dossier_m = st.text_input("N° de dossier", value=info_mod.get("num_dossier") or "")
      ref_pv_m = st.text_input(
          "Réf. N° du PV (préfixe)", value=info_mod.get("ref_pv") or "",
          placeholder="ex : 25/260/LGV/ B/",
      )
      _logo_actuel = projets_config.logo_chantier_bytes(pid_mod)
      if _logo_actuel:
        st.image(_logo_actuel, caption="Logo actuel du chantier", width=140)
      logo_m = st.file_uploader(
          "Nouveau logo du chantier (facultatif)" if _logo_actuel else "Logo du chantier (facultatif)",
          type=["png", "jpg", "jpeg"], key=f"logo_m_{pid_mod}",
          help="Affiché dans l'en-tête des PV de ce chantier. PNG ou JPG, 2 Mo maximum.",
      )
      suppr_logo_m = st.checkbox(
          "Supprimer le logo actuel", value=False, key=f"suppr_logo_m_{pid_mod}",
      ) if _logo_actuel else False
      num_depart_m = st.number_input(
          "N° de démarrage des réceptions",
          min_value=0, step=1, value=int(info_mod.get("num_reception_depart") or 0),
          key=f"num_depart_m_{pid_mod}",
          help="Premier N° de réception attribué automatiquement aux bétonnages avec "
               "prélèvement. 0 = commencer à 1 (ou à la suite du dernier N° numérique existant).",
      )
      _tl_actuel = info_mod.get("type_labo") or projets_config.TYPE_LABO_DEFAUT
      type_labo_m = st.selectbox(
          "Type de laboratoire (affiché sur les PV de béton)",
          projets_config.TYPES_LABO,
          index=(projets_config.TYPES_LABO.index(_tl_actuel)
                 if _tl_actuel in projets_config.TYPES_LABO else 0),
      )
      intitule_m = st.text_area(
          "Intitulé du chantier (affiché sur les PV)",
          value=info_mod.get("intitule") or "",
          help="S'il est vide, le nom du chantier est utilisé sur les PV.",
      )
      st.markdown("**✍️ Signataires des PV** — Nom et fonction")
      _sig_exist = info_mod.get("signataires") or (
          projets_config.SIGNATAIRES_LGV if pid_mod == projets_config.PROJET_PAR_DEFAUT else []
      )
      _f_defs = ["Responsable d'essai", "Chef de laboratoire", "Coordinateur d'essai"]
      signataires_m = []
      for _i in range(3):
        _cur = _sig_exist[_i] if _i < len(_sig_exist) else {"nom": "", "fonction": _f_defs[_i]}
        _cn, _cf = st.columns([3, 2])
        _nom_s = _cn.text_input(f"Nom {_i + 1}", value=_cur["nom"], key=f"sig_nom_m_{pid_mod}_{_i}")
        _fct_s = _cf.selectbox(
            f"Fonction {_i + 1}", projets_config.FONCTIONS_SIGNATAIRES,
            index=projets_config.FONCTIONS_SIGNATAIRES.index(_cur["fonction"]),
            key=f"sig_fct_m_{pid_mod}_{_i}",
        )
        signataires_m.append({"nom": _nom_s, "fonction": _fct_s})
      betons_m = projets_config.editeur_betons(info_mod.get("betons"), f"betons_m_{pid_mod}")
      centrales_m = projets_config.editeur_centrales(info_mod.get("centrales"), f"centrales_m_{pid_mod}")
      st.caption(f"Identifiant interne (non modifiable) : `{pid_mod}`")
      submit_m = st.form_submit_button("Enregistrer les modifications")
      if submit_m:
        ok_m, msg_m = projets_config.modifier_projet(
            supabase, pid_mod, nom_m, client_m, dossier_m, intitule_m, signataires_m,
            ref_pv=ref_pv_m, type_labo=type_labo_m,
            num_reception_depart=num_depart_m,
            logo=(logo_m.getvalue() if logo_m else None),
            supprimer_logo=bool(suppr_logo_m),
            betons=betons_m,
            centrales=centrales_m,
        )
        if ok_m:
          try:
            from audit_log import enregistrer_modification
            enregistrer_modification(
                supabase,
                table_concernee="projets",
                enregistrement_id=pid_mod,
                action="MODIFICATION",
                anciennes_valeurs={
                    "nom": info_mod["nom"], "client": info_mod["client"],
                    "num_dossier": info_mod.get("num_dossier") or "",
                    "ref_pv": info_mod.get("ref_pv") or "",
                    "num_reception_depart": info_mod.get("num_reception_depart") or 0,
                    "type_labo": info_mod.get("type_labo") or projets_config.TYPE_LABO_DEFAUT,
                    "signataires": info_mod.get("signataires") or [],
                    "betons": info_mod.get("betons") or [],
                    "centrales": info_mod.get("centrales") or [],
                },
                nouvelles_valeurs={
                    "nom": nom_m.strip(), "client": client_m.strip(),
                    "num_dossier": dossier_m.strip(),
                    "ref_pv": ref_pv_m.strip(),
                    "num_reception_depart": int(num_depart_m or 0),
                    "type_labo": type_labo_m,
                    "signataires": projets_config.nettoyer_signataires(signataires_m),
                    "betons": projets_config.valider_betons(betons_m)[0],
                    "centrales": centrales_m,
                },
            )
          except Exception:
            pass
          st.session_state["flash_chantier"] = f"✅ {msg_m}"
          st.rerun()
        else:
          st.error(f"❌ {msg_m}")

  # ---------------- Suppression ----------------
  _supprimables = [p for p in _mes if projets_config.peut_supprimer_projet(_user, p)]
  if _supprimables:
    st.markdown("---")
    st.subheader("🗑️ Supprimer un chantier")
    st.warning(
        "⚠️ La suppression est **définitive** : le chantier, toutes ses fiches de"
        " bétonnage et toutes ses éprouvettes sont effacés. L'accès est retiré à"
        " tous les utilisateurs."
    )
    pid_del = st.selectbox(
        "Chantier à supprimer", _supprimables,
        format_func=projets_config.libelle_projet, key="select_chantier_suppr",
    )
    nb_bet, nb_ep = projets_config.compter_donnees_projet(supabase, pid_del)
    st.info(
        f"Ce chantier contient **{nb_bet if nb_bet is not None else '?'}** fiche(s) de"
        f" bétonnage et **{nb_ep if nb_ep is not None else '?'}** éprouvette(s)."
    )
    nom_attendu = _reg[pid_del]["nom"]
    confirmation = st.text_input(
        f"Pour confirmer, tapez exactement le nom du chantier : {nom_attendu}",
        key=f"confirm_suppr_{pid_del}",
    )
    if st.button(
        "🗑️ Supprimer définitivement ce chantier", type="primary",
        disabled=(confirmation.strip() != nom_attendu), key=f"btn_suppr_{pid_del}",
    ):
      info_del = dict(_reg[pid_del])
      try:
        from audit_log import enregistrer_modification
        enregistrer_modification(
            supabase,
            table_concernee="projets",
            enregistrement_id=pid_del,
            action="SUPPRESSION",
            anciennes_valeurs=info_del,
            commentaire=(
                f"Suppression du chantier avec {nb_bet} fiche(s) de bétonnage"
                f" et {nb_ep} éprouvette(s)"
            ),
        )
      except Exception:
        pass
      ok_d, msg_d = projets_config.supprimer_projet(supabase, pid_del)
      if ok_d:
        # Mettre à jour la session de l'utilisateur courant
        st.session_state["users_db"] = load_users()
        st.session_state["user"]["projets_autorises"] = [
            p for p in st.session_state["user"].get("projets_autorises", []) if p != pid_del
        ]
        st.session_state["flash_chantier"] = f"✅ {msg_d}"
        st.rerun()
      else:
        st.error(f"❌ {msg_d}")

elif page == "Mon équipe" and current_role == "responsable_chantier":
  st.title("👥 Mon équipe")
  _flash = st.session_state.pop("flash_equipe", None)
  if _flash:
    st.success(_flash)
  _user = st.session_state["user"]
  _gerables = projets_config.projets_gerables(_user)
  _reserves = set(DEFAULT_USERS.keys()) | {"ADMIN", "USER"}
  _roles_eq = projets_config.ROLES_EQUIPE
  _roles_ajout = projets_config.ROLES_EQUIPE_AJOUT

  if not _gerables:
    st.info("Aucun chantier à gérer. Créez d'abord un chantier dans la page « Chantiers ».")
  else:
    _actif = projets_config.projet_actif(_user)
    pid_eq = st.selectbox(
        "Chantier", _gerables,
        index=_gerables.index(_actif) if _actif in _gerables else 0,
        format_func=projets_config.libelle_projet, key="select_equipe_chantier",
    )
    st.caption(
        "Les personnes de votre équipe ne voient que les données des chantiers auxquels"
        " vous leur donnez accès. Vous ne pouvez gérer que les comptes de vos propres chantiers."
    )

    membres = projets_config.lister_equipe(supabase, pid_eq)
    if membres:
      st.dataframe(
          [
              {
                  "Utilisateur": m["username"],
                  "Rôle": (
                      "Responsable de chantier" if m["role"] == "responsable_chantier"
                      else _roles_ajout.get(m["role"], m["role"])
                  ),
                  "Droit de modification": "Oui" if m["can_edit"] else "Non",
                  "Autres chantiers": "Oui" if m["partage"] else "Non",
              }
              for m in membres
          ],
          use_container_width=True, hide_index=True,
      )
    else:
      st.info("Aucun membre pour ce chantier pour le moment.")

    # ---------------- Nouveau membre ----------------
    st.markdown("---")
    st.subheader("➕ Ajouter une personne à ce chantier")
    with st.form(f"form_ajout_membre_{pid_eq}", clear_on_submit=True):
      nm = st.text_input("Nom d'utilisateur", placeholder="ex : A.ALAMI")
      pw = st.text_input(f"Mot de passe ({securite.LONGUEUR_MINI} caractères minimum)", type="password")
      rl = st.selectbox("Rôle", list(_roles_ajout.keys()), format_func=lambda r: _roles_ajout[r])
      ce = st.checkbox(
          "Droit de modification", value=True,
          help="Permet de modifier / corriger les fiches et les essais déjà enregistrés.",
      )
      go_add = st.form_submit_button("Ajouter à mon équipe", type="primary")
      if go_add:
        ok, msg = projets_config.ajouter_membre(
            supabase, nm, pw, rl, ce, [pid_eq], noms_reserves=_reserves
        )
        if ok:
          st.session_state["users_db"] = load_users()
          st.session_state["flash_equipe"] = f"✅ {msg}"
          st.rerun()
        else:
          st.error(f"❌ {msg}")

    # ---------------- Compte existant ----------------
    _existants = projets_config.comptes_a_ajouter(supabase, pid_eq)
    if _existants:
      st.markdown("---")
      st.subheader("🔗 Ajouter un compte existant à ce chantier")
      st.caption("La personne garde son mot de passe, son rôle et ses autres chantiers.")
      sel_ex = st.selectbox("Compte", _existants, key=f"select_existant_{pid_eq}")
      if st.button("Donner accès à ce chantier", key=f"btn_existant_{pid_eq}"):
        ok, msg = projets_config.ajouter_compte_existant(supabase, sel_ex, pid_eq)
        if ok:
          st.session_state["users_db"] = load_users()
          st.session_state["flash_equipe"] = f"✅ {msg}"
          st.rerun()
        else:
          st.error(f"❌ {msg}")

    # ---------------- Modifier / retirer ----------------
    _gerables_m = [m for m in membres if m["gerable"]]
    if _gerables_m:
      st.markdown("---")
      st.subheader("✏️ Modifier ou retirer une personne")
      noms_m = [m["username"] for m in _gerables_m]
      sel = st.selectbox("Membre", noms_m, key=f"select_membre_{pid_eq}")
      mb = next(m for m in _gerables_m if m["username"] == sel)

      if mb["partage"]:
        st.info(
            "Ce compte est aussi utilisé sur un autre chantier : seul un administrateur peut"
            " modifier son rôle ou son mot de passe. Vous pouvez seulement le retirer de"
            " votre chantier."
        )
      else:
        with st.form(f"form_modif_membre_{pid_eq}_{sel}"):
          roles_l = list(_roles_eq.keys())
          rl_m = st.selectbox(
              "Rôle", roles_l,
              index=roles_l.index(mb["role"]) if mb["role"] in roles_l else 0,
              format_func=lambda r: _roles_eq[r],
          )
          ce_m = st.checkbox("Droit de modification", value=mb["can_edit"])
          pw_m = st.text_input(
              "Nouveau mot de passe (laisser vide pour ne pas le changer)", type="password"
          )
          go_mod = st.form_submit_button("Enregistrer les modifications")
          if go_mod:
            ok, msg = projets_config.modifier_membre(supabase, sel, rl_m, ce_m, pw_m)
            if ok:
              st.session_state["users_db"] = load_users()
              st.session_state["flash_equipe"] = f"✅ {msg}"
              st.rerun()
            else:
              st.error(f"❌ {msg}")

      supprimer_aussi = False
      if not mb["partage"]:
        supprimer_aussi = st.checkbox(
            "Supprimer aussi le compte (il n'est utilisé sur aucun autre chantier)",
            key=f"suppr_compte_{pid_eq}_{sel}",
        )
      if st.button(
          "🗑️ Supprimer le compte" if supprimer_aussi else "➖ Retirer de ce chantier",
          key=f"btn_retirer_{pid_eq}_{sel}",
      ):
        if supprimer_aussi:
          ok, msg = projets_config.supprimer_compte_membre(supabase, sel)
        else:
          ok, msg = projets_config.retirer_membre(supabase, sel, pid_eq)
        if ok:
          st.session_state["users_db"] = load_users()
          st.session_state["flash_equipe"] = f"✅ {msg}"
          st.rerun()
        else:
          st.error(f"❌ {msg}")

elif page == "Suivi de Bétonnage":
  render_view(suivi_Betonnage, supabase)
elif page == "Suivi Contrôle Béton":
  render_view(suivi_controle_beton, supabase)
elif page == "Historique Complet & PVs":
  render_view(historique_pvs, supabase)
elif page == "Synthèse Béton":
  render_view(synthese_Beton, supabase)
