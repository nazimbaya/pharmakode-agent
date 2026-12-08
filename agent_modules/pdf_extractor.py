import io
import os
import re
import time

from agent_modules.config_store import build_config_defaults, sauvegarder_config
from agent_modules.ocr_fallback import extraire_texte_ocr_page1, rendre_premiere_page_rgb

MIN_CHARS_TEXTE_PDF = 30

# Expressions régulières pré-compilées (bornes numériques strictes anti-faux positifs)
MOTIF_MOBILE_DZ = re.compile(
    r"(?<!\d)(?:\+213\s*(?:\(0\)\s*|0\s*)?|00213\s*(?:\(0\)\s*|0\s*)?|\(0\)\s*|0\s*)([567](?:[\s./-]?\d){8})(?!\d)"
)
MOTS_CLES_PATIENT = re.compile(
    r"\b(?:Patient|Patiente|Nom|Tél|Tel|Téléphone|Telephone|Mobile|Mob|GSM|Portable|Contact|M\.|Mme|Mlle|Enfant)\b",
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

DEFAULT_SIL_REGEX = build_config_defaults(".")["EXTRACTION_SIL"]

_QR_DETECTOR = None


def _get_qr_detector():
    global _QR_DETECTOR
    if _QR_DETECTOR is None:
        import cv2

        _QR_DETECTOR = cv2.QRCodeDetector()
    return _QR_DETECTOR


def attendre_stabilite_pdf(
    chemin_pdf: str,
    max_attente: float = 15.0,
    intervalle: float = 0.4,
    logger=None,
) -> bool:
    """
    Attend que le SIL ait terminé d'écrire le fichier PDF :
    - Taille > 0 stable sur 2 intervalles consécutifs
    - En-tête '%PDF' valide
    - Marqueur de fin '%%EOF' présent dans les derniers octets (ou taille stable prolongée)
    Compatible avec les partages réseau UNC en lecture seule.
    """
    debut = time.time()
    taille_precedente = -1
    stabilite_consecutive = 0

    while (time.time() - debut) < max_attente:
        try:
            if not os.path.exists(chemin_pdf):
                taille_precedente = -1
                stabilite_consecutive = 0
                time.sleep(intervalle)
                continue

            taille_actuelle = os.path.getsize(chemin_pdf)
            if taille_actuelle > 0 and taille_actuelle == taille_precedente:
                stabilite_consecutive += 1
            else:
                stabilite_consecutive = 0
                taille_precedente = taille_actuelle

            if stabilite_consecutive >= 2:
                with open(chemin_pdf, "rb") as f:
                    header = f.read(5)
                    if not header.startswith(b"%PDF"):
                        stabilite_consecutive = 0
                    else:
                        f.seek(max(0, taille_actuelle - 4096))
                        tail = f.read(4096)
                        if b"%%EOF" in tail or stabilite_consecutive >= 6:
                            return True
        except (OSError, PermissionError):
            taille_precedente = -1
            stabilite_consecutive = 0

        time.sleep(intervalle)

    if logger:
        logger.warning(f"Délai dépassé (fichier verrouillé, incomplet ou vide) : {chemin_pdf}")
    return False


def normaliser_mobile_dz(brut: str) -> str | None:
    """Convertit n'importe quel mobile algérien (05/06/07, +213, 00213, +213 (0)) vers 213XXXXXXXXX."""
    chiffres = re.sub(r"\D", "", str(brut or ""))
    if not chiffres:
        return None

    if chiffres.startswith("00213"):
        chiffres = chiffres[5:]
    elif chiffres.startswith("213"):
        chiffres = chiffres[3:]

    if chiffres.startswith("0") and len(chiffres) == 10:
        chiffres = chiffres[1:]

    if len(chiffres) == 9 and chiffres[0] in ("5", "6", "7"):
        return f"213{chiffres}"
    return None


def detecter_nom_labo_pdf(texte_page1: str) -> str | None:
    """Détecte automatiquement le nom du laboratoire dans l'en-tête du PDF si labo_nom=AUTO."""
    lignes = [l.strip() for l in (texte_page1 or "").splitlines() if l.strip()]
    for ligne in lignes[:12]:
        if MOTIF_ENTETE_LABO.search(ligne) and len(ligne) <= 90:
            nom_propre = MOTIF_NETTOYAGE_LABO.split(ligne)[0].strip(" -|•")
            if len(nom_propre) >= 6:
                return nom_propre
    return None


def extraire_telephone_patient(texte_complet: str, tels_ignores_set: set[str] | None = None) -> str | None:
    """Extrait le mobile du patient en privilégiant les lignes contextualisées et en ignorant les numéros du labo."""
    tels_ignores = tels_ignores_set or set()
    lignes = [l.strip() for l in (texte_complet or "").splitlines() if l.strip()]

    for ligne in lignes:
        if MOTS_CLES_PATIENT.search(ligne):
            for match in MOTIF_MOBILE_DZ.finditer(ligne):
                num = normaliser_mobile_dz(match.group(0))
                if num and num not in tels_ignores:
                    return num

    zone_corps = "\n".join(lignes[:-3]) if len(lignes) > 6 else (texte_complet or "")
    for match in MOTIF_MOBILE_DZ.finditer(zone_corps):
        num = normaliser_mobile_dz(match.group(0))
        if num and num not in tels_ignores:
            return num

    return None


def extraire_dossier_ref(
    texte_complet: str,
    chemin_pdf: str = "",
    regex_dossier: str | None = None,
) -> str:
    """Extrait la référence du dossier biologique via regex configurable, avec repli sur le nom du fichier."""
    motif = regex_dossier or DEFAULT_SIL_REGEX["regex_dossier"]
    match_dos = re.search(motif, texte_complet or "", re.IGNORECASE)
    if match_dos:
        candidat = match_dos.group(1).strip(" .,:;-")
        if candidat:
            return candidat

    if chemin_pdf:
        nom_fichier_propre = re.sub(
            r"[^A-Za-z0-9_-]", "", os.path.splitext(os.path.basename(chemin_pdf))[0]
        )
        if nom_fichier_propre:
            return nom_fichier_propre
    return "BILAN"


def extraire_prenom_patient(texte_complet: str, regex_patient: str | None = None) -> str:
    """Extrait le prénom du patient (gère NOM Prénom, NOM PRENOM et civilités des SIL algériens)."""
    civilites = {"m", "mr", "mme", "mlle", "dr", "pr", "enfant", "enf", "patient", "patiente"}
    motif = regex_patient or DEFAULT_SIL_REGEX["regex_patient"]

    match_pat = re.search(motif, texte_complet or "", re.IGNORECASE)
    if not match_pat:
        match_pat = re.search(
            r"(?:^|\n)\s*(?:M\.|Mme|Mlle|Enfant)\s+([A-Za-z\xC0-\xFF.'-]+(?:[^\S\r\n]+[A-Za-z\xC0-\xFF.'-]+)*)",
            texte_complet or "",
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


def _decoder_qr_array_rgb(img_rgb) -> str | None:
    """Décode un QR code contenant une URL depuis un tableau numpy RGB."""
    import cv2

    detector = _get_qr_detector()
    img_bgr = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2BGR)
    img_padded = cv2.copyMakeBorder(
        img_bgr, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=(255, 255, 255)
    )
    data, _, _ = detector.detectAndDecode(img_padded)
    if data and data.strip().lower().startswith(("http://", "https://")):
        return data.strip()
    return None


def decoder_qr_depuis_pages(pages) -> str | None:
    """Recherche un QR Code contenant une URL sur les images embarquées (sans fuite de descripteurs PIL)."""
    import numpy as np
    from PIL import Image

    for page in pages:
        for img_file in getattr(page, "images", []):
            try:
                with Image.open(io.BytesIO(img_file.data)) as pil_img:
                    w, h = pil_img.size
                    if w < 60 or h < 60 or max(w, h) / max(1, min(w, h)) > 2.0:
                        continue
                    img_rgb = np.array(pil_img.convert("RGB"))

                url = _decoder_qr_array_rgb(img_rgb)
                if url:
                    return url
            except Exception:
                continue
    return None


def _texte_est_insuffisant(texte: str) -> bool:
    """Détermine si le texte extrait nativement d'un PDF est vide ou insuffisant (bilan scanné)."""
    alnum = re.sub(r"[^A-Za-z0-9\xC0-\xFF]", "", texte or "")
    return len(alnum) < MIN_CHARS_TEXTE_PDF


def analyser_pdf_local(
    chemin_pdf: str,
    config,
    config_path: str | None = None,
    logger=None,
    ocr_fn=None,
) -> tuple[str | None, str, str, str]:
    """
    Extrait localement (téléphone, prénom, dossier_ref, url_portail) sans jamais envoyer le PDF.
    Déclenche automatiquement le fallback OCR local si le PDF est scanné (texte vide/insuffisant).
    """
    from pypdf import PdfReader

    labo_cfg = config["LABORATOIRE"]
    sil_cfg = config["EXTRACTION_SIL"]

    texte_pages = []
    qr_url = None
    with open(chemin_pdf, "rb") as f:
        reader = PdfReader(f)
        texte_pages = [page.extract_text() or "" for page in reader.pages]
        texte_complet = "\n".join(texte_pages)

        ocr_utilise = False
        if _texte_est_insuffisant(texte_complet):
            moteur_ocr = ocr_fn if ocr_fn is not None else extraire_texte_ocr_page1
            if logger:
                logger.info(
                    f"Texte PDF insuffisant ({len(texte_complet.strip())} car.) — "
                    f"déclenchement OCR local : {os.path.basename(chemin_pdf)}"
                )
            texte_ocr = moteur_ocr(chemin_pdf, logger=logger) or ""
            if texte_ocr:
                ocr_utilise = True
                texte_complet = f"{texte_complet}\n{texte_ocr}".strip()
                if not texte_pages or _texte_est_insuffisant(texte_pages[0]):
                    texte_pages = [texte_ocr]

        if labo_cfg.get("labo_nom", "").strip().upper() == "AUTO" and texte_pages:
            nom_detecte = detecter_nom_labo_pdf(texte_pages[0])
            if nom_detecte:
                labo_cfg["labo_nom"] = nom_detecte
                if config_path:
                    sauvegarder_config(config, config_path, logger=logger)
                if logger:
                    logger.info(f"Nom du laboratoire détecté automatiquement : {nom_detecte}")

        bruts_ignores = [
            x.strip() for x in labo_cfg.get("tels_labo_ignorer", "").split(",") if x.strip()
        ]
        tels_ignores = {n for n in (normaliser_mobile_dz(x) for x in bruts_ignores) if n}

        tel = extraire_telephone_patient(texte_complet, tels_ignores)
        if not tel:
            return None, "Patient", "BILAN", ""

        regex_dos = sil_cfg.get("regex_dossier", DEFAULT_SIL_REGEX["regex_dossier"])
        dossier_ref = extraire_dossier_ref(texte_complet, chemin_pdf=chemin_pdf, regex_dossier=regex_dos)

        regex_pat = sil_cfg.get("regex_patient", DEFAULT_SIL_REGEX["regex_patient"])
        prenom = extraire_prenom_patient(texte_complet, regex_patient=regex_pat)

        url_portail = ""
        for match_url in MOTIF_URL.finditer(texte_complet):
            candidat = match_url.group(1).rstrip(".,;")
            if not any(dom in candidat.lower() for dom in DOMAINES_URL_IGNORES):
                url_portail = candidat
                break

        if not url_portail:
            qr_url = decoder_qr_depuis_pages(reader.pages)
            url_portail = qr_url or ""

        if not url_portail and ocr_utilise:
            try:
                img_p1 = rendre_premiere_page_rgb(chemin_pdf, dpi=180, logger=logger)
                if img_p1 is not None:
                    url_portail = _decoder_qr_array_rgb(img_p1) or ""
            except Exception:
                pass

    url_defaut = labo_cfg.get("url_portail_defaut", "").strip()
    if not url_portail and url_defaut:
        url_portail = f"{url_defaut.rstrip('/')}/r/{dossier_ref}"

    if not url_portail:
        url_portail = "Disponible à l'accueil du laboratoire"

    return tel, prenom, dossier_ref, url_portail
