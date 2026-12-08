import configparser
import ctypes
import io
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import sys
import time
import cv2
import numpy as np
from PIL import Image
from pypdf import PdfReader
import requests

# 1. Détection du dossier réel (script Python ou exécutable PyInstaller)
if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

CONFIG_PATH = os.path.join(BASE_DIR, "config.ini")
HISTORY_PATH = os.path.join(BASE_DIR, "sent_history.json")
LOG_PATH = os.path.join(BASE_DIR, "pharmakode.log")

AWS_TIMEOUT = (5, 15)
MAX_RETRIES_AWS = 3
MAX_RETRIES_FICHIER = 3
FENETRE_RATTRAPAGE_DEMARRAGE_SEC = 7200  # Traite les PDF de moins de 2h au démarrage

QR_DETECTOR = cv2.QRCodeDetector()

# Expressions régulières pré-compilées (évite la recompilation à chaque PDF)
MOTIF_MOBILE_DZ = re.compile(r"(?:\+213|00213|\(0\)|0)\s*([567](?:[\s./-]?\d){8})")
MOTS_CLES_PATIENT = re.compile(
    r"\b(?:Patient|Nom|Tél|Tel|Téléphone|Mobile|Mob|GSM|Portable|Contact|M\.|Mme|Mlle|Enfant)\b",
    re.IGNORECASE,
)
MOTIF_URL = re.compile(r"(https?://[^\s<>\"')]+)")
MOTIF_ENTETE_LABO = re.compile(r"\b(?:Laboratoire|Labo)\b", re.IGNORECASE)
MOTIF_NETTOYAGE_LABO = re.compile(r"(?:Tél|Tel|Fax|Mob|Adresse)\s*:", re.IGNORECASE)

DOMAINES_URL_IGNORES = (
    "adobe.com",
    "microsoft.com",
    "w3.org",
    "schemas.",
    "purl.org",
)

CONFIG_DEFAULTS = {
    "API": {
        "lambda_url": "https://fzajtajg4baxxmdxumk6xvaxqm0vvvga.lambda-url.eu-north-1.on.aws/",
        "api_secret": "phk_mvp_2026",
    },
    "LABORATOIRE": {
        "labo_id": "A_CONFIGURER",
        "labo_nom": "AUTO",
        "dossier_export": os.path.join(BASE_DIR, "Exports_SIL"),
        "url_portail_defaut": "",
        "tels_labo_ignorer": "",
        "anti_doublon_heures": "24",
    },
    "EXTRACTION_SIL": {
        "regex_dossier": r"(?:N[\xB0o]?\s*)?(?:Dossier|Demande|R[\xE9e]f|Ref|Bilan|Code|ID)\s*[:#\xB0-]?\s*([A-Z0-9/_-]{3,})",
        "regex_patient": r"(?:Patient|Nom\s*(?:&|et)?\s*Pr[\xE9e]nom|Nom|B[\xE9e]n[\xE9e]ficiaire)\s*[:#-]?\s*([A-Za-z\xC0-\xFF.'-]+(?:[^\S\r\n]+[A-Za-z\xC0-\xFF.'-]+)*)",
    },
}


def initialiser_logs():
    logger = logging.getLogger("PharmakodeAgent")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = RotatingFileHandler(
            LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
        )
        formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    return logger


logger = initialiser_logs()


def verrou_instance_unique():
    """Empêche deux instances de tourner simultanément sur le même poste Windows."""
    if os.name == "nt":
        mutex = ctypes.windll.kernel32.CreateMutexW(
            None, False, "Global\\PharmakodeAgentMutex_Universal"
        )
        if ctypes.windll.kernel32.GetLastError() == 183:
            logger.warning("Instance déjà active détectée. Fermeture du doublon.")
            sys.exit(0)
        return mutex
    return None


def charger_config():
    """Charge config.ini avec repli automatique sur CONFIG_DEFAULTS pour éviter tout KeyError."""
    config = configparser.ConfigParser(interpolation=None)
    config.read_dict(CONFIG_DEFAULTS)

    if not os.path.exists(CONFIG_PATH):
        sauvegarder_config(config)
    else:
        config.read(CONFIG_PATH, encoding="utf-8-sig")

    return config


def sauvegarder_config(config):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            config.write(f)
    except Exception as e:
        logger.warning(f"Impossible de mettre à jour config.ini : {e}")


