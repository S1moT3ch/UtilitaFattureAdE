r"""
core/smartcard_detector.py
==========================
Modulo per il rilevamento automatico e diagnostico di lettori Smart Card (PC/SC)
e certificati digitali CNS (Carta Nazionale dei Servizi / TS-CNS) su Windows.

Funzionalità:
- Rilevamento dei lettori hardware USB connessi (standard USB CCID / winscard.dll e PNP)
- Verifica della presenza fisica della Smart Card nel lettore
- Interrogazione del Windows Certificate Store (Cert:\\CurrentUser\\My) tramite PowerShell/.NET,
  certutil.exe e CryptoAPI nativa (crypt32.dll)
- Diagnostica diretta del chip Smart Card (certutil -scinfo) e risveglio del servizio di propagazione (CertPropSvc)
- Estrazione automatica e correlazione intelligente di: Nominativo Titolare, Codice Fiscale, Emittente e Scadenza
"""

import os
import re
import sys
import json
import time
import subprocess
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, List, Dict, Any, Tuple


def _safe_subprocess_run(cmd: List[str], **kwargs) -> subprocess.CompletedProcess:
    """
    Esegue un sottoprocesso garantendo che su Windows non venga creata né mostrata alcuna
    finestra di console (cmd.exe / powershell.exe) in primo piano o temporanea.
    """
    if sys.platform == "win32":
        kwargs.setdefault("creationflags", getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        startupinfo = kwargs.get("startupinfo")
        if startupinfo is None:
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0  # SW_HIDE
            kwargs["startupinfo"] = startupinfo
    return subprocess.run(cmd, **kwargs)


@dataclass
class SmartCardInfo:
    """Rappresenta lo stato diagnostico e i dati della Smart Card / CNS rilevata."""
    available: bool = False             # True se è presente almeno un lettore o certificato
    reader_name: str = ""              # Nome del lettore (es. "ACS USB 0", "Bit4id miniLECTOR")
    card_present: bool = False         # True se la carta è fisicamente inserita nello slot
    cert_found: bool = False           # True se è stato trovato un certificato CNS valido nello store
    holder_name: str = ""              # Nome e Cognome titolare (es. "ROMA ALESSIO")
    cf: str = ""                       # Codice Fiscale estratto (es. "RMOLSS95H22C424O")
    issuer: str = ""                   # CA emittente (es. "Namirial", "Aruba", "InfoCamere")
    valid_until: str = ""              # Data scadenza certificato (es. "2028-11-10")
    is_expired: bool = False           # True se il certificato è scaduto
    status_msg: str = ""               # Messaggio sintetico per la UI
    all_readers: List[str] = field(default_factory=list)
    raw_details: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_ready_for_login(self) -> bool:
        """True se il sistema è pronto per effettuare l'accesso CNS."""
        return self.card_present and bool(self.reader_name or self.all_readers)


def format_expiry_date(date_str: str) -> str:
    """
    Formatta una data di scadenza nel formato italiano 'gg-mm-aaaa'.
    Gestisce 'yyyy-MM-dd', 'yyyy/MM/dd', 'dd/MM/yyyy', 'dd-MM-yyyy', ecc.
    """
    if not date_str or str(date_str).strip() in ("", "--", "None"):
        return "--"
    cleaned = str(date_str).strip()
    # Se nel formato aaaa-mm-gg (es. 2028-11-10 o 2028/11/10 o 2028.11.10)
    m_ymd = re.match(r'^(\d{4})[-/.](\d{2})[-/.](\d{2})', cleaned)
    if m_ymd:
        return f"{m_ymd.group(3)}-{m_ymd.group(2)}-{m_ymd.group(1)}"
    # Se nel formato gg-mm-aaaa o gg/mm/aaaa
    m_dmy = re.match(r'^(\d{2})[-/.](\d{2})[-/.](\d{4})', cleaned)
    if m_dmy:
        return f"{m_dmy.group(1)}-{m_dmy.group(2)}-{m_dmy.group(3)}"
    # Fallback con parsing datetime
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            dt = datetime.strptime(cleaned[:10], fmt)
            return dt.strftime("%d-%m-%Y")
        except ValueError:
            continue
    return cleaned


# Regex standard per il Codice Fiscale italiano (inclusa omocodia)
CF_REGEX = re.compile(
    r'\b([A-Z]{6}[0-9LMNPQRSTUV]{2}[A-EHLMPR-T][0-9LMNPQRSTUV]{2}[A-Z][0-9LMNPQRSTUV]{3}[A-Z])\b',
    re.IGNORECASE
)


class SCARD_READERSTATEW(ctypes.Structure):
    """Struttura WinSCard per l'interrogazione non intrusiva dello stato di inserimento carta."""
    _fields_ = [
        ("szReader", wintypes.LPCWSTR),
        ("pvUserData", ctypes.c_void_p),
        ("dwCurrentState", wintypes.DWORD),
        ("dwEventState", wintypes.DWORD),
        ("cbAtr", wintypes.DWORD),
        ("rgbAtr", ctypes.c_ubyte * 36),
    ]


def _detect_pcsc_pyscard() -> Optional[Tuple[List[str], bool]]:
    """
    Rilevamento ad alta fedeltà tramite la libreria standard multipiattaforma 'pyscard'
    (se installata nell'ambiente Python).
    """
    try:
        from smartcard.System import readers
        r_list = readers()
        if not r_list:
            return [], False
        names = [str(r).strip() for r in r_list if str(r).strip()]
        card_inserted = False
        for r in r_list:
            try:
                conn = r.createConnection()
                conn.connect()
                card_inserted = True
                conn.disconnect()
                break
            except Exception:
                pass
        return names, card_inserted
    except Exception:
        return None


def _detect_pcsc_windows(allow_pnp_fallback: bool = True) -> Tuple[List[str], bool]:
    """
    Interroga il sottosistema PC/SC di Windows (winscard.dll) per elencare
    i lettori di Smart Card connessi e verificare se almeno una carta è inserita.
    """
    readers: List[str] = []
    card_inserted = False

    try:
        winscard = ctypes.windll.winscard
        winscard.SCardEstablishContext.argtypes = [
            wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(wintypes.HANDLE)
        ]
        winscard.SCardEstablishContext.restype = wintypes.LONG
        winscard.SCardReleaseContext.argtypes = [wintypes.HANDLE]
        winscard.SCardReleaseContext.restype = wintypes.LONG
        winscard.SCardListReadersW.argtypes = [
            wintypes.HANDLE, wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
        ]
        winscard.SCardListReadersW.restype = wintypes.LONG

        hContext = wintypes.HANDLE()
        # SCARD_SCOPE_USER = 0
        res = winscard.SCardEstablishContext(0, None, None, ctypes.byref(hContext))
        if res == 0 and hContext.value:
            try:
                pcchReaders = wintypes.DWORD(0)
                # Prima chiamata per calcolare la dimensione necessaria del buffer
                res_len = winscard.SCardListReadersW(hContext, None, None, ctypes.byref(pcchReaders))
                if res_len == 0 and pcchReaders.value > 0:
                    buf = ctypes.create_unicode_buffer(pcchReaders.value)
                    res_list = winscard.SCardListReadersW(hContext, None, buf, ctypes.byref(pcchReaders))
                    if res_list == 0:
                        raw_readers = [r.strip() for r in buf[:].split('\0') if r.strip()]
                        readers.extend(raw_readers)

                if readers:
                    status_checked = False
                    # 1. Verifica non intrusiva dello stato hardware tramite SCardGetStatusChangeW (affidabilità nativa)
                    try:
                        winscard.SCardGetStatusChangeW.argtypes = [
                            wintypes.HANDLE, wintypes.DWORD,
                            ctypes.POINTER(SCARD_READERSTATEW), wintypes.DWORD
                        ]
                        winscard.SCardGetStatusChangeW.restype = wintypes.LONG

                        n_r = len(readers)
                        states_arr = (SCARD_READERSTATEW * n_r)()
                        for i, r_name in enumerate(readers):
                            states_arr[i].szReader = r_name
                            states_arr[i].dwCurrentState = 0  # SCARD_STATE_UNAWARE

                        res_status = winscard.SCardGetStatusChangeW(hContext, 0, states_arr, n_r)
                        if res_status == 0:
                            status_checked = True
                            for i in range(n_r):
                                ev = states_arr[i].dwEventState
                                # SCARD_STATE_PRESENT = 0x00000020
                                if ev & 0x00000020:
                                    card_inserted = True
                                    break
                    except Exception:
                        status_checked = False

                    # 2. Solo se SCardGetStatusChangeW fallisce, fallback secondario con SCardConnectW
                    if not status_checked:
                        for r_name in readers:
                            try:
                                hCard = wintypes.HANDLE()
                                dwActiveProtocol = wintypes.DWORD()
                                # SCARD_SHARE_SHARED = 2, SCARD_PROTOCOL_Tx = 3 (T=0 | T=1)
                                conn_res = winscard.SCardConnectW(
                                    hContext,
                                    r_name,
                                    2,      # SCARD_SHARE_SHARED
                                    3,      # SCARD_PROTOCOL_T0 | SCARD_PROTOCOL_T1
                                    ctypes.byref(hCard),
                                    ctypes.byref(dwActiveProtocol)
                                )
                                code = conn_res & 0xFFFFFFFF
                                if code == 0:
                                    card_inserted = True
                                    winscard.SCardDisconnect(hCard, 0)
                                    break
                                elif code in (0x8010000B, 0x80100066, 0x80100067, 0x80100068):
                                    card_inserted = True
                                    break
                            except Exception:
                                pass
            finally:
                winscard.SCardReleaseContext(hContext)
    except Exception:
        pass

    # Fallback secondario: se PC/SC non ha risposto e il fallback è abilitato, verifica tramite PowerShell PNP Device
    if not readers and allow_pnp_fallback:
        try:
            ps_cmd = (
                "$ErrorActionPreference = 'SilentlyContinue'; "
                "Get-PnpDevice -Class 'SmartCardReader' -Status OK | "
                "Select-Object -ExpandProperty FriendlyName"
            )
            proc = _safe_subprocess_run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=3
            )
            if proc.returncode == 0 and proc.stdout.strip():
                for line in proc.stdout.splitlines():
                    l_str = line.strip()
                    if l_str and l_str not in readers:
                        readers.append(l_str)
        except Exception:
            pass

    return readers, card_inserted


