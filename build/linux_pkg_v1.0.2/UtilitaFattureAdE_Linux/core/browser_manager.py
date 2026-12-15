"""
core/browser_manager.py
=======================
Gestore intelligente per il rilevamento e la selezione dinamica del motore browser (Chrome vs Chromium vs Edge vs Supermium).
Garantisce la piena compatibilità dell'applicativo con sistemi operativi legacy (Windows 8, Windows 8.1, Windows 7)
dove i binari Chromium moderni non sono supportati nativamente.
Fornisce una scansione automatica a 360° (prioritaria su qualsiasi configurazione manuale) di tutte le unità disco,
del Registro di sistema a 32 e 64 bit (WOW6432Node), di tutti i profili utente e delle installazioni portatili.
"""

import os
import sys

# Forza la compatibilità di runtime Node.js/Playwright per sistemi Windows legacy (Windows 8.1 / 8 / 7)
os.environ.setdefault("NODE_SKIP_PLATFORM_CHECK", "1")
import glob
import shutil
import platform
from dataclasses import dataclass
from typing import Optional, List, Dict, Any, Tuple, Callable


class BrowserNotFoundError(RuntimeError):
    """Sollevata quando su Windows legacy (Windows 8.1 / 8 / 7) non è stato trovato o avviato alcun browser compatibile."""
    pass


@dataclass
class BrowserEngineInfo:
    """Informazioni descrittive sul motore browser selezionato."""
    engine_name: str          # es. "Google Chrome", "Chromium (Playwright)", "Microsoft Edge", "Supermium"
    engine_type: str          # "chrome", "chromium", "msedge", "supermium", "custom"
    executable_path: Optional[str] = None
    channel: Optional[str] = None
    is_legacy_os: bool = False
    os_name: str = ""
    description: str = ""


def get_windows_version_tuple() -> Tuple[int, int, int]:
    """Restituisce (major, minor, build) della versione di Windows corrente."""
    if hasattr(sys, "getwindowsversion"):
        wv = sys.getwindowsversion()
        return (wv.major, wv.minor, wv.build)
    return (10, 0, 0)


def is_legacy_windows() -> bool:
    """
    Rileva se il sistema operativo corrente è Windows 8, Windows 8.1, Windows 7 o precedente.
    Questi sistemi operativi non supportano le versioni moderne di Chromium bundled da Playwright (v110+),
    rendendo necessario l'utilizzo di Google Chrome, Supermium o Edge installati nel sistema.
    """
    if platform.system().lower() != "windows":
        return False

    major, minor, _ = get_windows_version_tuple()
    # Windows 8 = 6.2, Windows 8.1 = 6.3, Windows 7 = 6.1
    if major < 10:
        return True

    rel = platform.release()
    if rel in ("7", "8", "8.1", "Vista", "XP"):
        return True

    return False


def get_os_description() -> str:
    """Restituisce una descrizione formattata del sistema operativo corrente."""
    sys_name = platform.system()
    rel = platform.release()
    if sys_name == "Windows":
        major, minor, build = get_windows_version_tuple()
        if (major, minor) == (6, 3):
            return f"Windows 8.1 (build {build})"
        elif (major, minor) == (6, 2):
            return f"Windows 8 (build {build})"
        elif (major, minor) == (6, 1):
            return f"Windows 7 (build {build})"
        elif major >= 10:
            if build >= 22000:
                return f"Windows 11 (build {build})"
            return f"Windows 10 (build {build})"
        return f"Windows {rel} ({major}.{minor}.{build})"
    return f"{sys_name} {rel}"


def get_available_drives() -> List[str]:
    """Individua tutte le lettere di unità disco attualmente accessibili sul sistema Windows."""
    drives: List[str] = []
    if sys.platform == "win32":
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            drive = f"{letter}:\\"
            try:
                if os.path.exists(drive):
                    drives.append(drive)
            except Exception:
                pass
    return drives or ["C:\\"]


