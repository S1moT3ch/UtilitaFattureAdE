#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
rilascia_aggiornamento.py — Script unificato di build multi-piattaforma (Windows, macOS, Linux),
caricamento automatico su Google Drive (cartella 1cLsgEiqCzRiHI0QwSwCMkYBhxVcIuNvx)
e pubblicazione sul portale sctechnologies-backend per "Utilità Fatture AdE".
"""

import os
import re
import sys
import json
import time
import shutil
import tarfile
import zipfile
import argparse
import subprocess
import urllib.parse
import urllib.request
import urllib.error
from pathlib import Path

os.environ["PYTHONIOENCODING"] = "utf-8"

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent
DIST_DIR = ROOT / "dist"
BACKEND_URL = "https://sctechnologies-backend.vercel.app"
GDRIVE_FOLDER_ID = "1oxDUUKfb53cl4COKHcqbpaaLG9iU6xgG"


def log_step(title: str) -> None:
    print("\n" + "=" * 76)
    print(f"  {title}")
    print("=" * 76)


def log_info(msg: str) -> None:
    print(f"  [INFO] {msg}", flush=True)


def log_ok(msg: str) -> None:
    print(f"  [OK]   {msg}", flush=True)


def log_warn(msg: str) -> None:
    print(f"  [WARN] {msg}", flush=True)


def load_local_env() -> None:
    """Carica variabili da .env locale o fallback da InvoiceSorterPDF/.env."""
    candidates = [
        ROOT / ".env",
        Path(r"d:\SIMONE\Sites\InvoiceSorterPDF\.env"),
    ]
    for env_path in candidates:
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v


def get_gdrive_access_token(client_id: str, client_secret: str, refresh_token: str) -> str:
    data = urllib.parse.urlencode({
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }).encode("utf-8")
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=data, method="POST")
    with urllib.request.urlopen(req, timeout=20) as resp:
        res = json.loads(resp.read().decode("utf-8"))
    tok = res.get("access_token", "")
    if not tok:
        raise RuntimeError(f"Impossibile ottenere access_token Google Drive: {res}")
    return tok


def normalize_gdrive_url(file_id: str) -> str:
    return f"https://drive.google.com/uc?export=download&id={file_id}"


def get_local_version() -> str:
    cfg_file = ROOT / "core" / "config.py"
    if cfg_file.exists():
        content = cfg_file.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r'APP_VERSION\s*=\s*["\']([^"\']+)["\']', content)
        if m:
            return m.group(1).strip()
    return "1.0.0"


def set_local_version(version: str) -> None:
    cfg_file = ROOT / "core" / "config.py"
    if cfg_file.exists():
        txt = cfg_file.read_text(encoding="utf-8")
        new_txt = re.sub(r'(APP_VERSION\s*=\s*["\'])([^"\']+)(["\'])', rf'\g<1>{version}\g<3>', txt)
        cfg_file.write_text(new_txt, encoding="utf-8")

    iss_file = ROOT / "installer_windows.iss"
    if iss_file.exists():
        txt = iss_file.read_text(encoding="utf-8")
        new_txt = re.sub(r'(#define\s+MyAppVersion\s+["\'])([^"\']+)(["\'])', rf'\g<1>{version}\g<3>', txt)
        iss_file.write_text(new_txt, encoding="utf-8")
    log_ok(f"Versione sincronizzata a v{version} in core/config.py e installer_windows.iss")


def bump_patch(ver: str) -> str:
    parts = ver.split(".")
    if len(parts) >= 3 and parts[-1].isdigit():
        parts[-1] = str(int(parts[-1]) + 1)
        return ".".join(parts)
    if len(parts) == 2 and parts[-1].isdigit():
        return f"{parts[0]}.{parts[1]}.1"
    return "1.0.1"


def resolve_admin_password() -> str:
    pwd = (os.environ.get("ADMIN_PASSWORD") or "").strip()
    return pwd if pwd else "SCTechAdmin2026!"


def prompt_multiline_notes(default_ver: str) -> str:
    print("\nInserisci le note di rilascio / novità (MULTI-LINEA):")
    print("  [Scrivi le righe una alla volta e premi INVIO]")
    print("  [Premi INVIO su una riga vuota per terminare]")
    print("  [Premi subito INVIO per utilizzare le note predefinite]\n")

    lines = []
    first_line = True
    while True:
        try:
            prompt_str = "  riga 1 > " if first_line else "         > "
            line = input(prompt_str)
        except (KeyboardInterrupt, EOFError):
            print("\n")
            break
        stripped = line.strip()
        if not stripped:
            break
        lines.append(stripped)
        first_line = False

    if lines:
        return "\n".join(lines)
    return f"Release v{default_ver} di Utilità Fatture AdE."


def _copy_app_sources(dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    for fname in ("app.py", "requirements.txt"):
        src = ROOT / fname
        if src.exists():
            shutil.copy2(src, dest_dir / fname)
    for dname in ("core", "assets"):
        src_d = ROOT / dname
        if src_d.exists():
            dst_d = dest_dir / dname
            if dst_d.exists():
                shutil.rmtree(dst_d, ignore_errors=True)
            shutil.copytree(src_d, dst_d, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


def find_python_311() -> str:
    """Individua l'interprete Python 3.11 (obbligatorio per build compatibile Windows 8.1)."""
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
        "Installa Python 3.11 (es. 'winget install Python.Python.3.11')."
    )