def _detect_pcsc_macos() -> Tuple[List[str], bool]:
    """
    Rilevamento nativo per macOS tramite PCSC.framework nativo di Apple,
    con fallback a 'security list-smartcards' e 'system_profiler SPUSBDataType'.
    """
    readers: List[str] = []
    card_inserted = False

    # 1. Tentativo ctypes con PCSC.framework di Apple
    try:
        import ctypes.util
        pcsc_path = ctypes.util.find_library("PCSC") or "/System/Library/Frameworks/PCSC.framework/PCSC"
        pcsc = ctypes.cdll.LoadLibrary(pcsc_path)

        hContext = ctypes.c_ulong()
        # SCardEstablishContext(SCARD_SCOPE_USER = 0, NULL, NULL, &hContext)
        if pcsc.SCardEstablishContext(0, None, None, ctypes.byref(hContext)) == 0 and hContext.value:
            try:
                cchReaders = ctypes.c_uint32(0)
                if pcsc.SCardListReaders(hContext, None, None, ctypes.byref(cchReaders)) == 0 and cchReaders.value > 0:
                    buf = ctypes.create_string_buffer(cchReaders.value)
                    if pcsc.SCardListReaders(hContext, None, buf, ctypes.byref(cchReaders)) == 0:
                        raw = [r.decode("utf-8", "ignore").strip() for r in buf.raw.split(b'\0') if r.strip()]
                        readers.extend(raw)

                if readers:
                    for r_name in readers:
                        try:
                            hCard = ctypes.c_ulong()
                            dwActiveProtocol = ctypes.c_uint32()
                            r_bytes = r_name.encode("utf-8")
                            res_conn = pcsc.SCardConnect(
                                hContext, r_bytes, 2, 3, ctypes.byref(hCard), ctypes.byref(dwActiveProtocol)
                            )
                            if res_conn == 0:
                                card_inserted = True
                                pcsc.SCardDisconnect(hCard, 0)
                                break
                            elif (res_conn & 0xFFFFFFFF) in (0x8010000B, 0x80100066, 0x80100067, 0x80100068):
                                card_inserted = True
                                break
                        except Exception:
                            pass
            finally:
                pcsc.SCardReleaseContext(hContext)
    except Exception:
        pass

    # 2. Fallback CLI macOS: 'security list-smartcards'
    if not readers or not card_inserted:
        try:
            proc = _safe_subprocess_run(["security", "list-smartcards"], capture_output=True, text=True, timeout=2)
            if proc.returncode == 0 and proc.stdout.strip():
                lines = [l.strip() for l in proc.stdout.splitlines() if l.strip()]
                for l in lines:
                    if "Available SmartCards" not in l:
                        if not readers:
                            readers.append(l.split(":")[0] if ":" in l else "Smart Card Reader (macOS)")
                        card_inserted = True
        except Exception:
            pass

    # 3. Fallback USB macOS: 'system_profiler SPUSBDataType'
    if not readers:
        try:
            proc = _safe_subprocess_run(["system_profiler", "SPUSBDataType"], capture_output=True, text=True, timeout=3)
            if proc.returncode == 0 and proc.stdout:
                for kw in ["Smart Card", "CCID", "Bit4id", "ACS", "Feitian", "Gemalto", "Omnikey", "Identiv", "SCR", "miniLECTOR"]:
                    m = re.search(rf'([^\n]*{kw}[^\n]*)', proc.stdout, re.IGNORECASE)
                    if m:
                        r_name = m.group(1).replace("Product Name:", "").strip(" :")
                        if r_name and r_name not in readers:
                            readers.append(r_name)
        except Exception:
            pass

    return readers, card_inserted