class GestionnaireAntiDoublon:
    def __init__(self, chemin_fichier, fenetre_heures=24):
        self.chemin = chemin_fichier
        try:
            heures = int(fenetre_heures)
        except (TypeError, ValueError):
            heures = 24
        self.fenetre_sec = max(1, heures) * 3600
        self.historique = self._charger()

    def _charger(self):
        if not os.path.exists(self.chemin):
            return {}
        try:
            with open(self.chemin, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _sauvegarder(self):
        maintenant = time.time()
        self.historique = {
            k: ts for k, ts in self.historique.items() if (maintenant - ts) < 7 * 86400
        }
        tmp_path = f"{self.chemin}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self.historique, f, indent=2)
            os.replace(tmp_path, self.chemin)
        except Exception as e:
            logger.error(f"Erreur sauvegarde historique : {e}")

    def est_doublon(self, cle):
        ts = self.historique.get(cle)
        return bool(ts and (time.time() - ts) < self.fenetre_sec)

    def marquer_envoye(self, cle):
        self.historique[cle] = time.time()
        self._sauvegarder()


def attendre_stabilite_pdf(chemin_pdf, max_attente=15.0, intervalle=0.4):
    debut = time.time()
    taille_precedente = -1

    while (time.time() - debut) < max_attente:
        try:
            if not os.path.exists(chemin_pdf):
                time.sleep(intervalle)
                continue

            taille_actuelle = os.path.getsize(chemin_pdf)
            if taille_actuelle > 0 and taille_actuelle == taille_precedente:
                with open(chemin_pdf, "rb") as f:
                    header = f.read(5)
                if header.startswith(b"%PDF"):
                    return True

            taille_precedente = taille_actuelle
        except (OSError, PermissionError):
            taille_precedente = -1

        time.sleep(intervalle)

    logger.warning(f"Délai dépassé (fichier verrouillé ou vide) : {chemin_pdf}")
    return False


def normaliser_mobile_dz(brut):
    """Convertit n'importe quel mobile algérien (05/06/07, +213, 00213) vers 213XXXXXXXXX."""
    chiffres = re.sub(r"\D", "", brut or "")
    if chiffres.startswith("00213"):
        chiffres = chiffres[5:]
    elif chiffres.startswith("213"):
        chiffres = chiffres[3:]
    elif chiffres.startswith("0"):
        chiffres = chiffres[1:]

    if len(chiffres) == 9 and chiffres[0] in ("5", "6", "7"):
        return f"213{chiffres}"
    return None


def detecter_nom_labo_pdf(texte_page1):
    """Détecte automatiquement le nom du laboratoire dans l'en-tête du PDF si labo_nom=AUTO."""
    lignes = [l.strip() for l in texte_page1.splitlines() if l.strip()]
    for ligne in lignes[:12]:
        if MOTIF_ENTETE_LABO.search(ligne) and len(ligne) <= 90:
            nom_propre = MOTIF_NETTOYAGE_LABO.split(ligne)[0].strip(" -|•")
            if len(nom_propre) >= 6:
                return nom_propre
    return None


def extraire_telephone_patient(texte_complet, tels_ignores_set):
    """Extrait le mobile du patient en évitant les numéros du laboratoire."""
    lignes = [l.strip() for l in texte_complet.splitlines() if l.strip()]

    for ligne in lignes:
        if MOTS_CLES_PATIENT.search(ligne):
            for match in MOTIF_MOBILE_DZ.finditer(ligne):
                num = normaliser_mobile_dz(match.group(0))
                if num and num not in tels_ignores_set:
                    return num

    zone_corps = "\n".join(lignes[:-3]) if len(lignes) > 6 else texte_complet
    for match in MOTIF_MOBILE_DZ.finditer(zone_corps):
        num = normaliser_mobile_dz(match.group(0))
        if num and num not in tels_ignores_set:
            return num

    return None


def extraire_prenom_patient(texte_complet, regex_patient):
    """Extrait le prénom du patient (gère NOM Prénom et NOM PRENOM des SIL algériens)."""
    civilites = {"m", "mr", "mme", "mlle", "dr", "pr", "enfant", "enf", "patient", "patiente"}

    match_pat = re.search(regex_patient, texte_complet, re.IGNORECASE)
    if not match_pat:
        match_pat = re.search(
            r"(?:^|\n)\s*(?:M\.|Mme|Mlle|Enfant)\s+([A-Za-z\xC0-\xFF.'-]+(?:[^\S\r\n]+[A-Za-z\xC0-\xFF.'-]+)*)",
            texte_complet,
        )

    if match_pat:
        mots = [
            m.strip(".,- ")
            for m in match_pat.group(1).strip().split()
            if m.strip(".,- ").lower() not in civilites and len(m.strip(".,- ")) >= 2
        ]
        if mots:
            if len(mots) >= 2 and mots[0].isupper():
                return mots[1].capitalize()
            return mots[0].capitalize()

    return "Patient"


def decoder_qr_depuis_pages(pages):
    """Recherche un QR Code contenant une URL uniquement sur les images de taille plausible."""
    for page in pages:
        for img_file in page.images:
            try:
                pil_img = Image.open(io.BytesIO(img_file.data))
                w, h = pil_img.size
                if w < 60 or h < 60 or max(w, h) / max(1, min(w, h)) > 2.0:
                    continue

                img_rgb = pil_img.convert("RGB")
                img_bgr = cv2.cvtColor(np.array(img_rgb), cv2.COLOR_RGB2BGR)
                img_padded = cv2.copyMakeBorder(
                    img_bgr, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=(255, 255, 255)
                )
                data, _, _ = QR_DETECTOR.detectAndDecode(img_padded)
                if data and data.strip().lower().startswith(("http://", "https://")):
                    return data.strip()
            except Exception:
                continue
    return None


def analyser_pdf_local(chemin_pdf, config):
    labo_cfg = config["LABORATOIRE"]
    sil_cfg = config["EXTRACTION_SIL"]

    reader = PdfReader(chemin_pdf)
    texte_pages = [page.extract_text() or "" for page in reader.pages]
    texte_complet = "\n".join(texte_pages)

    if labo_cfg.get("labo_nom", "").strip().upper() == "AUTO" and texte_pages:
        nom_detecte = detecter_nom_labo_pdf(texte_pages[0])
        if nom_detecte:
            labo_cfg["labo_nom"] = nom_detecte
            sauvegarder_config(config)
            logger.info(f"Nom du laboratoire détecté automatiquement : {nom_detecte}")

    bruts_ignores = [x.strip() for x in labo_cfg.get("tels_labo_ignorer", "").split(",") if x.strip()]
    tels_ignores = {n for n in (normaliser_mobile_dz(x) for x in bruts_ignores) if n}

    tel = extraire_telephone_patient(texte_complet, tels_ignores)
    if not tel:
        return None, "Patient", "BILAN", ""

    regex_dos = sil_cfg.get("regex_dossier", CONFIG_DEFAULTS["EXTRACTION_SIL"]["regex_dossier"])
    match_dos = re.search(regex_dos, texte_complet, re.IGNORECASE)
    nom_fichier_propre = re.sub(r"[^A-Za-z0-9_-]", "", os.path.splitext(os.path.basename(chemin_pdf))[0])
    dossier_ref = match_dos.group(1).strip() if match_dos else (nom_fichier_propre or "BILAN")

    regex_pat = sil_cfg.get("regex_patient", CONFIG_DEFAULTS["EXTRACTION_SIL"]["regex_patient"])
    prenom = extraire_prenom_patient(texte_complet, regex_pat)

    url_portail = ""
    for match_url in MOTIF_URL.finditer(texte_complet):
        candidat = match_url.group(1).rstrip(".,;")
        if not any(dom in candidat.lower() for dom in DOMAINES_URL_IGNORES):
            url_portail = candidat
            break

    if not url_portail:
        url_portail = decoder_qr_depuis_pages(reader.pages) or ""

    url_defaut = labo_cfg.get("url_portail_defaut", "").strip()
    if not url_portail and url_defaut:
        url_portail = f"{url_defaut.rstrip('/')}/r/{dossier_ref}"

    if not url_portail:
        url_portail = "Disponible à l'accueil du laboratoire"

    return tel, prenom, dossier_ref, url_portail


def envoyer_vers_lambda(session, api_cfg, payload):
    lambda_url = api_cfg.get("lambda_url", "").strip()
    api_secret = api_cfg.get("api_secret", "").strip()

    for tentative in range(1, MAX_RETRIES_AWS + 1):
        try:
            resp = session.post(
                lambda_url,
                json=payload,
                headers={"x-api-key": api_secret, "x-api-secret": api_secret},
                timeout=AWS_TIMEOUT,
            )
            if 200 <= resp.status_code < 300:
                return True
            if resp.status_code == 402:
                logger.error("CRÉDITS ÉPUISÉS sur le compte Pharmakode (HTTP 402). Recharge requise.")
                return False
            logger.warning(
                f"Réponse AWS HTTP {resp.status_code} (tentative {tentative}/{MAX_RETRIES_AWS}) : {resp.text[:200]}"
            )
            if 400 <= resp.status_code < 500:
                return False
        except requests.Timeout:
            logger.warning(f"Timeout AWS (tentative {tentative}/{MAX_RETRIES_AWS})")
        except requests.RequestException as e:
            logger.warning(f"Erreur réseau AWS (tentative {tentative}/{MAX_RETRIES_AWS}) : {e}")

        if tentative < MAX_RETRIES_AWS:
            time.sleep(2 * tentative)

    return False


def traiter_pdf(chemin, config, anti_doublon, session):
    nom_fichier = os.path.basename(chemin)
    labo_cfg = config["LABORATOIRE"]

    if not attendre_stabilite_pdf(chemin):
        return False

    try:
        tel, prenom, dossier, url_portail = analyser_pdf_local(chemin, config)
    except Exception as e:
        logger.error(f"Erreur lecture PDF '{nom_fichier}' : {e}")
        return False

    if not tel:
        logger.info(f"Ignoré (aucun mobile patient trouvé) : {nom_fichier}")
        return True

    cle_dedup = f"{tel}_{dossier}"
    if anti_doublon.est_doublon(cle_dedup):
        logger.info(f"Doublon bloqué (déjà envoyé sous 24h) : {cle_dedup}")
        return True

    nom_labo_envoi = labo_cfg.get("labo_nom", "").strip()
    if not nom_labo_envoi or nom_labo_envoi.upper() == "AUTO":
        nom_labo_envoi = "Votre Laboratoire d'Analyses"

    payload = {
        "labo_id": labo_cfg.get("labo_id", "demo").strip(),
        "labo_nom": nom_labo_envoi,
        "dossier_ref": dossier,
        "patient_prenom": prenom,
        "patient_tel": tel,
        "url_portail": url_portail,
    }

    if envoyer_vers_lambda(session, config["API"], payload):
        anti_doublon.marquer_envoye(cle_dedup)
        logger.info(f"OK | labo={payload['labo_id']} | dossier={dossier} | tel=***{tel[-4:]}")
        return True

    logger.error(f"Échec envoi AWS après {MAX_RETRIES_AWS} essais : {nom_fichier}")
    return False


def lister_pdfs_scandir(dossier_racine):
    """Parcours rapide via os.scandir (lit le mtime sans appel stat() supplémentaire sous Windows)."""
    fichiers_pdf = {}
    pile_dossiers = [dossier_racine]

    while pile_dossiers:
        courant = pile_dossiers.pop()
        try:
            with os.scandir(courant) as entrees:
                for entree in entrees:
                    if entree.is_dir(follow_symlinks=False):
                        pile_dossiers.append(entree.path)
                    elif entree.is_file(follow_symlinks=False) and entree.name.lower().endswith(".pdf"):
                        fichiers_pdf[entree.path] = entree.stat(follow_symlinks=False).st_mtime
        except OSError:
            continue

    return fichiers_pdf


if __name__ == "__main__":
    _mutex = verrou_instance_unique()
    config = charger_config()
    labo_cfg = config["LABORATOIRE"]

    dossier_export = labo_cfg["dossier_export"]
    os.makedirs(dossier_export, exist_ok=True)

    anti_doublon = GestionnaireAntiDoublon(
        HISTORY_PATH, fenetre_heures=labo_cfg.get("anti_doublon_heures", 24)
    )
    session_http = requests.Session()

    seuil_demarrage = time.time() - FENETRE_RATTRAPAGE_DEMARRAGE_SEC
    etat_fichiers = {
        chemin: mtime
        for chemin, mtime in lister_pdfs_scandir(dossier_export).items()
        if mtime < seuil_demarrage
    }
    echecs_par_fichier = {}

    logger.info(
        f"Agent Pharmakode universel démarré | labo_id={labo_cfg['labo_id']} | labo_nom={labo_cfg['labo_nom']} | dossier={dossier_export}"
    )

    while True:
        try:
            actuels = lister_pdfs_scandir(dossier_export)
            for chemin, mtime in actuels.items():
                if etat_fichiers.get(chemin) != mtime:
                    cle_tentative = (chemin, mtime)
                    if echecs_par_fichier.get(cle_tentative, 0) >= MAX_RETRIES_FICHIER:
                        etat_fichiers[chemin] = mtime
                        echecs_par_fichier.pop(cle_tentative, None)
                        logger.error(f"Abandon après {MAX_RETRIES_FICHIER} échecs : {chemin}")
                        continue

                    if traiter_pdf(chemin, config, anti_doublon, session_http):
                        etat_fichiers[chemin] = mtime
                        echecs_par_fichier.pop(cle_tentative, None)
                    else:
                        echecs_par_fichier[cle_tentative] = (
                            echecs_par_fichier.get(cle_tentative, 0) + 1
                        )
        except Exception as e:
            logger.exception(f"Erreur boucle principale : {e}")

        time.sleep(1.5)
