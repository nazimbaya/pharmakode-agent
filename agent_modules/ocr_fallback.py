"""
Fallback OCR 100 % local pour bilans PDF scannés (conformité Loi 18-07).
Chargement paresseux (lazy) de PyMuPDF + RapidOCR ONNX Runtime :
- 0 Mo de RAM supplémentaire tant qu'aucun PDF scanné n'est rencontré.
- Fonctionne de manière fiable sous le compte Windows SYSTEM (Session 0),
  contrairement aux API WinRT Windows OCR dépendantes d'une session utilisateur.
"""

import importlib
import numpy as np

_OCR_ENGINE = None
_OCR_INIT_FAILED = False


def _get_ocr_engine(logger=None):
    global _OCR_ENGINE, _OCR_INIT_FAILED
    if _OCR_ENGINE is not None:
        return _OCR_ENGINE
    if _OCR_INIT_FAILED:
        return None

    try:
        rapidocr_mod = importlib.import_module("rapidocr_onnxruntime")
        _OCR_ENGINE = rapidocr_mod.RapidOCR()
        return _OCR_ENGINE
    except Exception as exc:
        _OCR_INIT_FAILED = True
        if logger:
            logger.warning(f"Moteur OCR local indisponible (rapidocr-onnxruntime) : {exc}")
        return None


def rendre_premiere_page_rgb(chemin_pdf: str, dpi: int = 200, logger=None):
    """Rend la première page d'un PDF en tableau numpy RGB via PyMuPDF (fitz)."""
    try:
        fitz = importlib.import_module("fitz")  # PyMuPDF
    except Exception as exc:
        if logger:
            logger.warning(f"PyMuPDF (fitz) indisponible pour le rendu OCR : {exc}")
        return None

    doc = None
    try:
        doc = fitz.open(chemin_pdf)
        if len(doc) == 0:
            return None
        page = doc[0]
        zoom = max(1.0, float(dpi) / 72.0)
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        # Copie détachée avant fermeture du document PyMuPDF
        return img.copy()
    except Exception as exc:
        if logger:
            logger.warning(f"Échec rendu image page 1 pour OCR : {exc}")
        return None
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass


def extraire_texte_ocr_page1(chemin_pdf: str, logger=None) -> str:
    """
    Exécute l'OCR local sur la première page du PDF et retourne le texte reconnu
    ligne par ligne. Retourne '' en cas d'indisponibilité ou d'erreur sans jamais planter.
    """
    engine = _get_ocr_engine(logger=logger)
    if engine is None:
        return ""

    img_rgb = rendre_premiere_page_rgb(chemin_pdf, dpi=200, logger=logger)
    if img_rgb is None:
        return ""

    try:
        result, _ = engine(img_rgb)
        if not result:
            return ""
        # Chaque item RapidOCR a la forme [box_points, text, confidence]
        # Tri vertical (Y haut-gauche) puis horizontal (X) pour préserver l'ordre de lecture
        lignes_ordonnees = sorted(
            (item for item in result if len(item) >= 2 and item[1]),
            key=lambda item: (
                item[0][0][1] if item[0] and item[0][0] else 0,
                item[0][0][0] if item[0] and item[0][0] else 0,
            ),
        )
        return "\n".join(str(item[1]).strip() for item in lignes_ordonnees if str(item[1]).strip())
    except Exception as exc:
        if logger:
            logger.warning(f"Erreur exécution OCR local sur '{chemin_pdf}' : {exc}")
        return ""