def _detect_pcsc_linux() -> Tuple[List[str], bool]:
    """
    Rilevamento nativo per Linux tramite libpcsclite.so (PC/SC Lite),
    con fallback a 'opensc-tool -l', 'pcsc_scan -n' e 'lsusb'.
    """
    readers: List[str] = []
    card_inserted = False

    # 1. Tentativo ctypes con libpcsclite.so
    try:
        import ctypes.util
        lib_name = ctypes.util.find_library("pcsclite") or "libpcsclite.so.1"
        pcsc = ctypes.cdll.LoadLibrary(lib_name)
        hContext = ctypes.c_ulong()
        if pcsc.SCardEstablishContext(0, None, None, ctypes.byref(hContext)) == 0 and hContext.value:
            try:
                cchReaders = ctypes.c_uint32(0)
                if pcsc.SCardListReaders(hContext, None, None, ctypes.byref(cchReaders)) == 0 and cchReaders.value > 0:
                    buf = ctypes.create_string_buffer(cchReaders.value)
                    if pcsc.SCardListReaders(hContext, None, buf, ctypes.byref(cchReaders)) == 0:
                        raw = [r.decode("utf-8", "ignore").strip() for r in buf.raw.split(b'\0') if r.strip()]
                        readers.extend(raw)

                if readers:
                    for r_name in readers:
                        try:
                            hCard = ctypes.c_ulong()
                            dwActiveProtocol = ctypes.c_uint32()
                            r_bytes = r_name.encode("utf-8")
                            res_conn = pcsc.SCardConnect(
                                hContext, r_bytes, 2, 3, ctypes.byref(hCard), ctypes.byref(dwActiveProtocol)
                            )
                            if res_conn == 0:
                                card_inserted = True
                                pcsc.SCardDisconnect(hCard, 0)
                                break
                            elif (res_conn & 0xFFFFFFFF) in (0x8010000B, 0x80100066, 0x80100067, 0x80100068):
                                card_inserted = True
                                break
                        except Exception:
                            pass
            finally:
                pcsc.SCardReleaseContext(hContext)
    except Exception:
        pass

    # 2. Fallback OpenSC: 'opensc-tool -l'
    if not readers or not card_inserted:
        try:
            proc = _safe_subprocess_run(["opensc-tool", "-l"], capture_output=True, text=True, timeout=2)
            if proc.returncode == 0 and proc.stdout:
                for line in proc.stdout.splitlines():
                    l_str = line.strip()
                    if l_str and not l_str.startswith("#") and not l_str.startswith("Nr."):
                        parts = re.split(r'\s{2,}', l_str)
                        if len(parts) >= 2:
                            r_name = parts[-1].strip()
                            if r_name and r_name not in readers:
                                readers.append(r_name)
                            if any("yes" in p.lower() for p in parts[:-1]):
                                card_inserted = True
        except Exception:
            pass

    # 3. Fallback pcsc_scan one-shot: 'pcsc_scan -n'
    if not readers:
        try:
            proc = _safe_subprocess_run(["pcsc_scan", "-n"], capture_output=True, text=True, timeout=2)
            if proc.returncode == 0 and proc.stdout:
                for line in proc.stdout.splitlines():
                    if "reader" in line.lower() and ":" in line:
                        r_name = line.split(":", 1)[1].strip()
                        if r_name and r_name not in readers:
                            readers.append(r_name)
                    if "card inserted" in line.lower() or "atr:" in line.lower():
                        card_inserted = True
        except Exception:
            pass

    # 4. Fallback USB: 'lsusb'
    if not readers:
        try:
            proc = _safe_subprocess_run(["lsusb"], capture_output=True, text=True, timeout=2)
            if proc.returncode == 0 and proc.stdout:
                for line in proc.stdout.splitlines():
                    if any(kw in line.lower() for kw in ["smartcard", "smart card", "ccid", "bit4id", "acs", "gemalto", "omnikey", "identiv", "minilector"]):
                        m = re.search(r'ID\s+[0-9a-fA-F:]+\s+(.+)', line)
                        name = m.group(1).strip() if m else line.strip()
                        if name and name not in readers:
                            readers.append(name)
        except Exception:
            pass

    return readers, card_inserted