def _find_registry_app_paths(exe_names: List[str]) -> List[Tuple[str, str]]:
    """
    Cerca nel Registro di Windows (HKLM e HKCU) sia a 64-bit che a 32-bit (WOW6432Node)
    il percorso registrato degli eseguibili indicati.
    """
    found: List[Tuple[str, str]] = []
    if platform.system().lower() != "windows":
        return found

    try:
        import winreg
        views = [
            getattr(winreg, "KEY_WOW64_64KEY", 0),
            getattr(winreg, "KEY_WOW64_32KEY", 0)
        ]
        roots = [
            (winreg.HKEY_LOCAL_MACHINE, "HKLM"),
            (winreg.HKEY_CURRENT_USER, "HKCU")
        ]
        seen = set()
        for root_h, r_name in roots:
            for v_flag in views:
                access = winreg.KEY_READ | v_flag
                for exe in exe_names:
                    sub_key = f"SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\{exe}"
                    try:
                        with winreg.OpenKey(root_h, sub_key, 0, access) as k:
                            val, _ = winreg.QueryValueEx(k, "")
                            if val and os.path.isfile(val):
                                norm = os.path.normpath(val)
                                norm_lower = norm.lower()
                                if norm_lower not in seen:
                                    seen.add(norm_lower)
                                    found.append((norm, f"Registro {r_name} ({exe})"))
                    except Exception:
                        pass
    except Exception:
        pass
    return found


def _find_registry_uninstall_paths() -> List[Tuple[str, str]]:
    """
    Scansiona le chiavi di disinstallazione nel Registro di sistema (HKLM e HKCU, 64-bit e 32-bit WOW64)
    per estrarre il percorso effettivo di installazione di Chrome, Supermium, Edge o browser compatibili.
    """
    found: List[Tuple[str, str]] = []
    if platform.system().lower() != "windows":
        return found

    try:
        import winreg
        views = [
            getattr(winreg, "KEY_WOW64_64KEY", 0),
            getattr(winreg, "KEY_WOW64_32KEY", 0)
        ]
        roots = [
            (winreg.HKEY_LOCAL_MACHINE, "HKLM"),
            (winreg.HKEY_CURRENT_USER, "HKCU")
        ]
        seen = set()
        target_exes = ["chrome.exe", "supermium.exe", "msedge.exe", "brave.exe", "vivaldi.exe", "thorium.exe"]
        for root_h, r_name in roots:
            for v_flag in views:
                access = winreg.KEY_READ | v_flag
                base_key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
                try:
                    with winreg.OpenKey(root_h, base_key, 0, access) as parent:
                        num_keys = winreg.QueryInfoKey(parent)[0]
                        for i in range(num_keys):
                            try:
                                sub_name = winreg.EnumKey(parent, i)
                                with winreg.OpenKey(parent, sub_name, 0, access) as sub:
                                    try:
                                        dname, _ = winreg.QueryValueEx(sub, "DisplayName")
                                    except Exception:
                                        dname = ""
                                    if any(x in dname.lower() for x in ["chrome", "supermium", "edge", "brave", "chromium", "vivaldi"]):
                                        try:
                                            loc, _ = winreg.QueryValueEx(sub, "InstallLocation")
                                        except Exception:
                                            loc = ""
                                        if loc and os.path.isdir(loc):
                                            for cand in target_exes:
                                                p1 = os.path.join(loc, cand)
                                                if os.path.isfile(p1):
                                                    norm = os.path.normpath(p1)
                                                    if norm.lower() not in seen:
                                                        seen.add(norm.lower())
                                                        found.append((norm, f"Disinstallazione {dname}"))
                                                p2 = os.path.join(loc, "Application", cand)
                                                if os.path.isfile(p2):
                                                    norm = os.path.normpath(p2)
                                                    if norm.lower() not in seen:
                                                        seen.add(norm.lower())
                                                        found.append((norm, f"Disinstallazione {dname}"))
                            except Exception:
                                pass
                except Exception:
                    pass
    except Exception:
        pass
    return found


