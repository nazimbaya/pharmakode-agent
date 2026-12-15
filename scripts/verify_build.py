"""
Vérification qualité pré-build (CI GitHub Actions — Pharmakode Agent).
Bloque automatiquement la compilation de Setup_Pharmakode.exe en cas d'erreur Python,
de bug Tkinter (tuple padx/pady ou taille de police float), d'erreur manifest Chrome MV3
ou de régression sur le cache SQLite / pont local / diagnostic.
"""
from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import json
import os
import py_compile
import re
import sys
import tempfile

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if AGENT_DIR not in sys.path:
    sys.path.insert(0, AGENT_DIR)


def check_python_syntax() -> None:
    targets = [os.path.join(AGENT_DIR, "agent_pharmakode.py")]
    modules_dir = os.path.join(AGENT_DIR, "agent_modules")
    for name in sorted(os.listdir(modules_dir)):
        if name.endswith(".py"):
            targets.append(os.path.join(modules_dir, name))
    for path in targets:
        py_compile.compile(path, doraise=True)
    print(f"[OK] Syntaxe Python validée ({len(targets)} fichiers)")


def check_tkinter_ast() -> None:
    diag_path = os.path.join(AGENT_DIR, "agent_modules", "diagnostic.py")
    with open(diag_path, "r", encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=diag_path)

    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("Frame", "Label", "Button", "Entry", "Canvas")
        ):
            for kw in node.keywords:
                if kw.arg in ("padx", "pady") and isinstance(kw.value, ast.Tuple):
                    raise AssertionError(
                        f"Tuple {kw.arg} interdit dans tk.{node.func.attr}() ligne {node.lineno}"
                    )
                if kw.arg == "font" and isinstance(kw.value, ast.Tuple):
                    for elt in kw.value.elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, float):
                            raise AssertionError(
                                f"Taille de police float interdite dans tk.{node.func.attr}() ligne {node.lineno}"
                            )
    print("[OK] Contrôle AST Tkinter validé (zéro TclError)")


def check_chrome_extension_manifest() -> None:
    ext_dir = os.path.join(AGENT_DIR, "chrome-extension")
    manifest_path = os.path.join(ext_dir, "manifest.json")
    assert os.path.exists(manifest_path), "chrome-extension/manifest.json introuvable"
    with open(manifest_path, "r", encoding="utf-8") as f:
        m = json.load(f)
    assert m.get("manifest_version") == 3, "Manifest V3 requis"
    for perm in m.get("host_permissions", []) + m.get("optional_host_permissions", []):
        assert not re.search(r":\d+/", perm), f"Port interdit dans match pattern Chrome MV3 : {perm}"
    for rel in (
        "background.js",
        "content.js",
        "popup.html",
        "popup.js",
        "adapters/base.js",
        "adapters/elis.js",
        "adapters/remote_sil.js",
        "adapters/generic.js",
    ):
        assert os.path.exists(os.path.join(ext_dir, rel)), f"Fichier extension manquant : {rel}"
    print("[OK] Extension Chrome Manifest V3 validée")


def check_runtime_smoke() -> None:
    import agent_pharmakode
    from agent_modules.contacts_cache import ContactsCache, normaliser_telephone_e164_dz
    from agent_modules.diagnostic import basculer_mode_multi_pc
    from agent_modules.local_bridge import LocalBridgeServer

    assert normaliser_telephone_e164_dz("05 55 12 34 56") == "+213555123456"
    assert normaliser_telephone_e164_dz("021 55 44 33") is None
    assert agent_pharmakode.pdf_pret_apres_tampon(100.0, 60, now_ts=159.0) is False
    assert agent_pharmakode.pdf_pret_apres_tampon(100.0, 60, now_ts=160.0) is True

    with tempfile.TemporaryDirectory() as tmp:
        db = os.path.join(tmp, "cache.db")
        cache = ContactsCache(db)
        try:
            now = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
            cache.upsert_contact("06 61 11 22 33", nip="NIP1", idp="IDP1", nom="Test", prenom="Ali", now_iso=(now - timedelta(days=100)).isoformat())
            cache.upsert_contact("07 70 44 55 66", nip="NIP2", idp="IDP2", nom="Test", prenom="Sara", now_iso=now.isoformat())
            res_purge = cache.purger_donnees_expirees(90, 30, now_utc=now)
            assert res_purge["contacts_purges"] == 1
            assert cache.count_contacts() == 1

            bridge = LocalBridgeServer(cache=cache, local_key="phk_loc_ci_test")
            st_401, _, _ = bridge.handle_request("GET", "/local/health", {})
            assert st_401 == 401
            st_200, _, payload = bridge.handle_request("GET", "/local/health", {"X-Pharmakode-Local-Key": "phk_loc_ci_test"})
            assert st_200 == 200 and payload["status"] == "ok"
        finally:
            cache.close()

        cfg_path = os.path.join(tmp, "config.ini")
        ok, _, _ = basculer_mode_multi_pc(cfg_path, tmp, activer=True, cmd_runner=lambda _args: (0, "OK"))
        assert ok is True

    print("[OK] Tests de fumée runtime validés (cache, purge Loi 18-07, pont local, tampon, Multi-PC)")


def main() -> int:
    check_python_syntax()
    check_tkinter_ast()
    check_chrome_extension_manifest()
    check_runtime_smoke()
    print("=== TOUTES LES VÉRIFICATIONS PRÉ-BUILD SONT PASSÉES ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