def detect_pcsc_readers(allow_pnp_fallback: bool = True) -> Tuple[List[str], bool]:
    """
    Rileva i lettori Smart Card connessi e lo stato di inserimento della carta in modo cross-platform:
    - Supporto primario universale tramite 'pyscard' se disponibile
    - Windows: winscard.dll (PC/SC Win32) con fallback Plug&Play
    - macOS: Apple PCSC.framework con fallback 'security list-smartcards' e system_profiler
    - Linux: libpcsclite.so (PC/SC Lite) con fallback 'opensc-tool -l', 'pcsc_scan' e 'lsusb'
    Restituisce: (lista_lettori, almeno_una_carta_inserita)
    """
    # 0. Tentativo standard con pyscard se installato
    pyscard_res = _detect_pcsc_pyscard()
    if pyscard_res is not None and pyscard_res[0]:
        return pyscard_res

    # 1. Rilevamento per sistema operativo
    if sys.platform == "win32":
        return _detect_pcsc_windows(allow_pnp_fallback=allow_pnp_fallback)
    elif sys.platform == "darwin":
        return _detect_pcsc_macos()
    else:
        return _detect_pcsc_linux()


def trigger_smartcard_propagation():
    """
    Invia un segnale al sottosistema Smart Card di Windows per propagare
    immediatamente i certificati dalla carta fisica inserita nel lettore
    al Windows Certificate Store Personale dell'utente (Cert:\\CurrentUser\\My).
    """
    if sys.platform != "win32":
        return
    try:
        # Avvia il servizio di propagazione se non attivo
        _safe_subprocess_run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "Start-Service CertPropSvc -ErrorAction SilentlyContinue"],
            capture_output=True,
            timeout=2
        )
    except Exception:
        pass
    try:
        # certutil -user -pulse forza la sincronizzazione
        _safe_subprocess_run(
            ["certutil.exe", "-user", "-pulse"],
            capture_output=True,
            timeout=2
        )
    except Exception:
        pass