def _find_user_profiles_paths() -> List[Tuple[str, str]]:
    """
    Scansiona le cartelle AppData di tutti i profili utente presenti sul computer
    per individuare installazioni di Chrome per singolo utente (senza privilegi admin).
    """
    found: List[Tuple[str, str]] = []
    if platform.system().lower() != "windows":
        return found

    users_dir = os.path.expandvars(r"%SYSTEMDRIVE%\Users")
    if not os.path.isdir(users_dir):
        return found

    patterns = [
        (r"*\AppData\Local\Google\Chrome\Application\chrome.exe", "Google Chrome (Profilo Utente)"),
        (r"*\AppData\Local\Supermium\Application\chrome.exe", "Supermium (Profilo Utente)"),
        (r"*\AppData\Local\Supermium\supermium.exe", "Supermium (Profilo Utente)"),
        (r"*\AppData\Local\Microsoft\Edge\Application\msedge.exe", "Microsoft Edge (Profilo Utente)"),
        (r"*\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe", "Brave (Profilo Utente)"),
        (r"*\AppData\Local\Vivaldi\Application\vivaldi.exe", "Vivaldi (Profilo Utente)"),
        (r"*\AppData\Local\Programs\*\chrome.exe", "Chromium App (Profilo Utente)")
    ]
    seen = set()
    for pat, desc in patterns:
        try:
            for match in glob.glob(os.path.join(users_dir, pat)):
                if os.path.isfile(match):
                    norm = os.path.normpath(match)
                    if norm.lower() not in seen:
                        seen.add(norm.lower())
                        found.append((norm, desc))
        except Exception:
            pass
    return found


def _find_drive_paths() -> List[Tuple[str, str]]:
    """
    Scansiona tutte le unità disco del sistema (C:, D:, E:, ...) per rilevare eseguibili
    di Chrome, Supermium, Edge o versioni portatili nei percorsi canonici.
    """
    found: List[Tuple[str, str]] = []
    if platform.system().lower() != "windows":
        return found

    drives = get_available_drives()
    candidates = [
        (r"Program Files\Google\Chrome\Application\chrome.exe", "Google Chrome (Program Files 64-bit)"),
        (r"Program Files (x86)\Google\Chrome\Application\chrome.exe", "Google Chrome (Program Files 32-bit)"),
        (r"Program Files\Supermium\supermium.exe", "Supermium (Program Files)"),
        (r"Program Files\Supermium\chrome.exe", "Supermium (Program Files)"),
        (r"Program Files (x86)\Supermium\supermium.exe", "Supermium (Program Files x86)"),
        (r"Program Files (x86)\Supermium\chrome.exe", "Supermium (Program Files x86)"),
        (r"Program Files (x86)\Microsoft\Edge\Application\msedge.exe", "Microsoft Edge (Program Files x86)"),
        (r"Program Files\Microsoft\Edge\Application\msedge.exe", "Microsoft Edge (Program Files)"),
        (r"Program Files\BraveSoftware\Brave-Browser\Application\brave.exe", "Brave Browser"),
        (r"Google\Chrome\Application\chrome.exe", "Google Chrome (Drive Root)"),
        (r"Chrome\Application\chrome.exe", "Chrome (Drive Root)"),
        (r"Chrome\chrome.exe", "Chrome Portable / Root"),
        (r"Supermium\supermium.exe", "Supermium Root"),
        (r"Supermium\chrome.exe", "Supermium Root"),
        (r"PortableApps\GoogleChromePortable\App\Chrome-bin\chrome.exe", "Google Chrome Portable"),
        (r"PortableApps\GoogleChromePortable\GoogleChromePortable.exe", "Google Chrome Portable"),
        (r"PortableApps\SupermiumPortable\App\Supermium\supermium.exe", "Supermium Portable"),
        (r"PortableApps\SupermiumPortable\SupermiumPortable.exe", "Supermium Portable"),
    ]
    seen = set()
    for d in drives:
        for rel_p, desc in candidates:
            try:
                p = os.path.join(d, rel_p)
                if os.path.isfile(p):
                    norm = os.path.normpath(p)
                    if norm.lower() not in seen:
                        seen.add(norm.lower())
                        found.append((norm, f"{desc} [{d}]"))
            except Exception:
                pass
    return found


