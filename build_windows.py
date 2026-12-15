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


def find_python_311() -> str:
    """Individua l'interprete Python 3.11 (obbligatorio per compatibilità Windows 8.1)."""
    if sys.version_info[:2] == (3, 11):
        return sys.executable

    candidates = [
        str(ROOT / ".venv311" / "Scripts" / "python.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python\Python311\python.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Python\pythoncore-3.11-64\python.exe"),
        r"C:\Python311\python.exe",
        r"C:\Program Files\Python311\python.exe",
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c

    if sys.platform == "win32" and shutil.which("py"):
        try:
            r = subprocess.run(
                ["py", "-3.11", "-c", "import sys; print(sys.executable)"],
                capture_output=True, text=True, timeout=5,
            )
            p = (r.stdout or "").strip()
            if r.returncode == 0 and p and os.path.isfile(p):
                return p
        except Exception:
            pass

    raise RuntimeError(
        "Python 3.11 non trovato su questo PC! È necessario per la compatibilità con Windows 8.1.\n"
        "Installa Python 3.11 (es. 'winget install Python.Python.3.11') e installa le dipendenze in Python 3.11."
    )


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
    py311 = find_python_311()
    version = get_app_version()
    print("=" * 65)
    print(f"  Utilità Fatture AdE v{version} - Compilazione Windows (Python 3.11)")
    print(f"  Interprete: {py311}")
    print("=" * 65)

    cmd = [
        py311, "-m", "PyInstaller",
        "--clean",
        "--noconfirm",
        "--onedir",
        "--windowed",
        "--name", "UtilitaFattureAdE",
        "--paths", str(ROOT),
        "--add-data", "assets;assets",
        "--add-data", "core;core",
        "--hidden-import", "core.config",
        "--hidden-import", "core.ade_bot",
        "--hidden-import", "core.browser_manager",
        "--hidden-import", "core.credentials_manager",
        "--hidden-import", "core.smartcard_detector",
        "--hidden-import", "core.pin_dialog_helper",
        "--hidden-import", "core.mkt_converter",
        "--hidden-import", "core.updater",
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