def _extract_certs_via_powershell() -> List[Dict[str, Any]]:
    """
    Interroga il Windows Certificate Store tramite PowerShell (.NET X509Store),
    restituendo oggetti strutturati senza alcuna ambiguità di parsing testuale o encoding.
    """
    certs: List[Dict[str, Any]] = []
    if sys.platform != "win32":
        return certs

    ps_script = (
        "$ErrorActionPreference = 'SilentlyContinue'; "
        "$certs = Get-ChildItem -Path Cert:\\CurrentUser\\My | ForEach-Object { "
        "  [PSCustomObject]@{ "
        "    Subject = $_.Subject; "
        "    Issuer = $_.Issuer; "
        "    NotAfter = $_.NotAfter.ToString('dd-MM-yyyy'); "
        "    FriendlyName = $_.FriendlyName; "
        "    Thumbprint = $_.Thumbprint "
        "  } "
        "}; "
        "if ($certs) { $certs | ConvertTo-Json -Compress } else { '[]' }"
    )

    try:
        proc = _safe_subprocess_run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4
        )
        if proc.returncode == 0 and proc.stdout.strip():
            raw = proc.stdout.strip()
            data = json.loads(raw)
            if isinstance(data, dict):
                data = [data]
            for item in data:
                subj = str(item.get("Subject") or "")
                iss = str(item.get("Issuer") or "")
                not_after = str(item.get("NotAfter") or "")
                friendly = str(item.get("FriendlyName") or "")

                cn = ""
                cn_m = re.search(r'CN=([^,]+)', subj, re.IGNORECASE)
                if cn_m:
                    cn = cn_m.group(1).strip()
                elif friendly:
                    cn = friendly
                else:
                    cn = subj.split(',')[0].strip()

                cf_m = CF_REGEX.search(subj) or CF_REGEX.search(cn)
                cf = cf_m.group(1).upper() if cf_m else ""

                certs.append({
                    "subject": subj,
                    "display_name": cn,
                    "issuer": iss,
                    "valid_until": not_after,
                    "cf": cf
                })
    except Exception:
        pass
    return certs