def find_all_chrome_compatible_executables(custom_path: Optional[str] = None) -> List[Tuple[str, str, str]]:
    """
    Esegue una scansione automatica esaustiva e prioritariamente ordinata di tutti i browser
    basati su Chromium presenti nel sistema.

    Ordine di priorità rigorosamente automatico:
    1. Percorso personalizzato (se fornito dall'utente e valido)
    2. Google Chrome (qualsiasi versione: 64-bit, 32-bit, portatile, multi-profilo)
    3. Supermium (browser ottimizzato e modificato appositamente per Windows 7 / 8 / 8.1)
    4. Microsoft Edge
    5. Altri browser Chromium (Brave, Chromium, Vivaldi, Thorium)

    Restituisce una lista di tuple: (nome_visualizzato, percorso_eseguibile, tipo_motore).
    """
    all_raw: List[Tuple[str, str]] = []

    # 1. Ricerca nel Registro di sistema (App Paths sia 64-bit che 32-bit)
    reg_apps = _find_registry_app_paths(["chrome.exe", "supermium.exe", "msedge.exe", "brave.exe", "vivaldi.exe", "thorium.exe"])
    all_raw.extend(reg_apps)

    # 2. Ricerca nelle chiavi Uninstall di Windows (64-bit e 32-bit)
    reg_uninst = _find_registry_uninstall_paths()
    all_raw.extend(reg_uninst)

    # 3. Scansione profili utente in C:\\Users\\*\\AppData\\Local
    user_apps = _find_user_profiles_paths()
    all_raw.extend(user_apps)

    # 4. Scansione percorsi standard su tutte le unità disco (C:, D:, E:, ...)
    drive_apps = _find_drive_paths()
    all_raw.extend(drive_apps)

    # 5. Ricerca nel PATH di sistema
    for exe_name, engine_lbl in [("chrome.exe", "Google Chrome"), ("supermium.exe", "Supermium"), ("msedge.exe", "Microsoft Edge"), ("brave.exe", "Brave")]:
        try:
            w = shutil.which(exe_name)
            if w and os.path.isfile(w):
                all_raw.append((os.path.normpath(w), f"{engine_lbl} (PATH di sistema)"))
        except Exception:
            pass

    # Categorizzazione e deduplicazione
    custom_list: List[Tuple[str, str, str]] = []
    chrome_list: List[Tuple[str, str, str]] = []
    supermium_list: List[Tuple[str, str, str]] = []
    edge_list: List[Tuple[str, str, str]] = []
    other_list: List[Tuple[str, str, str]] = []

    seen = set()

    # Se l'utente ha impostato un percorso personalizzato valido nelle impostazioni, includilo
    if custom_path and os.path.isfile(custom_path):
        norm_cust = os.path.normpath(custom_path)
        seen.add(norm_cust.lower())
        custom_list.append(("Browser Personalizzato (Configurato dall'Utente)", norm_cust, "custom"))

    for path, desc in all_raw:
        norm = path.lower()
        if norm in seen:
            continue
        seen.add(norm)

        fn = os.path.basename(path).lower()
        if "supermium" in fn or "supermium" in path.lower():
            supermium_list.append((f"Supermium ({desc})", path, "supermium"))
        elif "chrome.exe" in fn:
            chrome_list.append((f"Google Chrome ({desc})", path, "chrome"))
        elif "msedge" in fn or "edge" in path.lower():
            edge_list.append((f"Microsoft Edge ({desc})", path, "msedge"))
        else:
            other_list.append((f"Chromium Compatibile ({desc})", path, "chromium"))

    # Ritorna nell'ordine di priorità: Personalizzato -> Chrome -> Supermium -> Edge -> Altri
    return custom_list + chrome_list + supermium_list + edge_list + other_list


def find_chrome_executable(custom_path: Optional[str] = None) -> Optional[str]:
    """Individua il percorso dell'eseguibile di Google Chrome o di un browser compatibile."""
    candidates = find_all_chrome_compatible_executables(custom_path)
    for _, path, _ in candidates:
        if os.path.isfile(path):
            return path
    return None


def find_edge_executable() -> Optional[str]:
    """Individua il percorso dell'eseguibile di Microsoft Edge su Windows."""
    candidates = find_all_chrome_compatible_executables()
    for _, path, eng_type in candidates:
        if eng_type == "msedge" and os.path.isfile(path):
            return path
    return None


def find_supermium_executable() -> Optional[str]:
    """Individua il percorso dell'eseguibile di Supermium su Windows."""
    candidates = find_all_chrome_compatible_executables()
    for _, path, eng_type in candidates:
        if eng_type == "supermium" and os.path.isfile(path):
            return path
    return None


def find_playwright_chromium_executable(playwright=None) -> Optional[str]:
    """Verifica la presenza dei binari di Chromium integrati in Playwright."""
    if playwright is not None:
        try:
            p_exec = playwright.chromium.executable_path
            if p_exec and os.path.isfile(p_exec):
                return p_exec
        except Exception:
            pass

    # Controllo manuale nella directory standard ms-playwright
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if local_app_data:
        pw_dir = os.path.join(local_app_data, "ms-playwright")
        if os.path.isdir(pw_dir):
            for entry in os.listdir(pw_dir):
                if entry.startswith("chromium-"):
                    cand = os.path.join(pw_dir, entry, "chrome-win", "chrome.exe")
                    if os.path.isfile(cand):
                        return cand
    return None


