from __future__ import annotations

import hashlib
import hmac
import os
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlparse
import requests

from agent_modules import AGENT_VERSION

DEFAULT_UPDATE_MANIFEST_URL = "https://pharmakode.dz/agent/version.json"
UPDATE_CHECK_INTERVAL_SEC = 24 * 3600   # 1 vérification par 24 heures
UPDATE_INITIAL_DELAY_SEC = 30 * 60      # 30 min après démarrage (laisse le boot stabiliser)
MAX_INSTALLER_BYTES = 350 * 1024 * 1024  # Plafond sécurité 350 Mo

_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)(?:\.(\d+))?$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def parse_semver(raw: str) -> tuple[int, int, int] | None:
    """Parse une version SemVer simple (ex: '1.2.0', 'v1.3.2')."""
    m = _SEMVER_RE.match(str(raw or "").strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def est_version_plus_recente(remote_version: str, current_version: str) -> bool:
    rem = parse_semver(remote_version)
    cur = parse_semver(current_version)
    if rem is None or cur is None:
        return False
    return rem > cur


def est_url_https_valide(url: str) -> bool:
    s = str(url or "").strip()
    if not s or any(ch.isspace() for ch in s):
        return False
    parsed = urlparse(s)
    return parsed.scheme.lower() == "https" and bool(parsed.netloc)


def est_sha256_valide(value: str) -> bool:
    return bool(_SHA256_RE.match(str(value or "").strip()))


def verifier_manifeste(manifest: dict, current_version: str = AGENT_VERSION) -> tuple[str, dict | None]:
    """
    Valide un manifeste JSON de mise à jour.
    Retourne (statut, infos_nettoyees) avec statut dans :
      'UPDATE_AVAILABLE', 'UP_TO_DATE', 'INVALID_MANIFEST'.
    """
    if not isinstance(manifest, dict):
        return "INVALID_MANIFEST", None

    remote_ver = str(manifest.get("version") or "").strip()
    url = str(manifest.get("url") or "").strip()
    sha256 = str(manifest.get("sha256") or "").strip().lower()
    min_ver = str(manifest.get("min_version") or "").strip()

    if parse_semver(remote_ver) is None:
        return "INVALID_MANIFEST", None

    if not est_version_plus_recente(remote_ver, current_version):
        return "UP_TO_DATE", None

    if min_ver:
        cur_tuple = parse_semver(current_version)
        min_tuple = parse_semver(min_ver)
        if cur_tuple is not None and min_tuple is not None and cur_tuple < min_tuple:
            return "UP_TO_DATE", None

    if not est_url_https_valide(url) or not est_sha256_valide(sha256):
        return "INVALID_MANIFEST", None

    return "UPDATE_AVAILABLE", {
        "version": remote_ver.lstrip("vV"),
        "url": url,
        "sha256": sha256,
        "notes": str(manifest.get("notes") or "").strip()[:240],
    }


def telecharger_et_verifier_installateur(
    session,
    url: str,
    expected_sha256: str,
    version: str,
    dest_dir: str | None = None,
    max_bytes: int = MAX_INSTALLER_BYTES,
    logger=None,
) -> tuple[str, str | None]:
    """
    Télécharge l'installateur en streaming HTTPS tout en vérifiant son empreinte SHA-256.
    Retourne ('OK', chemin_exe), ('HASH_MISMATCH', None) ou ('DOWNLOAD_FAILED', None).
    """
    if not est_url_https_valide(url) or not est_sha256_valide(expected_sha256):
        return "DOWNLOAD_FAILED", None

    dossier = dest_dir or os.path.join(tempfile.gettempdir(), "PharmakodeUpdate")
    os.makedirs(dossier, exist_ok=True)

    safe_ver = re.sub(r"[^0-9A-Za-z._-]", "_", str(version))
    final_path = os.path.join(dossier, f"Setup_Pharmakode_{safe_ver}.exe")
    part_path = f"{final_path}.part"

    hasher = hashlib.sha256()
    total = 0

    try:
        with session.get(url, stream=True, timeout=(10, 60)) as resp:
            if not (200 <= resp.status_code < 300):
                if logger:
                    logger.warning(f"Auto-update : échec téléchargement HTTP {resp.status_code}")
                return "DOWNLOAD_FAILED", None

            with open(part_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        if logger:
                            logger.error("Auto-update : taille de l'installateur supérieure au plafond autorisé.")
                        raise ValueError("Installer exceeds max_bytes")
                    hasher.update(chunk)
                    f.write(chunk)
    except Exception as exc:
        if os.path.exists(part_path):
            try:
                os.remove(part_path)
            except OSError:
                pass
        if logger:
            logger.warning(f"Auto-update : erreur téléchargement ({exc})")
        return "DOWNLOAD_FAILED", None

    computed = hasher.hexdigest().lower()
    if not hmac.compare_digest(computed, expected_sha256.strip().lower()):
        try:
            os.remove(part_path)
        except OSError:
            pass
        if logger:
            logger.error(
                f"Auto-update BLOQUÉ : empreinte SHA-256 invalide (attendu={expected_sha256[:12]}..., reçu={computed[:12]}...)"
            )
        return "HASH_MISMATCH", None

    os.replace(part_path, final_path)
    return "OK", final_path


def lancer_mise_a_jour_silencieuse(installer_path: str, popen_fn=None, logger=None) -> bool:
    """
    Lance Setup_Pharmakode.exe en mode silencieux détaché sous Windows SYSTEM.
    Inno Setup ferme l'agent en cours, met à jour C:\\Pharmakode en préservant config.ini,
    puis redémarre automatiquement la tâche planifiée PharmakodeAgent.
    """
    if not installer_path or not os.path.exists(installer_path):
        return False

    if os.name != "nt" and popen_fn is None:
        return False

    cmd = [
        installer_path,
        "/VERYSILENT",
        "/SUPPRESSMSGBOXES",
        "/NORESTART",
        "/CLOSEAPPLICATIONS",
        "/FORCECLOSEAPPLICATIONS",
    ]

    kwargs = {"close_fds": True}
    if os.name == "nt":
        flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
        kwargs["creationflags"] = flags

    launcher = popen_fn if popen_fn is not None else subprocess.Popen
    try:
        launcher(cmd, **kwargs)
        if logger:
            logger.info(f"Auto-update : installateur silencieux lancé ({os.path.basename(installer_path)}).")
        return True
    except Exception as exc:
        if logger:
            logger.error(f"Auto-update : échec lancement installateur ({exc})")
        return False


def verifier_et_appliquer_mise_a_jour(
    session,
    manifest_url: str,
    current_version: str = AGENT_VERSION,
    auto_update_enabled: bool = True,
    frozen_only: bool = True,
    is_frozen: bool | None = None,
    temp_dir: str | None = None,
    popen_fn=None,
    logger=None,
) -> str:
    """
    Cycle complet d'auto-mise à jour sécurisée :
      1. Vérifie que l'auto-update est activé et en mode exécutable compilé.
      2. Télécharge version.json en HTTPS.
      3. Compare SemVer et valide URL HTTPS + SHA-256 (64 hex).
      4. Télécharge Setup_Pharmakode.exe et contrôle le SHA-256.
      5. Lance l'installateur Inno Setup en mode /VERYSILENT détaché.
    """
    if not auto_update_enabled:
        return "DISABLED"

    frozen = getattr(sys, "frozen", False) if is_frozen is None else bool(is_frozen)
    if frozen_only and not frozen:
        return "NOT_FROZEN"

    if not est_url_https_valide(manifest_url):
        return "INVALID_MANIFEST"

    try:
        resp = session.get(manifest_url, timeout=(5, 10))
        if not (200 <= resp.status_code < 300):
            return "NETWORK_ERROR"
        manifest = resp.json()
    except (requests.RequestException, ValueError):
        return "NETWORK_ERROR"

    statut_m, infos = verifier_manifeste(manifest, current_version=current_version)
    if statut_m != "UPDATE_AVAILABLE" or not infos:
        return statut_m

    if logger:
        logger.info(
            f"Auto-update : nouvelle version détectée v{infos['version']} (actuelle v{current_version}). "
            "Téléchargement et vérification SHA-256…"
        )

    dl_statut, exe_path = telecharger_et_verifier_installateur(
        session=session,
        url=infos["url"],
        expected_sha256=infos["sha256"],
        version=infos["version"],
        dest_dir=temp_dir,
        logger=logger,
    )
    if dl_statut != "OK" or not exe_path:
        return dl_statut

    launched = lancer_mise_a_jour_silencieuse(exe_path, popen_fn=popen_fn, logger=logger)
    return "UPDATE_LAUNCHED" if launched else "LAUNCH_FAILED"