def _extract_certs_via_certutil() -> List[Dict[str, Any]]:
    """
    Interroga certutil.exe per enumerare i certificati dello store Personale utente (MY).
    Gestisce sia formati su singola linea che formati multi-riga indentati tipici di Windows in lingua italiana.
    """
    certs: List[Dict[str, Any]] = []
    if sys.platform != "win32":
        return certs

    try:
        proc = _safe_subprocess_run(
            ["certutil.exe", "-user", "-store", "my"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4
        )
        if proc.returncode == 0 and proc.stdout:
            blocks = re.split(r'={10,}\s*(?:Certificato|Certificate)\s*["\']?\w+["\']?\s*={10,}', proc.stdout, flags=re.IGNORECASE)
            for block in blocks:
                if not block.strip():
                    continue

                subj = ""
                iss = ""
                after = ""

                # Cerca Soggetto / Subject (sia su stessa riga sia indentato su riga successiva)
                subj_m = re.search(r'(?:Soggetto|Subject)\s*:\s*(.+)', block, re.IGNORECASE)
                if subj_m and subj_m.group(1).strip():
                    subj = subj_m.group(1).strip()
                else:
                    subj_multi = re.search(r'(?:Soggetto|Subject)\s*:\s*\r?\n\s+(.+)', block, re.IGNORECASE)
                    if subj_multi:
                        subj = subj_multi.group(1).strip()

                iss_m = re.search(r'(?:Emittente|Issuer)\s*:\s*(.+)', block, re.IGNORECASE)
                if iss_m and iss_m.group(1).strip():
                    iss = iss_m.group(1).strip()

                after_m = re.search(r'(?:Non dopo|NotAfter)\s*:\s*(.+)', block, re.IGNORECASE)
                if after_m:
                    after = format_expiry_date(after_m.group(1).strip().split()[0])

                if subj:
                    cn = ""
                    cn_m = re.search(r'CN=([^,]+)', subj, re.IGNORECASE)
                    if cn_m:
                        cn = cn_m.group(1).strip()
                    else:
                        cn = subj.split(',')[0].strip()

                    cf_m = CF_REGEX.search(subj) or CF_REGEX.search(cn)
                    cf = cf_m.group(1).upper() if cf_m else ""

                    certs.append({
                        "subject": subj,
                        "display_name": cn,
                        "issuer": iss,
                        "valid_until": after,
                        "cf": cf
                    })
    except Exception:
        pass

    return certs


def _extract_certs_via_scinfo() -> List[Dict[str, Any]]:
    """
    Ritorna lista vuota per evitare chiamate bloccanti a certutil -scinfo
    che possono bloccare il lettore smart card e interferire con il middleware (es. Bit4id).
    """
    return []


def _extract_certs_via_crypt32() -> List[Dict[str, Any]]:
    """
    Interroga il Windows Certificate Store tramite CryptoAPI (crypt32.dll)
    con puntatori a 64-bit sicuri.
    """
    certs: List[Dict[str, Any]] = []
    if sys.platform != "win32":
        return certs

    try:
        crypt32 = ctypes.windll.crypt32

        crypt32.CertOpenSystemStoreW.restype = wintypes.HANDLE
        crypt32.CertOpenSystemStoreW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR]

        crypt32.CertEnumCertificatesInStore.restype = ctypes.c_void_p
        crypt32.CertEnumCertificatesInStore.argtypes = [wintypes.HANDLE, ctypes.c_void_p]

        crypt32.CertCloseStore.restype = wintypes.BOOL
        crypt32.CertCloseStore.argtypes = [wintypes.HANDLE, wintypes.DWORD]

        crypt32.CertGetNameStringW.restype = wintypes.DWORD
        crypt32.CertGetNameStringW.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.LPWSTR,
            wintypes.DWORD
        ]

        hStore = crypt32.CertOpenSystemStoreW(None, "MY")
        if hStore:
            try:
                pCert = None
                while True:
                    pCert = crypt32.CertEnumCertificatesInStore(hStore, pCert)
                    if not pCert:
                        break

                    buf_subj = ctypes.create_unicode_buffer(512)
                    crypt32.CertGetNameStringW(pCert, 4, 0, None, buf_subj, 512)
                    disp_name = buf_subj.value.strip()

                    buf_iss = ctypes.create_unicode_buffer(512)
                    crypt32.CertGetNameStringW(pCert, 4, 1, None, buf_iss, 512)
                    iss_name = buf_iss.value.strip()

                    if disp_name:
                        cf_m = CF_REGEX.search(disp_name)
                        cf = cf_m.group(1).upper() if cf_m else ""
                        certs.append({
                            "display_name": disp_name,
                            "issuer": iss_name,
                            "cf": cf
                        })
            finally:
                crypt32.CertCloseStore(hStore, 0)
    except Exception:
        pass

    return certs