def select_browser_engine(playwright=None, custom_path: Optional[str] = None) -> BrowserEngineInfo:
    """
    Seleziona la strategia e l'eseguibile browser ottimale in base al sistema operativo
    e ai motori web effettivamente presenti sulla macchina.
    Su Windows legacy (Windows 8.1 / 8 / 7) i controlli automatici hanno priorità assoluta.
    """
    legacy = is_legacy_windows()
    os_desc = get_os_description()

    detected = find_all_chrome_compatible_executables(custom_path)

    # -------------------------------------------------------------
    # CASO 1: Windows 8 / Windows 8.1 / Windows 7 (Legacy Windows)
    # Chromium bundled da Playwright non supporta queste versioni:
    # Priorità assoluta ed esaustiva ai controlli automatici sui browser installati.
    # -------------------------------------------------------------
    if legacy:
        if detected:
            top_name, top_path, top_type = detected[0]
            return BrowserEngineInfo(
                engine_name=f"{top_name} (Compatibilità Legacy)",
                engine_type=top_type,
                executable_path=top_path,
                channel="chrome" if top_type in ("chrome", "supermium", "custom") else "msedge",
                is_legacy_os=True,
                os_name=os_desc,
                description=f"{top_name} ({top_path})"
            )
        else:
            return BrowserEngineInfo(
                engine_name="Nessun Browser Rilevato",
                engine_type="none",
                executable_path=None,
                channel=None,
                is_legacy_os=True,
                os_name=os_desc,
                description="Nessun browser Chromium rilevato sul sistema"
            )

    # -------------------------------------------------------------
    # CASO 2: Windows 10, Windows 11 o altri sistemi operativi moderni
    # Priorità: Chromium di Playwright -> Fallback Chrome rilevato -> Fallback Edge
    # -------------------------------------------------------------
    chromium_path = find_playwright_chromium_executable(playwright)
    if chromium_path:
        return BrowserEngineInfo(
            engine_name="Chromium (Playwright)",
            engine_type="chromium",
            executable_path=chromium_path,
            channel=None,
            is_legacy_os=False,
            os_name=os_desc,
            description=f"Chromium integrato ({chromium_path})"
        )

    if detected:
        top_name, top_path, top_type = detected[0]
        return BrowserEngineInfo(
            engine_name=top_name,
            engine_type=top_type,
            executable_path=top_path,
            channel="chrome" if top_type in ("chrome", "supermium", "custom") else "msedge",
            is_legacy_os=False,
            os_name=os_desc,
            description=f"{top_name} ({top_path})"
        )

    # Predefinito standard Chromium Playwright
    return BrowserEngineInfo(
        engine_name="Chromium (Standard)",
        engine_type="chromium",
        executable_path=None,
        channel=None,
        is_legacy_os=False,
        os_name=os_desc,
        description="Chromium predefinito Playwright"
    )


