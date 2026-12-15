#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_windows.py — Script di compilazione per Windows di Utilità Fatture AdE.
1. Compilazione standalone con PyInstaller (--onedir --windowed)
2. Generazione installer Windows tramite Inno Setup (dist/UtilitaFattureAdE_Setup_v{version}.exe)
"""

import os
import re
import sys
import shutil
import subprocess
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent


def find_iscc():
    candidates = [
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"),
        r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        r"C:\Program Files\Inno Setup 6\ISCC.exe",
        shutil.which("iscc"),
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return None


def get_app_version() -> str:
    cfg_file = ROOT / "core" / "config.py"
    if cfg_file.exists():
        m = re.search(r'APP_VERSION\s*=\s*["\']([^"\']+)["\']', cfg_file.read_text(encoding="utf-8", errors="ignore"))
        if m:
            return m.group(1).strip()
    return "1.0.0"


def build():
    version = get_app_version()
    print("=" * 65)
    print(f"  Utilità Fatture AdE v{version} - Compilazione Windows")
    print("=" * 65)

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--onedir",
        "--windowed",
        "--name", "UtilitaFattureAdE",
        "--add-data", "assets;assets",
        "--add-data", "core;core",
        "--hidden-import", "customtkinter",
        "--hidden-import", "PIL",
        "--hidden-import", "PIL.ImageTk",
        "--hidden-import", "playwright",
        "--hidden-import", "playwright.sync_api",
        "--hidden-import", "openpyxl",
        "--hidden-import", "xlrd",
        "--hidden-import", "requests",
        "--hidden-import", "urllib3",
        "--hidden-import", "cryptography",
        "--hidden-import", "dateutil.relativedelta",
        "app.py",
    ]

    ico = ROOT / "assets" / "app_icon.ico"
    if ico.exists():
        cmd.extend(["--icon", str(ico)])

    print("\n[FASE 1] Compilazione eseguibile con PyInstaller...")
    res = subprocess.run(cmd, cwd=str(ROOT))
    if res.returncode != 0:
        print(f"\n[ERRORE] Compilazione PyInstaller fallita (codice {res.returncode})")
        return False

    print("\n[OK] Compilazione PyInstaller completata in dist/UtilitaFattureAdE/")

    print("\n[FASE 2] Creazione Installer Windows con Inno Setup...")
    iscc = find_iscc()
    iss = ROOT / "installer_windows.iss"
    if iscc and iss.exists():
        res_inno = subprocess.run([iscc, str(iss)], cwd=str(ROOT))
        if res_inno.returncode == 0:
            print(f"\n[OK] INSTALLER WINDOWS GENERATO: dist/UtilitaFattureAdE_Setup_v{version}.exe")
            return True
        print(f"[!] Errore Inno Setup (codice {res_inno.returncode})")
        return False

    print("[!] Inno Setup Compiler (ISCC.exe) non trovato.")
    return False


if __name__ == "__main__":
    ok = build()
    sys.exit(0 if ok else 1)
