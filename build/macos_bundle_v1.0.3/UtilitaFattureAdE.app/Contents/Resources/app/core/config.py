import os
import json
import sys
import shutil
from pathlib import Path
from typing import Optional

APP_NAME = "Utilità Fatture AdE"
APP_VERSION = "1.0.3"


def _is_file_writable(file_path: Path) -> bool:
    """
    Verifica realmente se un file (o la sua cartella padre) è scrivibile dall'utente corrente.
    """
    try:
        if file_path.exists():
            with open(file_path, "a", encoding="utf-8"):
                pass
            return True
        else:
            file_path.parent.mkdir(parents=True, exist_ok=True)
            test_file = file_path.parent / f".write_test_{os.getpid()}"
            with open(test_file, "w", encoding="utf-8") as tf:
                tf.write("ok")
            test_file.unlink()
            return True
    except Exception:
        return False


def _get_appdata_dir() -> Optional[Path]:
    app_data = os.getenv("APPDATA")
    if app_data:
        app_dir = Path(app_data) / APP_NAME
        try:
            app_dir.mkdir(parents=True, exist_ok=True)
            return app_dir
        except Exception:
            pass
    return None


def get_config_file() -> Path:
    if getattr(sys, "frozen", False):
        base_dir = Path(sys.executable).parent
    else:
        base_dir = Path(__file__).resolve().parent.parent

    local_config = base_dir / "user_config.json"
    app_dir = _get_appdata_dir()
    app_config = (app_dir / "user_config.json") if app_dir else None

    if _is_file_writable(local_config):
        if app_config and app_config.exists() and local_config.exists():
            try:
                if app_config.stat().st_mtime > local_config.stat().st_mtime:
                    return app_config
            except Exception:
                pass
        return local_config

    if app_config:
        if not app_config.exists() and local_config.exists():
            try:
                shutil.copy2(local_config, app_config)
            except Exception:
                pass
        return app_config

    return local_config


def get_log_dir() -> Path:
    """
    Individua e prepara la cartella per i file di log dell'applicazione.
    """
    if getattr(sys, "frozen", False):
        local_dir = Path(sys.executable).parent / "logs"
    else:
        local_dir = Path(__file__).resolve().parent.parent / "logs"

    try:
        local_dir.mkdir(parents=True, exist_ok=True)
        test_file = local_dir / ".write_test"
        with open(test_file, "w", encoding="utf-8") as tf:
            tf.write("ok")
        test_file.unlink()
        return local_dir
    except Exception:
        pass

    app_data = os.getenv("APPDATA")
    if app_data:
        app_dir = Path(app_data) / APP_NAME / "logs"
        try:
            app_dir.mkdir(parents=True, exist_ok=True)
            return app_dir
        except Exception:
            pass

    return local_dir


LOG_DIR = get_log_dir()
LOG_FILE = LOG_DIR / "app.log"
_LAST_ROTATION_DAY = None


def cleanup_old_logs(retention_days: Optional[int] = None, log_dir: Optional[Path] = None) -> int:
    """
    Rimuove automaticamente i file di log e i dump di debug temporanei più vecchi di retention_days giorni.
    """
    if retention_days is None:
        try:
            cfg = load_config()
            retention_days = int(cfg.get("log_retention_days", 15))
        except Exception:
            retention_days = 15

    if retention_days <= 0:
        return 0

    target_dir = log_dir or LOG_DIR
    if not target_dir or not target_dir.exists():
        return 0

    import time
    now = time.time()
    cutoff_time = now - (retention_days * 86400)
    removed_count = 0

    try:
        for f in list(target_dir.iterdir()):
            if not f.is_file():
                continue
            if f.name.lower() == "app.log":
                continue
            name_lower = f.name.lower()
            is_candidate = (
                name_lower.endswith(".log")
                or name_lower.endswith(".html")
                or name_lower.endswith(".png")
                or name_lower.endswith(".json")
            )
            if is_candidate:
                try:
                    if f.stat().st_mtime < cutoff_time:
                        f.unlink()
                        removed_count += 1
                except Exception:
                    pass
    except Exception:
        pass

    return removed_count