def launch_browser_with_fallback(
    playwright_instance: Any,
    headless: bool = False,
    args: Optional[List[str]] = None,
    custom_path: Optional[str] = None,
    logger: Optional[Callable[[str, str], None]] = None
) -> Tuple[Any, BrowserEngineInfo]:
    """
    Avvia la sessione browser con selezione dinamica del motore e gestione trasparente dei fallback.
    I controlli automatici hanno la massima priorità: verifica a catena tutte le installazioni
    compatibili rilevate sul computer.
    """
    def log(msg: str, lvl: str = "info"):
        if logger:
            logger(msg, lvl)
        else:
            print(f"[{lvl.upper()}] {msg}")

    legacy = is_legacy_windows()
    os_desc = get_os_description()

    # Prepara argomenti con flag ottimizzati per Windows legacy
    log_args = list(args or [])
    if legacy:
        # Su Windows legacy, disabilitare l'accelerazione GPU e sandbox headless previene crash di driver video vecchi
        if "--disable-gpu" not in log_args:
            log_args.append("--disable-gpu")
        if "--no-sandbox" not in log_args:
            log_args.append("--no-sandbox")

    # Scansione automatica completa
    detected_browsers = find_all_chrome_compatible_executables(custom_path)

    candidates: List[Tuple[str, Optional[str], Optional[str]]] = []

    if legacy:
        log(f"Rilevato sistema operativo legacy {os_desc}: priorità assoluta ai browser installati nel sistema.", "info")
        # Aggiungi tutti i browser Chromium-compatibili rilevati in ordine di priorità
        for b_name, b_path, b_type in detected_browsers:
            candidates.append((b_name, None, b_path))
    else:
        log(f"Sistema operativo rilevato: {os_desc}.", "info")
        # Su OS moderno: prima Chromium Playwright, poi i browser rilevati
        chromium_path = find_playwright_chromium_executable(playwright_instance)
        if chromium_path:
            candidates.append(("Chromium (Playwright)", None, chromium_path))
        for b_name, b_path, _ in detected_browsers:
            candidates.append((b_name, None, b_path))
        candidates.append(("Google Chrome (Canale di sistema)", "chrome", None))
        candidates.append(("Microsoft Edge (Canale di sistema)", "msedge", None))

    last_error = None
    for name, channel, exec_path in candidates:
        try:
            launch_kwargs: Dict[str, Any] = {
                "headless": headless,
                "args": log_args
            }
            if exec_path and os.path.isfile(exec_path):
                launch_kwargs["executable_path"] = exec_path
            elif channel:
                launch_kwargs["channel"] = channel

            log(f"Tentativo di avvio motore: {name} (path={exec_path or 'automatico'}, channel={channel})...", "debug")
            browser = playwright_instance.chromium.launch(**launch_kwargs)

            actual_info = BrowserEngineInfo(
                engine_name=name,
                engine_type="chrome" if "chrome" in (channel or "").lower() or "chrome" in name.lower() else "chromium",
                executable_path=exec_path,
                channel=channel,
                is_legacy_os=legacy,
                os_name=os_desc,
                description=f"{name} ({exec_path or channel or 'standard'})"
            )
            log(f"Motore web avviato con successo: {name}.", "success")
            return browser, actual_info

        except Exception as err:
            last_error = err
            log(f"Avvio di {name} non riuscito: {err}. Tentativo motore alternativo...", "warning")

    # Fallback finale su Mozilla Firefox (utile su Windows 8.1 / 8 / 7 dove Chromium moderno non è supportato)
    firefox_candidates: List[Tuple[str, Optional[str]]] = []
    for drive in get_available_drives():
        for ff_rel in [
            r"Program Files\Mozilla Firefox\firefox.exe",
            r"Program Files (x86)\Mozilla Firefox\firefox.exe",
        ]:
            ff_path = os.path.join(drive, ff_rel)
            if os.path.isfile(ff_path):
                firefox_candidates.append(("Mozilla Firefox (Sistema)", ff_path))
    firefox_candidates.append(("Firefox (Playwright)", None))

    for ff_name, ff_path in firefox_candidates:
        try:
            ff_kwargs: Dict[str, Any] = {"headless": headless}
            if ff_path:
                ff_kwargs["executable_path"] = ff_path
            log(f"Tentativo fallback motore: {ff_name}...", "debug")
            browser = playwright_instance.firefox.launch(**ff_kwargs)
            actual_info = BrowserEngineInfo(
                engine_name=ff_name,
                engine_type="firefox",
                executable_path=ff_path,
                channel=None,
                is_legacy_os=legacy,
                os_name=os_desc,
                description=f"{ff_name} ({ff_path or 'Playwright'})",
            )
            log(f"Motore web avviato con successo: {ff_name}.", "success")
            return browser, actual_info
        except Exception as ff_err:
            last_error = ff_err
            log(f"Avvio di {ff_name} non riuscito: {ff_err}", "debug")

    # Se tutti i tentativi sono falliti
    if legacy:
        raise BrowserNotFoundError(
            f"Impossibile avviare qualsiasi motore browser su {os_desc}.\n"
            f"Dettaglio ultimo errore: {last_error}\n"
            "Suggerimento per Windows 8 / 8.1 / 7: Assicurati che Google Chrome o Supermium "
            "siano installati e funzionanti."
        )

    raise RuntimeError(
        f"Impossibile avviare qualsiasi motore browser su {os_desc}.\n"
        f"Dettaglio ultimo errore: {last_error}\n"
        "Suggerimento: Installa Google Chrome oppure esegui 'playwright install chromium'."
    )