def _extract_certs_macos() -> List[Dict[str, Any]]:
    """
    Estrae i certificati personali digitali su macOS interrogando il Keychain di sistema
    (che espone nativamente i certificati delle smart card collegate via CryptoTokenKit/PCSC).
    """
    certs: List[Dict[str, Any]] = []
    if sys.platform != "darwin":
        return certs

    try:
        proc = _safe_subprocess_run(
            ["security", "find-certificate", "-a"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4
        )
        if proc.returncode == 0 and proc.stdout:
            raw = proc.stdout
            blocks = raw.split("keychain:")
            for b in blocks:
                if not b.strip():
                    continue

                disp = ""
                m_labl = re.search(r'"(?:labl|alis)"<blob>="([^"]+)"', b)
                if m_labl:
                    disp = m_labl.group(1).strip()

                m_cf = CF_REGEX.search(b)
                cf_val = m_cf.group(1).upper() if m_cf else ""

                if not disp and cf_val:
                    disp = cf_val

                if cf_val or (disp and len(disp.split()) >= 2):
                    certs.append({
                        "display_name": disp,
                        "issuer": "Smart Card Token (macOS Keychain)",
                        "valid_until": "--",
                        "cf": cf_val
                    })
    except Exception:
        pass

    return certs


def _extract_certs_linux() -> List[Dict[str, Any]]:
    """
    Estrae i certificati personali digitali su Linux interrogando il modulo PKCS#11 / OpenSC
    tramite pkcs11-tool o opensc-tool.
    """
    certs: List[Dict[str, Any]] = []
    if not sys.platform.startswith("linux"):
        return certs

    try:
        proc = _safe_subprocess_run(
            ["pkcs11-tool", "--list-objects", "--type", "cert"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4
        )
        if proc.returncode == 0 and proc.stdout:
            for block in proc.stdout.split("Certificate Object"):
                disp = ""
                m_label = re.search(r'label:\s*(.+)', block, re.IGNORECASE)
                if m_label:
                    disp = m_label.group(1).strip()
                m_cf = CF_REGEX.search(block) or (CF_REGEX.search(disp) if disp else None)
                cf_val = m_cf.group(1).upper() if m_cf else ""
                if cf_val or disp:
                    certs.append({
                        "display_name": disp or cf_val,
                        "issuer": "PKCS#11 Smart Card (Linux)",
                        "valid_until": "--",
                        "cf": cf_val
                    })
    except Exception:
        pass

    return certs


def get_cns_certificates() -> List[Dict[str, Any]]:
    """
    Estrae i certificati personali della Smart Card CNS in modo multipiattaforma:
    - Windows: Windows Certificate Store (CurrentUser\\My)
    - macOS: Apple Keychain / Security Framework (CryptoTokenKit)
    - Linux: PKCS#11 / OpenSC (libpcsclite)
    """
    if sys.platform == "win32":
        return get_cns_certificates_from_windows_store()
    elif sys.platform == "darwin":
        return _extract_certs_macos()
    else:
        return _extract_certs_linux()


def get_cns_certificates_from_windows_store() -> List[Dict[str, Any]]:
    r"""
    Estrae i certificati personali dal Windows Certificate Store (Cert:\\CurrentUser\\My)
    identificando quelli della Smart Card CNS (Autenticazione e Sottoscrizione).
    Usa una strategia a strati ad altissima affidabilità:
    1. PowerShell .NET (X509Store)
    2. Se vuoto, pulse/risveglio propagazione e secondo tentativo PowerShell
    3. certutil.exe -user -store my
    4. crypt32.dll (CryptoAPI)
    5. certutil.exe -scinfo (lettura diretta dalla carta)
    """
    # 1. Tentativo primario ad alta fedeltà tramite PowerShell
    certs = _extract_certs_via_powershell()

    # 2. Se non trova certificati, forza la propagazione della smart card e riprova
    if not certs:
        trigger_smartcard_propagation()
        time.sleep(0.3)
        certs = _extract_certs_via_powershell()

    # 3. Se ancora vuoto, certutil.exe
    if not certs:
        certs = _extract_certs_via_certutil()

    # 4. Fallback CryptoAPI
    if not certs:
        certs = _extract_certs_via_crypt32()

    # 5. Fallback estremo: scinfo diretto su smartcard
    if not certs:
        certs = _extract_certs_via_scinfo()

    return certs


def get_smartcard_status() -> SmartCardInfo:
    """
    Esegue una scansione completa del sistema e correla i dati della Smart Card:
    - Rilevamento hardware lettore e tessera inserita
    - Distinzione esatta:
        1. Lettore non connesso
        2. Lettore connesso, ma nessuna carta inserita
        3. Lettore connesso e Smart Card CNS inserita e riconosciuta
    - Riconoscimento certificato con Nominativo alfabetico (es. "ROMA ALESSIO")
    - Riconoscimento certificato con Codice Fiscale (es. "RMOLSS95H22C424O")
    - Data di scadenza formattata nel formato italiano 'gg-mm-aaaa'
    """
    readers, card_present = detect_pcsc_readers()

    info = SmartCardInfo()
    info.all_readers = readers
    info.card_present = card_present

    if readers:
        info.reader_name = readers[0]
        info.available = True

    # CASO 1: Nessun lettore hardware rilevato
    if not readers:
        info.available = False
        info.card_present = False
        info.cert_found = False
        info.status_msg = "⚪ Nessun lettore Smart Card rilevato. Collega il lettore USB."
        return info

    # CASO 2: Lettore hardware presente, ma nessuna smart card inserita nello slot
    if not card_present:
        info.card_present = False
        info.cert_found = False
        info.status_msg = f"🟡 Lettore Connesso ({info.reader_name}) — Nessuna Smart Card inserita"
        return info

    # CASO 3: Lettore connesso E smart card inserita: interroghiamo i certificati CNS
    certs = get_cns_certificates()

    if certs:
        info.cert_found = True
        info.available = True

        detected_names: List[str] = []
        detected_cfs: List[str] = []
        valid_until_dates: List[str] = []
        issuers: List[str] = []

        for c in certs:
            disp = c.get("display_name", "").strip()
            cf_val = c.get("cf", "").strip()
            v_until = c.get("valid_until", "").strip()
            iss = c.get("issuer", "").strip()

            if iss:
                issuers.append(iss)
            if v_until:
                valid_until_dates.append(format_expiry_date(v_until))

            if cf_val:
                detected_cfs.append(cf_val)

            # Cerca CF all'inizio di stringhe complesse come RMOLSS95H22C424O/7000...
            m_slash = re.search(r'([A-Z]{6}[0-9LMNPQRSTUV]{2}[A-EHLMPR-T][0-9LMNPQRSTUV]{2}[A-Z][0-9LMNPQRSTUV]{3}[A-Z])[/_]', disp, re.IGNORECASE)
            if m_slash:
                detected_cfs.append(m_slash.group(1).upper())

            # Display name alfabetico (Nome Cognome come ROMA ALESSIO)
            clean_disp = re.sub(r'[^a-zA-Z\s]', '', disp).strip()
            if len(clean_disp.split()) >= 2 and not any(k in disp.lower() for k in ["wudf", "microsoft", "ca", "localhost", "root", "user"]):
                detected_names.append(disp)

        # 1. Assegna il miglior nominativo alfabetico
        if detected_names:
            info.holder_name = detected_names[0]
        elif certs:
            first_disp = next((c.get("display_name") for c in certs if c.get("display_name")), "")
            if "/" in first_disp:
                info.holder_name = first_disp.split("/")[0].strip()
            else:
                info.holder_name = first_disp

        # 2. Assegna il Codice Fiscale correlato
        if detected_cfs:
            info.cf = detected_cfs[0]

        # Se il nominativo non c'è ancora ma abbiamo il CF, usa il CF
        if not info.holder_name and info.cf:
            info.holder_name = info.cf

        if valid_until_dates:
            info.valid_until = format_expiry_date(valid_until_dates[0])

        if issuers:
            info.issuer = issuers[0]

    # Formulazione del messaggio di stato per l'interfaccia grafica
    if info.cert_found and info.holder_name:
        cf_part = f" ({info.cf})" if info.cf and info.cf != info.holder_name else ""
        info.status_msg = f"🟢 CNS Riconosciuta: {info.holder_name}{cf_part}"
    elif info.cert_found:
        info.status_msg = "🟢 Certificato CNS Rilevato nel sistema"
    else:
        info.status_msg = f"🟢 Smart Card Inserita in {info.reader_name}"

    return info

    return info