def _rotate_and_cleanup_logs():
    global _LAST_ROTATION_DAY
    from datetime import date
    today = date.today()
    if _LAST_ROTATION_DAY == today:
        return
    _LAST_ROTATION_DAY = today

    try:
        app_log = LOG_DIR / "app.log"
        if app_log.exists():
            mtime = app_log.stat().st_mtime
            log_date = date.fromtimestamp(mtime)
            if log_date < today:
                archived_name = f"app_{log_date.strftime('%Y-%m-%d')}.log"
                archived_path = LOG_DIR / archived_name
                try:
                    if archived_path.exists():
                        with open(app_log, "rb") as sf, open(archived_path, "ab") as df:
                            df.write(sf.read())
                        app_log.unlink()
                    else:
                        app_log.rename(archived_path)
                except Exception:
                    pass
        cleanup_old_logs()
    except Exception:
        pass


def log_to_file(message: str, level: str = "INFO"):
    """Scrive un messaggio nel file di log applicativo con timestamp e flush immediato."""
    try:
        _rotate_and_cleanup_logs()
        from datetime import datetime
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        log_entry = f"[{now_str}] [{level.upper()}] {message}\n"
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(log_entry)
            f.flush()
    except Exception:
        pass


DEFAULT_CONFIG = {
    "cf": "",
    "password": "",
    "pin": "",
    "save_credentials": False,
    "piva": "",
    "tipo_utenza": "Incaricato",
    "headless": True,
    "output_dir": str(Path.home() / "Documents" / "Fatture_AdE"),
    "subfolder_per_company": True,
    "subfolder_per_type": True,
    "credentials_excel_path": "",
    "enforce_excel_users_only": False,
    "appearance_mode": "Light",
    "log_retention_days": 15,
    "custom_browser_path": "",
    "mkt_pdf_model": "comp",
    "save_xml_too": False,
}


def _get_all_config_targets() -> list[Path]:
    targets: list[Path] = []
    app_dir = _get_appdata_dir()
    if app_dir:
        targets.append(app_dir / "user_config.json")
    if getattr(sys, "frozen", False):
        base_dir = Path(sys.executable).parent
    else:
        base_dir = Path(__file__).resolve().parent.parent
    local_cfg = base_dir / "user_config.json"
    if local_cfg not in targets:
        targets.append(local_cfg)
    primary = get_config_file()
    if primary not in targets:
        targets.insert(0, primary)
    return targets


def load_config() -> dict:
    targets = _get_all_config_targets()
    existing = []
    for p in targets:
        try:
            if p.exists():
                existing.append((p.stat().st_mtime, p))
        except Exception:
            pass
    existing.sort(key=lambda x: x[0], reverse=True)

    for _, p in existing:
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
                config = DEFAULT_CONFIG.copy()
                config.update(data)
                return config
        except Exception:
            pass
    return DEFAULT_CONFIG.copy()


def save_config(config: dict) -> bool:
    save_cred = config.get("save_credentials", True)
    data_to_save = dict(config)
    data_to_save.update({
        "cf": config.get("cf", "") if save_cred else "",
        "password": config.get("password", "") if save_cred else "",
        "pin": config.get("pin", "") if save_cred else "",
        "save_credentials": save_cred,
        "piva": config.get("piva", ""),
        "tipo_utenza": config.get("tipo_utenza", "Incaricato"),
        "headless": config.get("headless", True),
        "output_dir": config.get("output_dir", str(Path.home() / "Documents" / "Fatture_AdE")),
        "subfolder_per_company": config.get("subfolder_per_company", True),
        "subfolder_per_type": config.get("subfolder_per_type", True),
        "credentials_excel_path": config.get("credentials_excel_path", ""),
        "enforce_excel_users_only": config.get("enforce_excel_users_only", False),
        "appearance_mode": config.get("appearance_mode", "Light"),
        "log_retention_days": int(config.get("log_retention_days", 15)),
        "custom_browser_path": config.get("custom_browser_path", ""),
        "mkt_pdf_model": config.get("mkt_pdf_model", "comp"),
        "save_xml_too": bool(config.get("save_xml_too", False)),
    })

    targets = _get_all_config_targets()
    saved = False
    for cfg_path in targets:
        try:
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(data_to_save, f, indent=2, ensure_ascii=False)
                f.flush()
            saved = True
        except Exception:
            pass

    if not saved:
        log_to_file("Avviso: Impossibile salvare la configurazione su disco.", "WARNING")
    return saved