def build_windows_installer(version: str) -> Path:
    """Compila l'installer Windows con build_windows.py (via Python 3.11) -> dist/UtilitaFattureAdE_Setup_v{version}.exe."""
    py311 = find_python_311()
    log_info(f"Avvio compilazione Installer Windows (.exe) v{version} con Python 3.11 ({py311})...")
    DIST_DIR.mkdir(parents=True, exist_ok=True)

    proc = subprocess.Popen(
        [py311, str(ROOT / "build_windows.py")],
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        print(f"      [WIN-BUILD] {line.rstrip()}", flush=True)
    proc.wait()

    setup_exe = DIST_DIR / f"UtilitaFattureAdE_Setup_v{version}.exe"
    if proc.returncode != 0 or not setup_exe.exists():
        raise RuntimeError(f"Compilazione Installer Windows fallita (codice={proc.returncode}, atteso {setup_exe.name}).")

    size_mb = setup_exe.stat().st_size / (1024 * 1024)
    log_ok(f"Installer Windows generato: {setup_exe.name} ({size_mb:.2f} MB)")
    return setup_exe


def build_macos_installer(version: str) -> Path:
    """Costruisce UtilitaFattureAdE.app + dist/UtilitaFattureAdE_v{version}_macOS.zip."""
    log_info(f"Costruzione App Bundle macOS per Utilità Fatture AdE v{version} ...")
    DIST_DIR.mkdir(parents=True, exist_ok=True)

    staging_dir = ROOT / "build" / f"macos_bundle_v{version}"
    if staging_dir.exists():
        shutil.rmtree(staging_dir, ignore_errors=True)

    app_bundle = staging_dir / "UtilitaFattureAdE.app"
    contents_dir = app_bundle / "Contents"
    macos_dir = contents_dir / "MacOS"
    res_dir = contents_dir / "Resources"
    app_src_dir = res_dir / "app"

    macos_dir.mkdir(parents=True, exist_ok=True)
    app_src_dir.mkdir(parents=True, exist_ok=True)

    info_plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>Utilità Fatture AdE</string>
    <key>CFBundleDisplayName</key>
    <string>Utilità Fatture AdE</string>
    <key>CFBundleIdentifier</key>
    <string>it.sctechnologies.utilitafattureade</string>
    <key>CFBundleVersion</key>
    <string>{version}</string>
    <key>CFBundleShortVersionString</key>
    <string>{version}</string>
    <key>CFBundleExecutable</key>
    <string>UtilitaFattureAdE</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
</dict>
</plist>
"""
    (contents_dir / "Info.plist").write_text(info_plist, encoding="utf-8")

    launcher_sh = """#!/bin/bash
DIR="$(cd "$(dirname "$0")/../Resources/app" && pwd)"
APP_SUPPORT="$HOME/Library/Application Support/UtilitaFattureAdE"
VENV_DIR="$APP_SUPPORT/venv"
mkdir -p "$APP_SUPPORT"

if [ ! -d "$VENV_DIR" ]; then
    PYTHON_BIN=$(command -v python3 || echo "/usr/bin/python3")
    "$PYTHON_BIN" -m venv "$VENV_DIR"
    "$VENV_DIR/bin/pip" install --upgrade pip >/dev/null 2>&1
    "$VENV_DIR/bin/pip" install -r "$DIR/requirements.txt"
    "$VENV_DIR/bin/playwright" install chromium >/dev/null 2>&1 || true
fi

cd "$DIR" || exit 1
exec "$VENV_DIR/bin/python" "$DIR/app.py" "$@"
"""
    launcher_path = macos_dir / "UtilitaFattureAdE"
    launcher_path.write_bytes(launcher_sh.replace("\r\n", "\n").encode("utf-8"))

    _copy_app_sources(app_src_dir)

    zip_path = DIST_DIR / f"UtilitaFattureAdE_v{version}_macOS.zip"
    if zip_path.exists():
        zip_path.unlink()

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_p in app_bundle.rglob("*"):
            if file_p.is_file():
                rel = file_p.relative_to(staging_dir).as_posix()
                zi = zipfile.ZipInfo(rel)
                zi.date_time = time.localtime(file_p.stat().st_mtime)[:6]
                zi.compress_type = zipfile.ZIP_DEFLATED
                if file_p == launcher_path or file_p.suffix == ".sh":
                    zi.external_attr = (0o100755 & 0xFFFF) << 16
                else:
                    zi.external_attr = (0o100644 & 0xFFFF) << 16
                zf.writestr(zi, file_p.read_bytes())

    size_mb = zip_path.stat().st_size / (1024 * 1024)
    log_ok(f"Pacchetto macOS generato: {zip_path.name} ({size_mb:.2f} MB)")
    return zip_path


def build_linux_installer(version: str) -> Path:
    """Costruisce dist/UtilitaFattureAdE_v{version}_Linux.tar.gz."""
    log_info(f"Costruzione Pacchetto Installer Linux (.tar.gz) per Utilità Fatture AdE v{version} ...")
    DIST_DIR.mkdir(parents=True, exist_ok=True)

    staging_dir = ROOT / "build" / f"linux_pkg_v{version}"
    if staging_dir.exists():
        shutil.rmtree(staging_dir, ignore_errors=True)

    pkg_root = staging_dir / "UtilitaFattureAdE_Linux"
    _copy_app_sources(pkg_root)

    install_sh = """#!/bin/bash
set -e
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$APP_DIR"
python3 -m venv venv
./venv/bin/pip install --upgrade pip
./venv/bin/pip install -r requirements.txt
./venv/bin/playwright install chromium || true
chmod +x run.sh
echo "Installazione completata! Avvia con ./run.sh"
"""
    (pkg_root / "install_linux.sh").write_bytes(install_sh.replace("\r\n", "\n").encode("utf-8"))

    run_sh = """#!/bin/bash
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$APP_DIR" || exit 1
exec "$APP_DIR/venv/bin/python" "$APP_DIR/app.py" "$@"
"""
    (pkg_root / "run.sh").write_bytes(run_sh.replace("\r\n", "\n").encode("utf-8"))

    tar_path = DIST_DIR / f"UtilitaFattureAdE_v{version}_Linux.tar.gz"
    if tar_path.exists():
        tar_path.unlink()

    with tarfile.open(tar_path, "w:gz") as tf:
        for file_p in pkg_root.rglob("*"):
            if file_p.is_file():
                rel = file_p.relative_to(staging_dir).as_posix()
                ti = tf.gettarinfo(str(file_p), arcname=rel)
                ti.mode = 0o755 if file_p.suffix == ".sh" else 0o644
                with open(file_p, "rb") as f:
                    tf.addfile(ti, f)

    size_mb = tar_path.stat().st_size / (1024 * 1024)
    log_ok(f"Pacchetto Linux generato: {tar_path.name} ({size_mb:.2f} MB)")
    return tar_path


def upload_installer_chunked_gdrive(file_path: Path, platform_label: str, folder_id: str, access_token: str) -> str:
    """Upload Resumable chunked (4 MB) su Google Drive API v3 con barra di progresso."""
    file_size = file_path.stat().st_size
    size_mb = file_size / (1024 * 1024)
    filename = file_path.name

    print("-" * 76)
    log_info(f"[{platform_label}] 1/3 Init Resumable Upload su Google Drive: '{filename}' ({size_mb:.2f} MB)...")

    meta = json.dumps({"name": filename, "parents": [folder_id]}).encode("utf-8")
    init_req = urllib.request.Request(
        "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&supportsAllDrives=true",
        data=meta,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": "application/octet-stream",
            "X-Upload-Content-Length": str(file_size),
        },
        method="POST",
    )
    with urllib.request.urlopen(init_req, timeout=30) as resp:
        upload_url = resp.headers.get("Location")
    if not upload_url:
        raise RuntimeError(f"Google Drive non ha restituito upload_url per {filename}")

    log_info(f"[{platform_label}] 2/3 Invio binario a Google Drive (cartella {folder_id})...")
    chunk_size = 4 * 1024 * 1024
    uploaded = 0
    start_ts = time.time()
    gdrive_meta = None

    with open(file_path, "rb") as f:
        while uploaded < file_size:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            chunk_len = len(chunk)
            end_byte = uploaded + chunk_len - 1
            put_req = urllib.request.Request(
                upload_url,
                data=chunk,
                headers={
                    "Content-Length": str(chunk_len),
                    "Content-Type": "application/octet-stream",
                    "Content-Range": f"bytes {uploaded}-{end_byte}/{file_size}",
                },
                method="PUT",
            )
            try:
                with urllib.request.urlopen(put_req, timeout=180) as put_resp:
                    body = put_resp.read().decode("utf-8", errors="replace").strip()
                    if body:
                        gdrive_meta = json.loads(body)
            except urllib.error.HTTPError as he:
                if he.code == 308:
                    pass
                else:
                    raise RuntimeError(f"Errore PUT Google Drive (HTTP {he.code}): {he.read().decode('utf-8', errors='replace')}")

            uploaded += chunk_len
            perc = min(100.0, (uploaded / file_size) * 100.0)
            elapsed = max(0.1, time.time() - start_ts)
            speed_mb = (uploaded / (1024 * 1024)) / elapsed
            print(
                f"\r      [{platform_label}] {perc:5.1f}% | {uploaded/(1024*1024):.1f}/{size_mb:.1f} MB | {speed_mb:.2f} MB/s",
                end="",
                flush=True,
            )

    print("", flush=True)
    if not gdrive_meta or not gdrive_meta.get("id"):
        raise RuntimeError(f"Upload completato ma ID Google Drive mancante per {filename}.")

    file_id = gdrive_meta["id"]
    log_info(f"[{platform_label}] 3/3 Impostazione permessi pubblici (file_id={file_id})...")
    perm_req = urllib.request.Request(
        f"https://www.googleapis.com/drive/v3/files/{file_id}/permissions?supportsAllDrives=true",
        data=json.dumps({"role": "reader", "type": "anyone"}).encode("utf-8"),
        headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(perm_req, timeout=20):
        pass

    direct_url = normalize_gdrive_url(file_id)
    log_ok(f"[{platform_label}] Pubblicato: {direct_url}")
    return direct_url


def publish_to_backend(version: str, notes: str, win_url: str, mac_url: str, lin_url: str, admin_pwd: str, mandatory: bool) -> None:
    payload = json.dumps({
        "admin_password": admin_pwd,
        "version": version,
        "release_notes": notes,
        "windows_url": win_url,
        "macos_url": mac_url,
        "linux_url": lin_url,
        "is_mandatory": bool(mandatory),
    }).encode("utf-8")

    req = urllib.request.Request(
        f"{BACKEND_URL}/api/fatture-ade/updates/publish",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        res = json.loads(resp.read().decode("utf-8"))
    if not res.get("success"):
        raise RuntimeError(f"Pubblicazione su backend fallita: {res}")
    log_ok(f"Release v{version} pubblicata su {BACKEND_URL}!")


def main() -> None:
    load_local_env()

    parser = argparse.ArgumentParser(description="Build locale Win/Mac/Linux + Upload Google Drive + Pubblicazione Utilità Fatture AdE.")
    parser.add_argument("--version", default="", help="Versione release (es. 1.0.0)")
    parser.add_argument("--notes", default="", help="Note di rilascio")
    parser.add_argument("--mandatory", action="store_true", help="Aggiornamento obbligatorio")
    parser.add_argument("--skip-upload", action="store_true", help="Genera solo i pacchetti senza caricare su Google Drive")
    parser.add_argument("--skip-git", action="store_true", help="Non eseguire commit/tag/push Git")
    parser.add_argument("--no-prompt", action="store_true", help="Modalità non interattiva")
    args = parser.parse_args()

    curr_ver = get_local_version()
    suggested = bump_patch(curr_ver)

    log_step("RILASCIO MULTI-PIATTAFORMA — UTILITÀ FATTURE ADE")
    log_info(f"Versione attuale nei sorgenti: v{curr_ver}")

    if args.version:
        target_ver = args.version.strip().lstrip("v")
    elif args.no_prompt:
        target_ver = curr_ver
    else:
        inp = input(f"  Inserisci nuova versione [INVIO per v{suggested}, oppure '=' per tenere v{curr_ver}]: ").strip()
        if inp == "=":
            target_ver = curr_ver
        else:
            target_ver = inp.lstrip("v") if inp else suggested

    if args.notes:
        notes = args.notes.strip()
    elif args.no_prompt:
        notes = f"Release v{target_ver} di Utilità Fatture AdE."
    else:
        notes = prompt_multiline_notes(target_ver)

    log_step(f"1. SINCRONIZZAZIONE VERSIONE v{target_ver}")
    set_local_version(target_ver)

    log_step("2. COMPILAZIONE PACCHETTI WINDOWS / MACOS / LINUX")
    win_pkg = build_windows_installer(target_ver)
    mac_pkg = build_macos_installer(target_ver)
    lin_pkg = build_linux_installer(target_ver)

    if args.skip_upload:
        log_ok("Build completate (--skip-upload attivo). Nessun upload eseguito.")
        return

    log_step("3. UPLOAD SU GOOGLE DRIVE (Resumable Chunked)")
    cid = os.environ.get("GOOGLE_DRIVE_CLIENT_ID", "").strip()
    csec = os.environ.get("GOOGLE_DRIVE_CLIENT_SECRET", "").strip()
    rtok = os.environ.get("GOOGLE_DRIVE_REFRESH_TOKEN", "").strip()
    if not (cid and csec and rtok):
        raise RuntimeError("Credenziali Google Drive OAuth2 mancanti (GOOGLE_DRIVE_CLIENT_ID/SECRET/REFRESH_TOKEN).")

    access_token = get_gdrive_access_token(cid, csec, rtok)
    win_url = upload_installer_chunked_gdrive(win_pkg, "WINDOWS .EXE", GDRIVE_FOLDER_ID, access_token)
    mac_url = upload_installer_chunked_gdrive(mac_pkg, "MACOS .ZIP", GDRIVE_FOLDER_ID, access_token)
    lin_url = upload_installer_chunked_gdrive(lin_pkg, "LINUX .TAR.GZ", GDRIVE_FOLDER_ID, access_token)

    log_step("4. PUBBLICAZIONE SU SCTECHNOLOGIES BACKEND")
    admin_pwd = resolve_admin_password()
    publish_to_backend(target_ver, notes, win_url, mac_url, lin_url, admin_pwd, args.mandatory)

    if not args.skip_git and (ROOT / ".git").exists():
        log_step("5. GIT COMMIT, TAG E PUSH")
        subprocess.run(["git", "add", "-A"], cwd=str(ROOT))
        subprocess.run(["git", "commit", "-m", f"chore(release): v{target_ver}"], cwd=str(ROOT))
        subprocess.run(["git", "tag", "-f", "-a", f"v{target_ver}", "-m", notes], cwd=str(ROOT))
        subprocess.run(["git", "push", "origin", "HEAD"], cwd=str(ROOT))
        subprocess.run(["git", "push", "origin", f"v{target_ver}", "--force"], cwd=str(ROOT))

    log_ok(f"RILASCIO v{target_ver} COMPLETATO!")


if __name__ == "__main__":
    main()
