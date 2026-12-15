#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
core/updater.py — Verifica automatica degli aggiornamenti di Utilità Fatture AdE
su sctechnologies-backend e download/avvio dell'installer (inclusi aggiornamenti obbligatori).
"""

import os
import re
import sys
import tempfile
import subprocess
from pathlib import Path
from typing import Callable, Dict, Tuple, Optional

import requests

from core.config import APP_VERSION

BACKEND_URL = "https://sctechnologies-backend.vercel.app"


def parse_version(ver_str: str) -> Tuple[int, int, int, int]:
    if not ver_str:
        return (0, 0, 0, 0)
    cleaned = re.sub(r"[^0-9.]", "", str(ver_str).strip())
    parts = [int(p) for p in cleaned.split(".") if p.isdigit()]
    while len(parts) < 4:
        parts.append(0)
    return tuple(parts[:4])


def get_platform_name() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def check_for_updates(applied_version: str = "") -> Tuple[bool, Dict]:
    """
    Interroga sctechnologies-backend per verificare la presenza di una nuova release.
    Restituisce (has_update, info_dict).
    """
    effective_current = max(parse_version(APP_VERSION), parse_version(applied_version))
    endpoint = f"{BACKEND_URL}/api/fatture-ade/updates/check"
    params = {
        "current_version": APP_VERSION,
        "platform": get_platform_name(),
    }
    try:
        resp = requests.get(endpoint, params=params, timeout=6)
        if resp.status_code == 200:
            data = resp.json()
            if data.get("has_update"):
                latest_ver = str(data.get("latest_version") or "").strip()
                if parse_version(latest_ver) > effective_current and data.get("download_url"):
                    return True, data
    except Exception:
        pass
    return False, {}


def _resolve_gdrive_confirm_response(session: requests.Session, url: str) -> requests.Response:
    """Gestisce l'eventuale pagina di conferma virus-scan di Google Drive per file grandi."""
    resp = session.get(url, stream=True, timeout=30, allow_redirects=True)
    resp.raise_for_status()
    ctype = (resp.headers.get("content-type") or "").lower()
    if "text/html" in ctype:
        html = resp.text
        resp.close()
        m_id = re.search(r'name="id"\s+value="([^"]+)"', html) or re.search(r'[?&]id=([a-zA-Z0-9_-]+)', url)
        m_conf = re.search(r'name="confirm"\s+value="([^"]+)"', html)
        m_uuid = re.search(r'name="uuid"\s+value="([^"]+)"', html)
        if m_id:
            dl_params = {"id": m_id.group(1), "export": "download", "confirm": m_conf.group(1) if m_conf else "t"}
            if m_uuid:
                dl_params["uuid"] = m_uuid.group(1)
            resp = session.get(
                "https://drive.usercontent.google.com/download",
                params=dl_params,
                stream=True,
                timeout=30,
                allow_redirects=True,
            )
            resp.raise_for_status()
    return resp


def download_installer(
    download_url: str,
    version_str: str,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Path:
    """Scarica l'installer nella cartella TEMP e restituisce il percorso locale."""
    plat = get_platform_name()
    if plat == "windows":
        fname = f"UtilitaFattureAdE_Setup_v{version_str}.exe"
    elif plat == "macos":
        fname = f"UtilitaFattureAdE_v{version_str}_macOS.zip"
    else:
        fname = f"UtilitaFattureAdE_v{version_str}_Linux.tar.gz"

    target_path = Path(tempfile.gettempdir()) / fname
    sess = requests.Session()
    try:
        with _resolve_gdrive_confirm_response(sess, download_url) as r:
            total_bytes = int(r.headers.get("content-length", 0) or 0)
            downloaded = 0
            with open(target_path, "wb") as f:
                for chunk in r.iter_content(chunk_size=65536):
                    if cancel_check and cancel_check():
                        raise InterruptedError("Download annullato dall'utente.")
                    if chunk:
                        f.write(chunk)
                        downloaded += len(chunk)
                        if progress_cb:
                            mb_down = downloaded / (1024 * 1024)
                            if total_bytes > 0:
                                pct = min(1.0, downloaded / total_bytes)
                                mb_tot = total_bytes / (1024 * 1024)
                                progress_cb(pct, f"{mb_down:.1f} MB / {mb_tot:.1f} MB ({pct * 100:.0f}%)")
                            else:
                                progress_cb(0.5, f"{mb_down:.1f} MB scaricati...")
    except Exception:
        if target_path.exists():
            try:
                target_path.unlink()
            except Exception:
                pass
        raise
    finally:
        sess.close()

    return target_path


def launch_installer(installer_path: Path) -> None:
    """Avvia l'installer scaricato in base al sistema operativo."""
    if sys.platform == "win32":
        subprocess.Popen([str(installer_path)], shell=False)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(installer_path)])
    else:
        subprocess.Popen(["xdg-open", str(installer_path.parent)])
