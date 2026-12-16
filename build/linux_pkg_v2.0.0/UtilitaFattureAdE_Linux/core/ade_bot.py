import os
import re
import sys
import json
import time
import queue
import base64
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from datetime import datetime, date
from typing import Optional, List, Dict, Any, Callable

import requests
from requests.adapters import HTTPAdapter

from playwright.sync_api import (
    sync_playwright,
    Browser,
    BrowserContext,
    Page,
    Download,
    TimeoutError as PlaywrightTimeoutError,
)

from core.browser_manager import (
    launch_browser_with_fallback,
    BrowserEngineInfo,
)
from core.config import LOG_DIR, log_to_file
from core.mkt_converter import MktPdfConverter, get_invoice_xml_bytes


class AdeAuthenticationError(RuntimeError):
    """Sollevata quando l'accesso con Fisconline / Entratel viene rifiutato."""
    pass


def sanitize_filename(name: str, max_len: int = 120) -> str:
    """Rimuove caratteri non validi per i nomi file su Windows."""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(name or "").strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("._ ")
    if not cleaned:
        cleaned = "fattura"
    return cleaned[:max_len]


class AdeFattureSession:
    """
    Sessione di automazione Playwright per il portale dell'Agenzia delle Entrate (AdE)
    dedicata alla consultazione e allo scaricamento in PDF delle Fatture Emesse e Ricevute.
    """

    LOGIN_URL = "https://iampe.agenziaentrate.gov.it/sam/UI/Login?realm=/agenziaentrate"
    PORTALE_HOME_URL = "https://portale.agenziaentrate.gov.it/PortaleWeb/home"
    CAMBIA_UTENZA_URL = "https://portale.agenziaentrate.gov.it/PortaleWeb/cambiautenza"
    ACCESSO_FATTURAZIONE_URL = "https://portale.agenziaentrate.gov.it/PortaleWeb/servizi/accesso/fatturazione"
    ACCESSO_FATTURAZIONE_ALT_URL = "https://portale.agenziaentrate.gov.it/PortaleWeb/servizi/accessoFatturazione"
    IVASERVIZI_CONS_HOME_URL = "https://ivaservizi.agenziaentrate.gov.it/cons/cons-web/home"
    IVASERVIZI_EMESSE_URL = "https://ivaservizi.agenziaentrate.gov.it/cons/cons-web/fatture/emesse"
    IVASERVIZI_RICEVUTE_URL = "https://ivaservizi.agenziaentrate.gov.it/cons/cons-web/fatture/ricevute"

    def __init__(
        self,
        log_callback: Optional[Callable[[str, str], None]] = None,
        progress_callback: Optional[Callable[[float, str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        company_select_callback: Optional[Callable[[List[Dict[str, str]]], str]] = None,
        target_cf_callback: Optional[Callable[[str], str]] = None,
    ):
        self.log_callback = log_callback or (lambda msg, lvl: print(f"[{lvl.upper()}] {msg}"))
        self.progress_callback = progress_callback or (lambda prog, text: None)
        self.cancel_event = cancel_event or threading.Event()
        self.company_select_callback = company_select_callback
        self.target_cf_callback = target_cf_callback

        self.playwright = None
        self.browser: Optional[Browser] = None
        self.browser_engine_info: Optional[BrowserEngineInfo] = None
        self.custom_browser_path: str = ""
        self.context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None
        self.is_logged_in = False
        self._cf_logged: str = ""
        self.active_piva: str = ""
        self.company_name: str = ""
        self.tipo_utenza: str = "Incaricato"
        self._captured_invoices_json: List[Dict[str, Any]] = []
        self._last_invoices_rows: List[Dict[str, Any]] = []
        self._period_cache: Dict[tuple, List[Dict[str, Any]]] = {}
        self._browser_period_key: Optional[tuple] = None

    def log(self, message: str, level: str = "info"):
        try:
            self.log_callback(message, level)
        except Exception:
            pass
        log_to_file(message, level.upper())

    def update_progress(self, progress: float, status_text: str):
        try:
            self.progress_callback(max(0.0, min(1.0, float(progress))), status_text)
        except Exception:
            pass

    def _check_cancel(self):
        if self.cancel_event and self.cancel_event.is_set():
            raise InterruptedError("Operazione interrotta dall'utente.")

    @property
    def is_alive(self) -> bool:
        try:
            return bool(self.browser and self.browser.is_connected() and self.page and not self.page.is_closed())
        except Exception:
            return False

    def cancel_active_operations(self):
        if self.cancel_event:
            self.cancel_event.set()

    def start_browser(self, headless: bool = False):
        self._check_cancel()
        if self.is_alive:
            return

        self.update_progress(0.05, "Avvio motore browser per Agenzia delle Entrate...")
        self.log("Inizializzazione browser Playwright...", "info")

        if not self.playwright:
            self.playwright = sync_playwright().start()

        browser, engine_info = launch_browser_with_fallback(
            self.playwright,
            headless=headless,
            custom_path=self.custom_browser_path,
            logger=self.log,
        )
        self.browser = browser
        self.browser_engine_info = engine_info

        self.context = self.browser.new_context(
            accept_downloads=True,
            viewport={"width": 1440, "height": 900},
            locale="it-IT",
        )

        # Blocca risorse pesanti inutili (immagini, font, media, tracker) per velocizzare il portale AdE
        def _route_filter(route):
            try:
                req = route.request
                rtype = req.resource_type
                u_low = req.url.lower()
                if rtype in ("image", "media", "font") or any(
                    trk in u_low for trk in ("google-analytics", "googletagmanager", "doubleclick", "analytics")
                ):
                    route.abort()
                    return
            except Exception:
                pass
            try:
                route.continue_()
            except Exception:
                pass

        self.context.route("**/*", _route_filter)
        self.page = self.context.new_page()
        self.page.set_default_timeout(20000)

        def _on_response(res):
            try:
                u = res.url.lower()
                if "cons-services" in u and res.status == 200:
                    ct = (res.headers.get("content-type") or "").lower()
                    if "json" in ct:
                        data = res.json()
                        self._try_capture_invoice_api(data, res.url)
            except Exception:
                pass

        self.page.on("response", _on_response)
        self.log(f"Browser avviato ({engine_info.engine_name}).", "success")

    def _try_capture_invoice_api(self, data: Any, url: str):
        """Cattura eventuali elenchi fatture dalle API REST di cons-services."""
        try:
            items = None
            if isinstance(data, list):
                items = data
            elif isinstance(data, dict):
                for key in ("fatture", "elencoFatture", "items", "dati", "content", "list", "results"):
                    if isinstance(data.get(key), list):
                        items = data[key]
                        break
            if items and isinstance(items, list) and len(items) > 0 and isinstance(items[0], dict):
                # Verifica che assomigli a una lista fatture
                sample_keys = " ".join(k.lower() for k in items[0].keys())
                if any(tok in sample_keys for tok in ("sdi", "fattura", "documento", "imponibile", "dataemissione")):
                    self._captured_invoices_json = items
        except Exception:
            pass

    def _wait_network_idle(self, timeout: int = 1500):
        try:
            self.page.wait_for_load_state("networkidle", timeout=timeout)
        except Exception:
            pass

    def _dismiss_modals_and_popups(self):
        selectors = [
            "button:has-text('Chiudi')",
            "button:has-text('Accetta')",
            "button:has-text('Ho capito')",
            ".modal button.close",
            "button[aria-label='Chiudi']",
            "button[aria-label='Close']",
        ]
        for sel in selectors:
            try:
                loc = self.page.locator(sel).first
                if loc.is_visible():
                    loc.click(timeout=1500)
                    self.page.wait_for_timeout(250)
            except Exception:
                pass

    def _detect_login_error(self) -> Optional[str]:
        try:
            err_selectors = [
                ".alert-danger",
                ".alert.alert-error",
                "#error-message",
                ".error-message",
                "[role='alert']",
                ".text-danger",
            ]
            for sel in err_selectors:
                locs = self.page.locator(sel).all()
                for loc in locs:
                    if loc.is_visible():
                        txt = loc.inner_text().strip()
                        if txt and len(txt) > 4 and "cookie" not in txt.lower():
                            return txt
        except Exception:
            pass
        return None

    def login(self, cf: str, password: str, pin: str):
        """Effettua l'accesso su iampe.agenziaentrate.gov.it con credenziali Fisconline / Entratel."""
        self._check_cancel()
        self._cf_logged = cf.strip().upper()
        self.update_progress(0.10, "Caricamento pagina di accesso Agenzia delle Entrate...")
        self.log(f"Navigazione verso {self.LOGIN_URL}...", "info")

        self.page.goto(self.LOGIN_URL, wait_until="domcontentloaded")

        self.update_progress(0.18, "Selezione accesso Fisconline / Entratel...")
        self.log("Selezione pannello credenziali Fisconline / Entratel...", "info")
        tab_fisconline = self.page.locator(
            '#tab-4, a[role="tab"]:has-text("Fisconline"), a[href="#tab-4"], a[aria-controls="tab-4"], [role="tab"]:has-text("Fisconline")'
        ).first
        tab_fisconline.wait_for(state="visible", timeout=15000)
        tab_fisconline.click()

        self.log("Inserimento credenziali (Codice Fiscale, Password, PIN)...", "info")
        inp_cf = self.page.locator("#username-fo-ent")
        inp_cf.wait_for(state="visible", timeout=15000)
        inp_cf.fill(self._cf_logged)
        self.page.fill("#password-fo-ent-1", password)
        self.page.fill("#pin-fo-ent", pin.strip())

        self._check_cancel()
        self.update_progress(0.28, "Invio credenziali di autenticazione...")
        btn_accedi = self.page.locator(
            '#tab-4 button:has-text("Accedi"), form:has(#username-fo-ent) button:has-text("Accedi"), button[type="submit"]:has-text("Accedi")'
        ).first
        btn_accedi.wait_for(state="visible", timeout=10000)
        btn_accedi.click()

        self.update_progress(0.36, "Verifica autenticazione e accesso ad Area Riservata...")
        t_start = time.time()
        while time.time() - t_start < 30.0:
            self._check_cancel()
            if self.page.is_closed():
                raise InterruptedError("La finestra del browser è stata chiusa.")

            curr_url = self.page.url
            if "PortaleWeb/home" in curr_url or "portale.agenziaentrate.gov.it" in curr_url or "ivaservizi" in curr_url:
                self.is_logged_in = True
                try:
                    self.page.locator("text=Ciao,").first.wait_for(state="visible", timeout=4000)
                    body_txt = self.page.inner_text("body")
                    m_name = re.search(r"Ciao,\s*([^\n\r]+)", body_txt, re.IGNORECASE)
                    if m_name and not self.company_name:
                        self.company_name = m_name.group(1).strip()
                except Exception:
                    pass
                self.log("Autenticazione Fisconline completata con successo!", "success")
                return

            err_msg = self._detect_login_error()
            if err_msg:
                self.log(f"Autenticazione rifiutata da Agenzia delle Entrate: {err_msg}", "error")
                raise AdeAuthenticationError(f"Parametri di accesso non corretti:\n{err_msg}")

            self.page.wait_for_timeout(200)

        if "iampe.agenziaentrate.gov.it" in self.page.url.lower():
            err_msg = self._detect_login_error()
            if err_msg:
                raise AdeAuthenticationError(err_msg)
            raise AdeAuthenticationError(
                "Accesso non riuscito: verifica che Codice Fiscale, Password e PIN Fisconline siano corretti."
            )

        raise RuntimeError("Timeout durante il login AdE. Verifica la connessione di rete e le credenziali.")

    def login_cns(self, timeout: float = 120.0):
        """
        Effettua l'accesso su iampe.agenziaentrate.gov.it tramite Smart Card / CNS.
        Naviga sulla pagina di accesso, attiva la scheda CNS e avvia l'handshake mTLS.
        L'utente inserisce il PIN nella finestra di dialogo nativa del middleware/sistema (es. Bit4id PKI Manager).
        """
        self._check_cancel()
        self.update_progress(0.10, "Caricamento pagina di accesso CNS Agenzia delle Entrate...")
        self.log(f"Navigazione verso {self.LOGIN_URL} per autenticazione CNS...", "info")

        try:
            from core.smartcard_detector import detect_pcsc_readers, get_smartcard_status
            readers, card_present = detect_pcsc_readers(allow_pnp_fallback=False)
            self.log(f"[Diagnostica CNS] Lettori rilevati: {readers} | Tessera inserita: {card_present}", "info")
            if not card_present:
                raise AdeAuthenticationError(
                    "Nessuna Smart Card rilevata nello slot del lettore. Inserisci la tessera CNS e riprova."
                )

            sc_info = get_smartcard_status()
            if not sc_info.cert_found:
                self.log("[Diagnostica CNS] Certificato non ancora nello store Windows: attesa propagazione...", "info")
                for _ in range(6):
                    self._check_cancel()
                    time.sleep(0.5)
                    sc_info = get_smartcard_status()
                    if sc_info.cert_found:
                        break
            self.log(
                f"[Diagnostica CNS] Certificato trovato: {sc_info.cert_found} | Titolare: '{sc_info.holder_name}' | CF: '{sc_info.cf}'",
                "info",
            )
        except Exception as e:
            if isinstance(e, (AdeAuthenticationError, InterruptedError)):
                raise
            self.log(f"[Diagnostica CNS] Errore verifica preliminare smart card: {e}", "warning")

        last_net_failure = {"url": "", "error": "", "time": 0.0}

        def _on_request_failed(req):
            if any(k in req.url for k in ["cns.agenziaentrate.gov.it", "iampe", "sam/UI"]):
                err = str(req.failure)
                last_net_failure["url"] = req.url
                last_net_failure["error"] = err
                last_net_failure["time"] = time.time()
                self.log(f"[Rete AdE FALLITA] {req.method} {req.url} — Errore: {err}", "warning")

        def _on_response(resp):
            if any(k in resp.url for k in ["cns.agenziaentrate.gov.it", "sam/UI", "portale"]):
                self.log(f"[Rete AdE Risposta] HTTP {resp.status} da {resp.url}", "info")

        try:
            self.page.on("requestfailed", _on_request_failed)
            self.page.on("response", _on_response)
        except Exception:
            pass

        self.page.goto(self.LOGIN_URL, wait_until="domcontentloaded")

        self.update_progress(0.20, "Selezione accesso Smart Card / CNS...")
        self.log("Selezione pannello autenticazione Smart Card / CNS...", "info")

        tab_cns = self.page.locator(
            '#tab-3, a[role="tab"]:has-text("CNS"), a[href="#tab-3"], a[aria-controls="tab-3"], '
            '[role="tab"]:has-text("CNS"), [role="tab"]:has-text("Smart Card")'
        ).first

        tab_found = False
        try:
            tab_cns.wait_for(state="visible", timeout=10000)
            tab_cns.click()
            tab_found = True
        except Exception:
            alt_cns = self.page.locator('a:has-text("CNS"), button:has-text("CNS")').first
            try:
                if alt_cns.is_visible():
                    alt_cns.click()
                    tab_found = True
            except Exception:
                pass

        self._check_cancel()
        self.page.wait_for_timeout(400)

        try:
            self.page.bring_to_front()
        except Exception:
            pass

        pin_watcher = None
        try:
            from core.pin_dialog_helper import PinDialogWatcher
            pin_watcher = PinDialogWatcher(logger=self.log)
            pin_watcher.start()
        except Exception as e_pw:
            self.log(f"[Diagnostica CNS] Avvio PinDialogWatcher: {e_pw}", "debug")

        btn_cns = self.page.locator(
            '#tab-3 button:has-text("Entra con CNS"), #tab-3 button[type="submit"], '
            'button:has-text("Entra con CNS"), #tab-3 button:has-text("Accedi"), '
            '#tab-3 a:has-text("Accedi"), a:has-text("Entra con CNS"), '
            'button:has-text("Accedi con CNS"), button[type="submit"]:has-text("Accedi")'
        ).first

        try:
            if btn_cns.is_visible():
                self.update_progress(0.28, "Inoltro richiesta autenticazione Smart Card...")
                self.log("Click sul pulsante 'Entra con CNS' in corso...", "info")
                btn_cns.click(no_wait_after=True)
            elif not tab_found:
                self.log("[Diagnostica CNS] Fallback navigazione diretta a cns.agenziaentrate.gov.it...", "warning")
                try:
                    self.page.goto("https://cns.agenziaentrate.gov.it/pi", wait_until="commit", timeout=15000)
                except Exception as e:
                    self.log(f"[Diagnostica CNS] Errore goto gateway fallback: {e}", "warning")
        except Exception as e:
            self.log(f"[Diagnostica CNS] Errore click 'Entra con CNS': {e}", "error")

        self.update_progress(0.35, "In attesa di autenticazione Smart Card (inserire il PIN se richiesto a video)...")
        self.log("In attesa dell'inserimento del PIN Smart Card (Bit4id / Windows)...", "info")

        t_start = time.time()
        last_log_t = 0.0
        last_retry_t = 0.0
        retry_count = 0

        try:
            while time.time() - t_start < timeout:
                self._check_cancel()
                if self.page.is_closed():
                    raise InterruptedError("La finestra del browser è stata chiusa.")

                try:
                    curr_url = self.page.url.lower()
                except Exception:
                    curr_url = ""

                now = time.time()
                elapsed = int(now - t_start)

                if any(k in curr_url for k in [
                    "portale.agenziaentrate.gov.it",
                    "portaleweb/home",
                    "cambiautenza",
                    "ivaservizi",
                    "scelta-utenza",
                    "scelta_utenza",
                    "sceltautenza",
                    "serviziprecompilata",
                    "cassetto_fiscale",
                ]):
                    self.is_logged_in = True
                    self.log("Autenticazione Smart Card / CNS completata con successo!", "success")
                    try:
                        from core.smartcard_detector import get_smartcard_status
                        sc_st = get_smartcard_status()
                        if sc_st.cf:
                            self._cf_logged = sc_st.cf.upper()
                    except Exception:
                        pass
                    return

                is_error_page = "chrome-error" in curr_url or "chromewebdata" in curr_url
                has_net_timeout = (now - last_net_failure["time"] < 6.0) and (
                    "err_timed_out" in last_net_failure["error"].lower()
                    or "err_connection" in last_net_failure["error"].lower()
                )
                if (is_error_page or has_net_timeout) and (now - last_retry_t >= 4.0):
                    last_retry_t = now
                    retry_count += 1
                    self.log(
                        f"[Recupero CNS #{retry_count}] Timeout handshake durante inserimento PIN: finalizzazione connessione...",
                        "warning",
                    )
                    self.update_progress(0.40, "PIN inserito: finalizzazione sessione protetta AdE...")
                    recovered = False
                    try:
                        self.page.reload(wait_until="commit", timeout=12000)
                        recovered = True
                    except Exception:
                        pass
                    if not recovered or ("chrome-error" in self.page.url.lower() or "chromewebdata" in self.page.url.lower()):
                        try:
                            self.page.goto(self.LOGIN_URL, wait_until="domcontentloaded", timeout=15000)
                            t3 = self.page.locator('#tab-3, a[role="tab"]:has-text("CNS"), a:has-text("CNS")').first
                            if t3.is_visible(timeout=5000):
                                t3.click()
                                self.page.wait_for_timeout(300)
                            b3 = self.page.locator('#tab-3 button:has-text("Entra con CNS"), #tab-3 button[type="submit"], button:has-text("Entra con CNS")').first
                            if b3.is_visible(timeout=5000):
                                b3.click(no_wait_after=True)
                        except Exception:
                            pass

                if now - last_log_t >= 4.0:
                    last_log_t = now
                    self.log(f"[CNS Watchdog - {elapsed}s] URL: {curr_url}", "info")

                if "cns.agenziaentrate.gov.it" in curr_url:
                    try:
                        err_elem = self.page.locator('#error-page, h2:has-text("errore durante l\'accesso con CNS")').first
                        if err_elem.is_visible():
                            raise AdeAuthenticationError(
                                "L'Agenzia delle Entrate ha segnalato che la Smart Card (CNS) non è stata letta.\n"
                                "Verifica che la carta sia inserita nel lettore e che i dati siano riconosciuti prima di accedere."
                            )
                    except AdeAuthenticationError:
                        raise
                    except Exception:
                        pass

                if "iampe" in curr_url or "login" in curr_url:
                    err_msg = self._detect_login_error()
                    if err_msg:
                        raise AdeAuthenticationError(f"Errore autenticazione Smart Card CNS:\n{err_msg}")

                self.page.wait_for_timeout(300)
        finally:
            if pin_watcher:
                try:
                    pin_watcher.stop()
                except Exception:
                    pass

        raise AdeAuthenticationError(
            "Timeout durante l'autenticazione CNS.\n"
            "Verifica che il lettore sia connesso, che la smart card sia inserita "
            "e che il PIN corretto sia stato digitato nella finestra di sistema."
        )

    def seleziona_utenza_lavoro(self, piva: Optional[str] = "", tipo_utenza: str = "Incaricato") -> str:
        """
        Imposta l'utenza di lavoro sull'azienda target (Incaricato per P.IVA o Utenza diretta).
        Restituisce la P.IVA/CF azienda effettivamente impostata.
        """
        self._check_cancel()
        piva_clean = (piva or "").strip()

        self.update_progress(0.45, "Verifica profilo utenza (Incaricato vs Utenza diretta)...")
        self.log("Verifica profilo utenza di lavoro...", "info")

        try:
            body_text = self.page.inner_text("body")
            match_piva = re.search(r"operando per conto di[^\d]*(\d{11})", body_text, re.IGNORECASE)
            if match_piva:
                detected = match_piva.group(1)
                if not piva_clean or piva_clean == detected:
                    piva_clean = detected
                    self.active_piva = piva_clean
                    self.tipo_utenza = "Incaricato"
                    self.log(f"Utenza di lavoro incaricata già attiva per {piva_clean}.", "success")
                    return piva_clean
        except Exception:
            pass

        self.log("Verifica ruoli / incarichi su 'Cambia utenza di lavoro'...", "info")
        try:
            self.page.goto(self.CAMBIA_UTENZA_URL, wait_until="domcontentloaded", timeout=15000)
            self.page.wait_for_timeout(1200)
        except Exception as e:
            self.log(f"Accesso rapido a cambiautenza: {e}", "debug")

        curr_url = self.page.url.lower()
        if "cambiautenza" not in curr_url:
            self.log("Nessuna schermata cambiautenza: utenza diretta rilevata.", "info")
            self.tipo_utenza = "Me stesso"
            self.active_piva = piva_clean or self._cf_logged
            return self.active_piva

        radio_incaricato = self.page.locator(
            "label:has-text('Incaricato'), input[type='radio'][value*='incaricato'], input[type='radio'][id*='incaricato'], [role='radio']:has-text('Incaricato')"
        ).first

        has_incaricato = False
        try:
            if radio_incaricato.is_visible() or radio_incaricato.count() > 0:
                has_incaricato = True
            else:
                radio_incaricato.wait_for(state="visible", timeout=3500)
                has_incaricato = True
        except Exception:
            has_incaricato = radio_incaricato.count() > 0

        if has_incaricato:
            self.tipo_utenza = "Incaricato"
            try:
                radio_incaricato.click()
                self.page.wait_for_timeout(700)
            except Exception:
                pass
        else:
            select_present = self.page.locator("select").first
            if select_present.count() == 0:
                self.log("Account identificato come UTENZA DIRETTA (Me stesso).", "info")
                self.tipo_utenza = "Me stesso"
                self.active_piva = piva_clean or self._cf_logged
                return self.active_piva

        select_elem = self.page.locator("select").first
        try:
            select_elem.wait_for(state="visible", timeout=5000)
        except Exception:
            return piva_clean or self._cf_logged

        options = select_elem.locator("option").all()
        delegated_options = []
        for opt in options:
            val = (opt.get_attribute("value") or "").strip()
            txt = opt.inner_text().strip()
            cand = val or txt
            if cand and not any(ign in cand.lower() for ign in ["seleziona", "scegli", "---"]):
                num_match = re.search(r"\b\d{11}\b", cand)
                if num_match or (cand != self._cf_logged and self._cf_logged not in cand):
                    piva_num = num_match.group(0) if num_match else cand
                    delegated_options.append({"value": val, "text": txt, "piva": piva_num})

        if not delegated_options:
            self.tipo_utenza = "Me stesso"
            self.active_piva = self._cf_logged
            try:
                self.page.goto(self.PORTALE_HOME_URL, wait_until="domcontentloaded", timeout=12000)
            except Exception:
                pass
            return self.active_piva

        chosen_item = None
        if piva_clean and re.fullmatch(r"\d{11}", piva_clean):
            for item in delegated_options:
                if piva_clean == item["piva"] or piva_clean in item["value"] or piva_clean in item["text"]:
                    chosen_item = item
                    break

        if not chosen_item:
            if len(delegated_options) == 1:
                chosen_item = delegated_options[0]
            elif self.company_select_callback:
                chosen_val = self.company_select_callback(delegated_options)
                for item in delegated_options:
                    if item["value"] == chosen_val or item["piva"] == chosen_val or item["text"] == chosen_val:
                        chosen_item = item
                        break
            if not chosen_item:
                chosen_item = delegated_options[0]

        select_elem.select_option(value=chosen_item["value"])
        select_elem.dispatch_event("change")
        piva_clean = chosen_item["piva"]
        self.active_piva = piva_clean
        raw_comp = chosen_item["text"] or piva_clean
        clean_comp = re.sub(r"^\s*\d{11}\s*[-–:]\s*", "", raw_comp).strip()
        self.company_name = clean_comp or raw_comp
        self.tipo_utenza = "Incaricato"
        self.log(f"Azienda di lavoro impostata: {piva_clean} ({chosen_item['text']})", "success")

        btn_conferma = self.page.locator("button:has-text('Conferma'), input[type='submit'][value*='Conferma']").first
        if btn_conferma.is_visible():
            btn_conferma.click()
            try:
                self.page.wait_for_url(lambda u: "home" in u, timeout=12000)
            except Exception:
                pass
        self._dismiss_modals_and_popups()
        return piva_clean

    def apri_sezione_fatture_e_corrispettivi(self, piva: str = "", tipo_utenza: str = "Incaricato"):
        """
        Segue esattamente il flusso mostrato nel portale AdE:
        1. Fatturazione elettronica (/PortaleWeb/servizi/accesso/fatturazione)
        2. Click su 'Accedi' nella scheda 'Fatture e corrispettivi'
        3. Eventuale Wizard IvaServizi
        4. Click su 'Fatture elettroniche e altri dati IVA' sotto 'Consultazione'
        """
        self._check_cancel()
        piva_target = (piva or self.active_piva or "").strip()
        self.update_progress(0.55, "Accesso a 'Fatturazione elettronica' -> 'Fatture e corrispettivi'...")
        self.log("Apertura sezione Fatturazione Elettronica...", "info")

        self.page.goto(self.ACCESSO_FATTURAZIONE_ALT_URL, wait_until="domcontentloaded")
        self._dismiss_modals_and_popups()
        self.page.wait_for_timeout(1500)

        # Se il portale ha reindirizzato alla home, clicca su 'Fatturazione elettronica' come nel portale web
        if "fatturazione" not in self.page.url.lower():
            try:
                link_fe = self.page.locator("a:has-text('Fatturazione elettronica'), div:has-text('Fatturazione elettronica') >> xpath=ancestor-or-self::a[1]").first
                if link_fe.is_visible():
                    link_fe.click()
                    self.page.wait_for_timeout(1500)
            except Exception:
                pass
        if "fatturazione" not in self.page.url.lower():
            self.page.goto(self.ACCESSO_FATTURAZIONE_URL, wait_until="domcontentloaded")
            self.page.wait_for_timeout(1500)

        # Seleziona la card 'Fatture e corrispettivi' (escludendo 'Le tue fatture' B2C)
        card_fc = self.page.locator(
            "div.card, [data-testid='card-container'], div[class*='card']"
        ).filter(has=self.page.locator("h2, h3, h4, [data-testid='card-title']", has_text=re.compile(r"corrispettivi", re.IGNORECASE))).first

        btn_accedi_fe = None
        if card_fc.count() > 0:
            cand = card_fc.locator("button:has-text('Accedi'), a:has-text('Accedi'), button[type='submit']").first
            if cand.count() > 0:
                btn_accedi_fe = cand

        if not btn_accedi_fe or btn_accedi_fe.count() == 0:
            all_btns = self.page.locator("button:has-text('Accedi'), a:has-text('Accedi')").all()
            for b in all_btns:
                txt_c = b.evaluate("el => el.closest('.card, div') ? el.closest('.card, div').innerText : ''")
                if "le tue fatture" not in txt_c.lower() and ("corrispettivi" in txt_c.lower() or "partita iva" in txt_c.lower()):
                    btn_accedi_fe = b
                    break
            if not btn_accedi_fe and all_btns:
                btn_accedi_fe = all_btns[-1]

        if not btn_accedi_fe or btn_accedi_fe.count() == 0:
            btn_accedi_fe = self.page.locator("button:has-text('Accedi'), a:has-text('Accedi')").first

        btn_accedi_fe.wait_for(state="visible", timeout=20000)
        self.log("Click su 'Accedi' (Fatture e corrispettivi)...", "info")
        try:
            btn_accedi_fe.click()
        except Exception:
            btn_accedi_fe.click(force=True)

        # Attendi apertura di IvaServizi (con retry click ogni 5s per idratazione React)
        t_start = time.time()
        last_retry = time.time()
        reached = False
        while time.time() - t_start < 40.0:
            self._check_cancel()
            for p in self.context.pages:
                try:
                    u = p.url.lower()
                    if ("ivaservizi" in u or "cons-web" in u) and "fattureweb" not in u:
                        self.page = p
                        self.page.bring_to_front()
                        reached = True
                        break
                except Exception:
                    pass
            if reached:
                break
            if time.time() - last_retry >= 5.0:
                last_retry = time.time()
                try:
                    if btn_accedi_fe.is_visible():
                        btn_accedi_fe.click(force=True)
                except Exception:
                    pass
            time.sleep(0.4)

        if not reached:
            raise RuntimeError("Impossibile raggiungere il portale IvaServizi.")

        try:
            self.page.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception:
            pass
        self.page.wait_for_timeout(1200)

        # Gestione eventuale Wizard utenza di lavoro su IvaServizi
        self._handle_ivaservizi_wizard(piva_target, tipo_utenza)

        # Rileva Partita IVA / Denominazione attiva dalla testata di IvaServizi se disponibile
        try:
            body_txt = self.page.inner_text("body")
            m_conto = re.search(r"per conto di:\s*([^\n]+)", body_txt, re.IGNORECASE)
            if m_conto:
                denom_h = m_conto.group(1).strip()
                if denom_h and not re.fullmatch(r"\d{11}", denom_h):
                    self.company_name = denom_h
            m_piva = re.search(r"Partita\s*IVA\s*(\d{11})|Per conto di:[^\d]*(\d{11})", body_txt, re.IGNORECASE)
            if m_piva:
                det = m_piva.group(1) or m_piva.group(2)
                if det:
                    self.active_piva = det
        except Exception:
            pass

        # Se siamo sulla home di IvaServizi (/ser/istradamento/#/web/home), clicca su 'Fatture elettroniche e altri dati IVA'
        self.update_progress(0.75, "Accesso a 'Fatture elettroniche e altri dati IVA'...")
        if "cons-web" not in self.page.url.lower():
            link_cons = self.page.locator(
                "a:has-text('Fatture elettroniche e altri dati IVA'), button:has-text('Fatture elettroniche e altri dati IVA')"
            ).first
            try:
                link_cons.wait_for(state="visible", timeout=8000)
                link_cons.scroll_into_view_if_needed()
                self.log("Click su 'Fatture elettroniche e altri dati IVA'...", "info")
                link_cons.click()
            except Exception:
                if "instradamento" in self.page.url.lower():
                    raise RuntimeError(
                        "Il profilo selezionato non dispone del servizio 'Fatture elettroniche e altri dati IVA' "
                        "(consultazione singola). Verifica la delega o seleziona 'Delega diretta' / 'Me stesso'."
                    )
                self.log("Navigazione diretta a cons-web/home...", "info")
                self.page.goto(self.IVASERVIZI_CONS_HOME_URL, wait_until="domcontentloaded", timeout=20000)

            t_cons = time.time()
            while time.time() - t_cons < 25.0:
                self._check_cancel()
                if "cons-web" in self.page.url.lower():
                    break
                time.sleep(0.3)

        self._wait_network_idle(2000)
        self.page.wait_for_timeout(800)

        # Se company_name manca o è solo P.IVA/CF (es. selezione dal Wizard), recupera la denominazione completa da cons-services/rs/anagrafica
        curr_cn = (self.company_name or "").strip()
        if (
            not curr_cn
            or re.fullmatch(r"\d{11}|[A-Z0-9]{16}", curr_cn.upper())
            or curr_cn.lower() in ("delegato per singolo soggetto", "funzionalità massive")
        ):
            try:
                anag = self.page.evaluate("""async () => {
                    const h = {};
                    ['x-appl', 'x-b2bcookie', 'x-token'].forEach(k => {
                        const v = window.localStorage.getItem(k);
                        if (v) h[k] = v;
                    });
                    const r = await fetch('/cons/cons-services/rs/anagrafica?v=' + Date.now(), { headers: h });
                    return r.ok ? await r.json() : null;
                }""")
                if isinstance(anag, dict):
                    denom = (anag.get("denominazione") or anag.get("denominazione_cognomenome") or "").strip()
                    if denom:
                        self.company_name = denom
                        self.log(f"Denominazione azienda rilevata: {denom}", "info")
            except Exception:
                pass

        self.log("Accesso a 'Fatture elettroniche e altri dati IVA' completato.", "success")

    def _handle_ivaservizi_wizard(self, piva_target: str, tipo_utenza: str):
        """Gestisce l'eventuale wizard di configurazione utenza su IvaServizi."""
        curr_url = self.page.url.lower()
        is_wizard = (
            "wizard" in curr_url
            or self.page.locator("text='Configura l\\'utenza di lavoro'").is_visible()
            or self.page.locator("#tipoutenza-0, #tipoutenza-1, input[name='tipoutenza']").is_visible()
        )
        if not is_wizard:
            return

        self.log("Rilevato Wizard configurazione utenza su IvaServizi...", "info")
        self.update_progress(0.65, "Configurazione utenza di lavoro su IvaServizi...")

        # Attendi che Angular completi il caricamento del Wizard (scomparsa di 'Caricamento in corso...')
        try:
            self.page.locator(
                "#tipoutenza-0, #tipoutenza-1, input[name='tipoutenza'], select:visible, button:has-text('Procedi'):visible, button:has-text('Conferma'):visible"
            ).first.wait_for(state="visible", timeout=15000)
        except Exception:
            pass

        effettivo_tipo = getattr(self, "tipo_utenza", tipo_utenza)
        is_incaricato = effettivo_tipo.lower() == "incaricato"

        try:
            radios_s1 = self.page.locator("input[name='tipoutenza']:visible").all()
            if len(radios_s1) > 1 and self.company_select_callback:
                label_map = {
                    "mestesso": "Me stesso — Il soggetto opera per se stesso",
                    "delegadiretta": "Delega diretta — Opera in nome proprio per conto del delegante",
                    "intermediarionondelegato": "Intermediario non delegato — Art. 3, comma 3 (CF soggetto)",
                    "incaricato": "Incaricato",
                }
                s1_opts: List[Dict[str, str]] = []
                for r in radios_s1:
                    r_val = (r.get_attribute("value") or "").strip()
                    r_id = (r.get_attribute("id") or "").strip()
                    nice = label_map.get(r_val.lower(), r_val or r_id)
                    s1_opts.append({"value": r_val, "text": nice, "piva": "", "radio_id": r_id})

                self.log(f"Rilevate {len(s1_opts)} utenze di lavoro nel wizard: richiesta scelta utente...", "info")
                chosen_u = self.company_select_callback(s1_opts)
                target_opt = next((o for o in s1_opts if chosen_u in (o["value"], o["text"])), s1_opts[0])
                if target_opt.get("radio_id"):
                    self.page.locator(f"#{target_opt['radio_id']}").check(force=True)
                else:
                    self.page.locator(f"input[name='tipoutenza'][value='{target_opt['value']}']").first.check(force=True)
                self.tipo_utenza = target_opt["text"]
            elif is_incaricato:
                radio = self.page.locator("#tipoutenza-1, input[name='tipoutenza'][value='incaricato']").first
                if radio.count() > 0:
                    radio.check(force=True)
                else:
                    self.page.locator("label:has-text('Incaricato')").first.click()
            else:
                radio = self.page.locator("#tipoutenza-0, input[name='tipoutenza'][value='meStesso']").first
                if radio.count() > 0:
                    radio.check(force=True)
                else:
                    lbl_me = self.page.locator("label:has-text('Me stesso')").first
                    if lbl_me.is_visible():
                        lbl_me.click(timeout=3000)

            btn_proc = self.page.locator("button:has-text('Procedi'):visible, button[type='submit']:visible").first
            if btn_proc.is_visible():
                btn_proc.click()
                self.page.wait_for_timeout(800)
        except Exception as e:
            self.log(f"Avviso step 1 wizard: {e}", "debug")

        # Step 2: eventuale inserimento CF soggetto (intermediario) oppure scelta P.IVA (<select> / radio)
        def _try_fill_cf_input() -> bool:
            inp_cf = self.page.locator("input#cf:visible, input[name='cf']:visible").first
            if inp_cf.count() > 0 and inp_cf.is_visible():
                self.log("Rilevato campo 'Codice fiscale del soggetto per cui operare'...", "info")
                cand_cf = (piva_target or "").strip().upper()
                is_valid_target = bool(
                    re.fullmatch(r"\d{11}|[A-Z]{6}\d{2}[A-Z]\d{2}[A-Z]\d{3}[A-Z]", cand_cf)
                    and cand_cf != (self._cf_logged or "").upper()
                )
                target_cf = cand_cf if is_valid_target else ""
                if not target_cf and self.target_cf_callback:
                    target_cf = (self.target_cf_callback(
                        "Inserisci il Codice Fiscale (o Partita IVA) del soggetto per cui operare:"
                    ) or "").strip().upper()
                if not target_cf:
                    raise AdeAuthenticationError("Codice fiscale del soggetto per cui operare non inserito.")

                inp_cf.fill(target_cf)
                inp_cf.dispatch_event("input")
                inp_cf.dispatch_event("change")
                self.active_piva = target_cf
                self.page.wait_for_timeout(300)

                btn_p = self.page.locator("button:has-text('Procedi'):visible, button[type='submit']:visible, a:has-text('Procedi'):visible").first
                if btn_p.is_visible():
                    btn_p.click()
                    self.page.wait_for_timeout(800)
                return True
            return False

        try:
            try:
                self.page.locator(
                    "select, [role='combobox'], input#cf:visible, input[name='cf']:visible, "
                    "text='SCEGLI PARTITA IVA', text='SCEGLI PER CHI OPERARE', button:has-text('Conferma'):visible"
                ).first.wait_for(state="attached", timeout=10000)
            except Exception:
                pass

            handled_cf = _try_fill_cf_input()
            if handled_cf:
                select_elem = None
                is_conf_ready = True
                has_step_select = False
            else:
                select_elem = self.page.locator("select, [role='combobox']").first
                is_conf_ready = False
                try:
                    is_conf_ready = self.page.locator("button:has-text('Conferma'):visible").first.is_visible()
                except Exception:
                    pass
                has_step_select = False
                try:
                    if select_elem.count() > 0 and not is_conf_ready:
                        select_elem.wait_for(state="attached", timeout=5000)
                        has_step_select = True
                    elif select_elem.is_visible():
                        has_step_select = True
                except Exception:
                    has_step_select = (select_elem.count() > 0)

            if has_step_select:
                # Attendi popolamento asincrono delle <option> da Angular
                for _ in range(25):
                    opts = select_elem.locator("option").all()
                    if len(opts) > 1:
                        has_real_opts = any(
                            (o.inner_text().strip() or o.get_attribute("value"))
                            and not any(ign in o.inner_text().lower() for ign in ["scegli", "seleziona", "---"])
                            for o in opts
                        )
                        if has_real_opts:
                            break
                    self.page.wait_for_timeout(200)

                options = select_elem.locator("option").all()
                valid = []
                for opt in options:
                    val = (opt.get_attribute("value") or "").strip()
                    txt = opt.inner_text().strip()
                    cand = val or txt
                    if cand and not any(ign in cand.lower() for ign in ["scegli", "seleziona", "---"]):
                        m = re.search(r"\b\d{11}\b", cand)
                        valid.append({"value": val or cand, "text": txt or cand, "piva": m.group(0) if m else cand})

                chosen = None
                if piva_target:
                    for item in valid:
                        if piva_target in item["piva"] or piva_target in item["text"]:
                            chosen = item
                            break
                if not chosen and len(valid) > 1 and self.company_select_callback:
                    self.log(f"Rilevate {len(valid)} Partite IVA nel wizard: richiesta selezione utente...", "info")
                    c_val = self.company_select_callback(valid)
                    for item in valid:
                        if c_val in (item["value"], item["piva"], item["text"]):
                            chosen = item
                            break
                if not chosen and valid:
                    chosen = valid[0]

                if chosen:
                    select_elem.select_option(value=chosen["value"])
                    select_elem.dispatch_event("change")
                    self.active_piva = chosen["piva"]
                    raw_comp = chosen["text"] or chosen["piva"]
                    clean_comp = re.sub(r"^\s*\d{11}\s*[-–:]\s*", "", raw_comp).strip()
                    if clean_comp:
                        self.company_name = clean_comp
                    self.page.wait_for_timeout(400)

                btn_proc2 = self.page.locator("button:has-text('Procedi'):visible, button[type='submit']:visible, a:has-text('Procedi'):visible").first
                if btn_proc2.is_visible():
                    btn_proc2.click()
                    self.page.wait_for_timeout(800)
            elif not is_conf_ready:
                radios_piva = self.page.locator("input[type='radio']:visible:not([name='tipoutenza']), [role='radio']:visible").all()
                if radios_piva:
                    self.log(f"Rilevati {len(radios_piva)} radio button per selezione utenza/P.IVA nel wizard...", "info")
                    radio_options = []
                    for r in radios_piva:
                        val = (r.get_attribute("value") or "").strip()
                        r_id = (r.get_attribute("id") or "").strip()
                        txt = ""
                        if r_id:
                            lbl = self.page.locator(f"label[for='{r_id}']").first
                            if lbl.count() > 0:
                                txt = lbl.inner_text().strip()
                        if not txt:
                            txt = r.evaluate("el => el.parentElement ? el.parentElement.innerText.trim() : ''")
                        cand = val or txt
                        num_m = re.search(r"\b\d{11}\b", cand)
                        p_num = num_m.group(0) if num_m else cand
                        radio_options.append({
                            "value": val or p_num,
                            "text": txt or p_num,
                            "piva": p_num,
                            "radio_id": r_id,
                        })

                    chosen_radio_val = None
                    if len(radio_options) > 1 and self.company_select_callback:
                        self.log(f"Apertura finestra di scelta per {len(radio_options)} opzioni Partita IVA...", "info")
                        chosen_radio_val = self.company_select_callback(radio_options)
                    if not chosen_radio_val and radio_options:
                        chosen_radio_val = radio_options[0]["value"]

                    for ropt in radio_options:
                        if chosen_radio_val in (ropt["value"], ropt["piva"], ropt["text"]):
                            self.active_piva = ropt["piva"]
                            raw_comp = ropt["text"] or ropt["piva"]
                            clean_comp = re.sub(r"^\s*\d{11}\s*[-–:]\s*", "", raw_comp).strip()
                            if clean_comp:
                                self.company_name = clean_comp
                            if ropt.get("radio_id"):
                                self.page.locator(f"#{ropt['radio_id']}").check(force=True)
                            else:
                                self.page.locator(f"input[type='radio'][value='{ropt['value']}']").first.check(force=True)
                            break

                    btn_proc2 = self.page.locator("button:has-text('Procedi'):visible, button[type='submit']:visible, a:has-text('Procedi'):visible").first
                    if btn_proc2.is_visible():
                        btn_proc2.click()
                        self.page.wait_for_timeout(800)
                        _try_fill_cf_input()
        except Exception as e_wiz2:
            self.log(f"Avviso step 2 wizard: {e_wiz2}", "debug")

        # Step 3: Conferma
        try:
            btn_conf = self.page.locator("button:has-text('Conferma'):visible, a:has-text('Conferma'):visible").first
            btn_conf.wait_for(state="visible", timeout=10000)
            btn_conf.click()
            t_w = time.time()
            while time.time() - t_w < 20.0:
                if "wizard" not in self.page.url.lower():
                    break
                time.sleep(0.4)
        except Exception:
            pass

    def connetti_ad_ade(
        self,
        cf: str = "",
        password: str = "",
        pin: str = "",
        piva: str = "",
        tipo_utenza: str = "Incaricato",
        headless: bool = True,
        use_cns: bool = False,
    ) -> Dict[str, str]:
        """
        Esegue il flusso di accesso fino alla Home Consultazione Fatture Elettroniche:
        avvio browser -> login -> selezione utenza -> IvaServizi -> cons-web/home.
        """
        eff_headless = False if use_cns else headless
        self.start_browser(headless=eff_headless)
        if use_cns:
            self.login_cns()
        else:
            self.login(cf, password, pin)

        piva_eff = self.seleziona_utenza_lavoro(piva, tipo_utenza)
        self.apri_sezione_fatture_e_corrispettivi(piva_eff, tipo_utenza)
        self.update_progress(1.0, "Connessione AdE completata. Seleziona Emesse o Ricevute.")
        return {
            "active_piva": self.active_piva or piva_eff or cf,
            "company_name": self.company_name or "",
        }

    def connetti_e_apri_fatture(
        self,
        cf: str = "",
        password: str = "",
        pin: str = "",
        piva: str = "",
        tipo_utenza: str = "Incaricato",
        headless: bool = True,
        use_cns: bool = False,
        tipo_fattura: str = "emesse",
        date_from: str = "",
        date_to: str = "",
    ) -> List[Dict[str, Any]]:
        """
        Esegue l'intero flusso: avvio browser -> login -> selezione utenza -> IvaServizi ->
        Fatture elettroniche -> Elenco Emesse/Ricevute -> Filtro periodo -> Estrazione righe.
        """
        self.connetti_ad_ade(
            cf=cf,
            password=password,
            pin=pin,
            piva=piva,
            tipo_utenza=tipo_utenza,
            headless=headless,
            use_cns=use_cns,
        )
        return self.carica_elenco_fatture(tipo_fattura=tipo_fattura, date_from=date_from, date_to=date_to)

    def carica_elenco_fatture(
        self,
        tipo_fattura: str = "emesse",
        date_from: str = "",
        date_to: str = "",
        force_refresh: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Naviga su 'Le tue fatture emesse' o 'Le tue fatture ricevute', applica il filtro periodo
        e restituisce la lista delle fatture individuate.
        """
        self._check_cancel()
        if not self.is_alive:
            raise RuntimeError("Sessione browser non attiva. Effettua nuovamente l'accesso.")

        tipo_clean = "ricevute" if "ricev" in (tipo_fattura or "").lower() else "emesse"
        label_tipo = "Fatture Ricevute" if tipo_clean == "ricevute" else "Fatture Emesse"
        link_text = "Le tue fatture ricevute" if tipo_clean == "ricevute" else "Le tue fatture emesse"
        target_url = self.IVASERVIZI_RICEVUTE_URL if tipo_clean == "ricevute" else self.IVASERVIZI_EMESSE_URL

        cache_key = (tipo_clean, (date_from or "").strip(), (date_to or "").strip())
        if not force_refresh and cache_key in self._period_cache:
            cached = list(self._period_cache[cache_key])
            self._last_invoices_rows = cached
            self.update_progress(1.0, f"Caricate {len(cached)} {label_tipo.lower()} (cache).")
            self.log(f"Caricate {len(cached)} {label_tipo.lower()} dalla cache di sessione.", "success")
            return cached

        self.update_progress(0.82, f"Apertura elenco '{label_tipo}'...")
        self.log(f"Navigazione verso '{link_text}'...", "info")
        self._captured_invoices_json = []

        # Se siamo sulla home di cons-web, clicca il link visibile; altrimenti naviga direttamente
        already_on_page = f"/fatture/{tipo_clean}" in self.page.url.lower()
        if not already_on_page:
            link_loc = self.page.locator(f"a:has-text('{link_text}'):visible").first
            if link_loc.count() > 0 and link_loc.is_visible():
                link_loc.click()
            else:
                self.page.goto(target_url, wait_until="domcontentloaded", timeout=20000)

            # Attendi caricamento form di ricerca o tabella solo al primo ingresso sulla pagina
            self.page.wait_for_timeout(800)
            self._wait_network_idle(2000)

        # Applica filtro date (e avvia la ricerca sul portale)
        if date_from and date_to:
            self._applica_filtro_periodo(date_from, date_to)
        else:
            # Se non sono state passate date, clicca comunque 'Cerca' se siamo sul form di ricerca
            try:
                btn_cerca = self.page.locator("button:text-is('Cerca'):visible").first
                if btn_cerca.is_visible():
                    btn_cerca.click()
                    self.page.wait_for_timeout(1200)
                    self._wait_network_idle(2500)
            except Exception:
                pass

        self.update_progress(0.92, f"Lettura elenco {label_tipo}...")
        rows = self._estrai_righe_fatture_tabella(tipo_clean)
        self._last_invoices_rows = rows
        self._period_cache[cache_key] = list(rows)
        self._browser_period_key = cache_key
        self.update_progress(1.0, f"Trovate {len(rows)} {label_tipo.lower()}.")
        self.log(f"Caricate {len(rows)} {label_tipo.lower()} per il periodo richiesto.", "success")
        return rows

    def _applica_filtro_periodo(self, date_from: str, date_to: str):
        """Compila i campi Dal/Al nella pagina Fatture Emesse/Ricevute e avvia la ricerca."""
        df = date_from.strip()
        dt = date_to.strip()
        self.log(f"Applicazione filtro periodo: {df} — {dt}...", "info")

        # Se i campi #dal/#al sono dentro l'accordion 'Ricerca' chiuso dopo una ricerca precedente, espandilo
        try:
            if not self.page.locator("#dal:visible, input[name='dal']:visible").first.is_visible():
                for toggle_sel in [
                    "button:has-text('Ricerca'):visible",
                    "button:has-text('Cambia periodo'):visible",
                    "button:has-text('Filtra'):visible",
                    "a:has-text('Cambia periodo'):visible",
                    "button:has-text('Modifica ricerca'):visible",
                ]:
                    btn = self.page.locator(toggle_sel).first
                    if btn.is_visible():
                        btn.click()
                        self.page.wait_for_timeout(500)
                        if self.page.locator("#dal:visible, input[name='dal']:visible").first.is_visible():
                            break
        except Exception:
            pass

        def _to_iso(d_str: str) -> str:
            parts = d_str.replace("-", "/").split("/")
            if len(parts) == 3 and len(parts[2]) == 4:
                return f"{parts[2]}-{parts[1].zfill(2)}-{parts[0].zfill(2)}"
            return d_str

        iso_df = _to_iso(df)
        iso_dt = _to_iso(dt)
        filled = False

        # Cerca input data visibili (#dal e #al su desktop, oppure #dal-mobile / #al-mobile)
        for sel_from, sel_to in [
            ("#dal:visible", "#al:visible"),
            ("#dal-mobile:visible", "#al-mobile:visible"),
            ("input[name='dal']:visible", "input[name='al']:visible"),
            ("input[type='date']:visible >> nth=0", "input[type='date']:visible >> nth=1"),
        ]:
            try:
                inp_f = self.page.locator(sel_from).first
                inp_t = self.page.locator(sel_to).first
                if inp_f.is_visible() and inp_t.is_visible():
                    t_f = (inp_f.get_attribute("type") or "").lower()
                    t_t = (inp_t.get_attribute("type") or "").lower()
                    max_al = (inp_t.get_attribute("max") or "").strip() or date.today().strftime("%Y-%m-%d")
                    eff_iso_dt = min(iso_dt, max_al) if re.match(r"^\d{4}-\d{2}-\d{2}$", iso_dt) and re.match(r"^\d{4}-\d{2}-\d{2}$", max_al) else iso_dt
                    eff_dt = "/".join(reversed(eff_iso_dt.split("-"))) if eff_iso_dt != iso_dt and "-" in eff_iso_dt else dt
                    val_f = iso_df if t_f == "date" else df
                    val_t = eff_iso_dt if t_t == "date" else eff_dt
                    curr_t = (inp_t.input_value() or "").strip()
                    # Se ci si sposta in avanti (es. Q1 -> Q4), aggiorna prima #al e poi #dal per non violare dal <= al
                    if re.match(r"^\d{4}-\d{2}-\d{2}$", eff_iso_dt) and re.match(r"^\d{4}-\d{2}-\d{2}$", curr_t) and eff_iso_dt > curr_t:
                        inp_t.fill(val_t)
                        inp_t.dispatch_event("input")
                        inp_t.dispatch_event("change")
                        inp_f.fill(val_f)
                        inp_f.dispatch_event("input")
                        inp_f.dispatch_event("change")
                    else:
                        inp_f.fill(val_f)
                        inp_f.dispatch_event("input")
                        inp_f.dispatch_event("change")
                        inp_t.fill(val_t)
                        inp_t.dispatch_event("input")
                        inp_t.dispatch_event("change")
                    self.page.wait_for_timeout(150)
                    filled = True
                    break
            except Exception:
                pass

        if filled:
            for btn_sel in [
                "button:text-is('Cerca'):visible",
                "button:text-is('Applica'):visible",
                "button[type='submit']:text-is('Cerca'):visible",
                "button[type='submit']:visible",
            ]:
                try:
                    b = self.page.locator(btn_sel).first
                    if b.is_visible() and b.is_enabled():
                        self._check_cancel()
                        self._captured_invoices_json = []
                        try:
                            with self.page.expect_response(
                                lambda r: "/cons-services/rs/fe/" in r.url and r.status == 200,
                                timeout=12000,
                            ):
                                b.click()
                            self.page.wait_for_timeout(250)
                        except Exception:
                            self.page.wait_for_timeout(1000)
                            self._wait_network_idle(2000)
                        self._check_cancel()
                        break
                except Exception:
                    pass
        else:
            self.log("Campi filtro periodo non trovati: utilizzo il periodo predefinito mostrato dal portale.", "warning")

    def _estrai_righe_fatture_tabella(self, tipo_clean: str) -> List[Dict[str, Any]]:
        """Estrae le righe dalla tabella DOM delle fatture (supportando eventuale paginazione)."""
        tipo_label = "Ricevuta" if tipo_clean == "ricevute" else "Emessa"
        all_rows: List[Dict[str, Any]] = []

        # Prova prima a impostare "elementi per pagina" al massimo se esiste un selettore
        try:
            page_size_sel = self.page.locator("select[aria-label*='pagina' i], select[id*='pageSize' i], select[name*='pageSize' i]").first
            if page_size_sel.is_visible():
                opts = page_size_sel.locator("option").all()
                if opts:
                    last_val = opts[-1].get_attribute("value") or opts[-1].inner_text().strip()
                    if page_size_sel.input_value() != last_val:
                        page_size_sel.select_option(value=last_val)
                        page_size_sel.dispatch_event("change")
                        self.page.wait_for_timeout(1000)
                        self._wait_network_idle(2000)
        except Exception:
            pass

        page_num = 1
        while True:
            self._check_cancel()
            try:
                self.page.locator("table tbody tr").first.wait_for(state="visible", timeout=6000)
            except Exception:
                break

            dom_rows = self.page.evaluate("""() => {
                const trs = Array.from(document.querySelectorAll('table tbody tr'));
                return trs.map((tr, idx) => {
                    const tds = Array.from(tr.querySelectorAll('td')).map(td => td.innerText.replace(/\\s+/g, ' ').trim());
                    const link = tr.querySelector('a[href*="dettaglio"], button[title*="Dettaglio" i], a[title*="Dettaglio" i], button, a');
                    const href = link && link.getAttribute('href') ? link.getAttribute('href') : '';
                    return { idx, tds, href };
                });
            }""")

            for item in dom_rows:
                tds = item.get("tds") or []
                if not tds or len(tds) < 5:
                    continue
                # Struttura tabella AdE vista nel video:
                # 0: Tipo fattura / Tipo documento
                # 1: Numero fattura / Documento
                # 2: Data emissione
                # 3: Identificativo fornitore / cliente
                # 4: Imponibile / Importo
                # 5: Imposta
                # 6: SdI / File
                # 7: Fatture consegnate o data ricezione
                # 8: Bollo virtuale
                row_dict = {
                    "tipo_fattura": tipo_label,
                    "tipo_documento": tds[0] if len(tds) > 0 else "",
                    "numero": tds[1] if len(tds) > 1 else "",
                    "data_emissione": tds[2] if len(tds) > 2 else "",
                    "controparte_id": tds[3] if len(tds) > 3 else "",
                    "imponibile": tds[4] if len(tds) > 4 else "",
                    "imposta": tds[5] if len(tds) > 5 else "",
                    "id_sdi": tds[6] if len(tds) > 6 else "",
                    "stato_consegna": tds[7] if len(tds) > 7 else "",
                    "bollo": tds[8] if len(tds) > 8 else "",
                    "dettaglio_href": item.get("href") or "",
                    "dom_row_idx": item.get("idx", 0),
                    "page_num": page_num,
                }
                all_rows.append(row_dict)

            # Verifica presenza pulsante pagina successiva
            first_row_sig = (dom_rows[0]["tds"] if dom_rows else None)
            next_clicked = False
            for next_sel in [
                "button.page-link:has-text('Pagina Successiva'):not([disabled]):visible",
                "button:has-text('Pagina Successiva'):not([disabled]):visible",
                "a.page-link:has-text('Pagina Successiva'):not(.disabled):visible",
                "a[aria-label='Successiva']:not(.disabled):visible",
                "button[aria-label='Successiva']:not([disabled]):visible",
                "li.page-item:not(.disabled) a:has-text('›'):visible",
                "li.page-item:not(.disabled) a:has-text('Successiva'):visible",
                "button:has-text('Avanti'):not([disabled]):visible",
            ]:
                try:
                    nxt = self.page.locator(next_sel).first
                    if nxt.count() > 0 and nxt.is_visible() and nxt.is_enabled():
                        nxt.click()
                        self.page.wait_for_timeout(600)
                        self._wait_network_idle(2000)
                        # Attendi che la prima riga cambi rispetto alla pagina precedente
                        for _ in range(15):
                            new_first = self.page.evaluate("() => { const tr = document.querySelector('table tbody tr'); return tr ? Array.from(tr.querySelectorAll('td')).map(td => td.innerText.replace(/\\s+/g, ' ').trim()) : null; }")
                            if new_first and new_first != first_row_sig:
                                break
                            self.page.wait_for_timeout(200)
                        page_num += 1
                        next_clicked = True
                        break
                except Exception:
                    pass
            if not next_clicked:
                break

        return all_rows

    def _save_page_as_pdf(self, target_page: Page, dest_pdf: Path):
        """
        Salva la pagina HTML corrente in formato PDF A4 ad alta fedeltà.
        Usa CDP Page.printToPDF (funziona sia in headless che in modalità visibile!).
        """
        dest_pdf.parent.mkdir(parents=True, exist_ok=True)
        try:
            cdp = target_page.context.new_cdp_session(target_page)
            res = cdp.send(
                "Page.printToPDF",
                {
                    "printBackground": True,
                    "preferCSSPageSize": True,
                    "paperWidth": 8.27,   # A4 width inches
                    "paperHeight": 11.69, # A4 height inches
                    "marginTop": 0.4,
                    "marginBottom": 0.4,
                    "marginLeft": 0.4,
                    "marginRight": 0.4,
                },
            )
            pdf_bytes = base64.b64decode(res["data"])
            with open(dest_pdf, "wb") as f:
                f.write(pdf_bytes)
            try:
                cdp.detach()
            except Exception:
                pass
            return
        except Exception as cdp_err:
            self.log(f"Fallback page.pdf dopo avviso CDP: {cdp_err}", "debug")
            target_page.pdf(path=str(dest_pdf), format="A4", print_background=True)

    def scarica_xml_e_csv_fatture(
        self,
        invoices: List[Dict[str, Any]],
        base_output_dir: str,
        date_from: str = "",
        date_to: str = "",
        export_csv: bool = True,
        selected_only: bool = False,
        tipo_fattura: str = "",
    ) -> Dict[str, Any]:
        """
        Per ciascuna fattura selezionata:
        1. Scarica il file .xml (o estrae l'XML da .p7m) e lo rinomina col numero della fattura
        2. Salva tutto nella sottocartella <base>/<NomeAzienda>/<gg-mm-aaaa>_<gg-mm-aaaa>_<NomeAzienda>/
        3. Esporta la tabella CSV dal portale AdE con lo stesso nome della sottocartella
        """
        self._check_cancel()
        if not self.is_alive:
            raise RuntimeError("Sessione browser non attiva.")

        total = len(invoices)
        if total == 0:
            return {"downloaded": 0, "failed": 0, "files": [], "dest_dir": base_output_dir, "csv_file": ""}

        comp_name = sanitize_filename(self.company_name or self.active_piva or self._cf_logged or "Azienda", 80)
        df_dash = (date_from or date.today().strftime("%d/%m/%Y")).strip().replace("/", "-")
        dt_dash = (date_to or date.today().strftime("%d/%m/%Y")).strip().replace("/", "-")
        folder_name = sanitize_filename(f"{df_dash}_{dt_dash}_{comp_name}", 100)

        dest_dir = Path(base_output_dir) / comp_name / folder_name
        dest_dir.mkdir(parents=True, exist_ok=True)

        downloaded_files: List[str] = []
        failed_items: List[str] = []
        used_names: Dict[str, int] = {}

        # Prepara i nomi file deterministici prima dell'esecuzione parallela
        jobs: List[Dict[str, Any]] = []
        for idx, inv in enumerate(invoices):
            num = (inv.get("numero") or f"fattura_{idx+1}").strip()
            dt_em = inv.get("data_emissione") or ""
            num_clean = sanitize_filename(num, 80) or f"fattura_{idx+1}"
            count = used_names.get(num_clean.lower(), 0) + 1
            used_names[num_clean.lower()] = count
            file_stem = num_clean if count == 1 else f"{num_clean}_{count}"
            dest_xml = dest_dir / f"{file_stem}.xml"

            href = (inv.get("dettaglio_href") or "").strip()
            raw_fid = href.rstrip("/").split("/")[-1] if href else ""
            if raw_fid and raw_fid.startswith("0") and len(raw_fid) > 4 and not raw_fid[1].isdigit():
                api_fid = raw_fid[1:]
            else:
                api_fid = raw_fid

            jobs.append({
                "idx": idx,
                "inv": inv,
                "num": num,
                "dt_em": dt_em,
                "file_stem": file_stem,
                "dest_xml": dest_xml,
                "api_fid": api_fid,
            })

        # Estrai token e cookie una sola volta per download parallelo HTTP diretto
        auth_headers = self.page.evaluate("""() => {
            const h = {};
            ['x-appl', 'x-b2bcookie', 'x-token'].forEach(k => {
                const v = window.localStorage.getItem(k);
                if (v) h[k] = v;
            });
            return h;
        }""") or {}
        cookies = self.context.cookies() if self.context else []

        req_sess = requests.Session()
        req_sess.mount("https://", HTTPAdapter(pool_connections=8, pool_maxsize=8))
        for c in cookies:
            req_sess.cookies.set(c["name"], c["value"], domain=c.get("domain", ""), path=c.get("path", "/"))
        req_sess.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "*/*",
            **auth_headers,
        })

        def _download_one_http(job: Dict[str, Any]) -> Path:
            self._check_cancel()
            fid = job["api_fid"]
            if not fid:
                raise RuntimeError("ID file non presente per download HTTP diretto.")
            url = f"https://ivaservizi.agenziaentrate.gov.it/cons/cons-services/rs/fatture/file/{fid}?v={int(time.time()*1000)}&tipoFile=FILE_FATTURA&download=1"
            resp = req_sess.get(url, timeout=20)
            if resp.status_code != 200 or not resp.content:
                raise RuntimeError(f"HTTP {resp.status_code}")
            disp = resp.headers.get("content-disposition", "")
            ext = ".xml.p7m" if ".p7m" in disp.lower() else ".xml"
            tmp_path = dest_dir / f"__tmp_{job['idx']}_{job['file_stem']}{ext}"
            with open(tmp_path, "wb") as f_tmp:
                f_tmp.write(resp.content)
            try:
                xml_bytes = get_invoice_xml_bytes(tmp_path)
                with open(job["dest_xml"], "wb") as f_out:
                    f_out.write(xml_bytes)
            finally:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except Exception:
                        pass
            return job["dest_xml"]

        max_workers = min(6, max(1, total))
        completed_cnt = 0
        fallback_jobs: List[Dict[str, Any]] = []
        self.log(f"Avvio scaricamento parallelo ({max_workers} worker) per {total} XML...", "info")

        try:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                fut_map = {pool.submit(_download_one_http, j): j for j in jobs}
                for fut in as_completed(fut_map):
                    self._check_cancel()
                    job = fut_map[fut]
                    try:
                        saved_path = fut.result()
                        completed_cnt += 1
                        downloaded_files.append(str(saved_path))
                        self.update_progress(
                            0.94 * (completed_cnt / max(1, total)),
                            f"Scaricamento XML ({completed_cnt}/{total}): Fattura n. {job['num']}...",
                        )
                        self.log(f"[{completed_cnt}/{total}] XML salvato: {saved_path.name}", "success")
                    except InterruptedError:
                        raise
                    except Exception:
                        fallback_jobs.append(job)
        finally:
            req_sess.close()

        # Eventuale fallback su Playwright per singole fatture non riuscite via HTTP diretto
        for job in fallback_jobs:
            self._check_cancel()
            num, dt_em = job["num"], job["dt_em"]
            try:
                tmp_path = self._download_xml_via_ade(job["inv"], dest_dir, f"__tmp_{job['idx']}_{job['file_stem']}")
                try:
                    xml_bytes = get_invoice_xml_bytes(tmp_path)
                    with open(job["dest_xml"], "wb") as f_out:
                        f_out.write(xml_bytes)
                finally:
                    if tmp_path.exists():
                        try:
                            tmp_path.unlink()
                        except Exception:
                            pass
                completed_cnt += 1
                downloaded_files.append(str(job["dest_xml"]))
                self.update_progress(
                    0.94 * (completed_cnt / max(1, total)),
                    f"Scaricamento XML ({completed_cnt}/{total}): Fattura n. {num}...",
                )
                self.log(f"[{completed_cnt}/{total}] XML salvato (fallback): {job['dest_xml'].name}", "success")
            except InterruptedError:
                raise
            except Exception as e:
                failed_items.append(f"n. {num} ({dt_em}): {e}")
                self.log(f"Errore scaricamento XML fattura n. {num}: {e}", "error")

        csv_path_str = ""
        xlsx_path_str = ""
        if export_csv:
            self._check_cancel()
            self.update_progress(0.95, "Esportazione tabella CSV e XLSX...")
            try:
                tipo_hint = tipo_fattura or (invoices[0].get("tipo_fattura", "") if invoices else "")
                tipo_clean = "ricevute" if "ricev" in tipo_hint.lower() else "emesse"
                desired_key = (tipo_clean, (date_from or "").strip(), (date_to or "").strip())
                if self._browser_period_key != desired_key or f"/fatture/{tipo_clean}" not in (self.page.url or "").lower():
                    self.log(f"Sincronizzazione tabella portale AdE per esportazione CSV ({desired_key[1]} - {desired_key[2]})...", "info")
                    self.carica_elenco_fatture(tipo_fattura=tipo_clean, date_from=date_from, date_to=date_to, force_refresh=True)
                csv_path = self._esporta_tabella_csv(dest_dir, folder_name, invoices, filter_to_rows=selected_only)
                csv_path_str = str(csv_path)
                self.log(f"CSV esportato: {csv_path.name}", "success")
                try:
                    xlsx_path = self._genera_xlsx_da_csv(csv_path, dest_dir / f"Riepilogo_{folder_name}.xlsx")
                    xlsx_path_str = str(xlsx_path)
                    self.log(f"XLSX pronto per stampa A4 generato: {xlsx_path.name}", "success")
                except Exception as xlsx_err:
                    self.log(f"Avviso generazione XLSX: {xlsx_err}", "warning")
            except Exception as csv_err:
                self.log(f"Avviso esportazione CSV: {csv_err}", "warning")

        self.update_progress(1.0, f"Completato: {len(downloaded_files)} XML scaricati su {total}.")
        return {
            "downloaded": len(downloaded_files),
            "failed": len(failed_items),
            "failed_items": failed_items,
            "files": downloaded_files,
            "csv_file": csv_path_str,
            "xlsx_file": xlsx_path_str,
            "dest_dir": str(dest_dir),
        }

    def _esporta_tabella_csv(
        self,
        dest_dir: Path,
        base_name: str,
        fallback_rows: List[Dict[str, Any]],
        filter_to_rows: bool = False,
    ) -> Path:
        """
        Clicca su 'Esporta la tabella' su cons-web, inserisce il nome del file e clicca 'Esporta'.
        Se filter_to_rows è True, filtra il CSV scaricato mantenendo solo le fatture selezionate/scaricate.
        Se la modale AdE non risponde, genera il CSV localmente dalle righe estratte.
        """
        import csv
        dest_csv = dest_dir / f"{base_name}.csv"
        try:
            btn_exp = self.page.locator("button:has-text('Esporta la tabella'):visible, a:has-text('Esporta la tabella'):visible").first
            btn_exp.wait_for(state="visible", timeout=6000)
            btn_exp.click()

            modal_inp = self.page.locator(".modal input[type='text']:visible, [role='dialog'] input[type='text']:visible").first
            modal_inp.wait_for(state="visible", timeout=6000)
            modal_inp.fill(base_name)
            modal_inp.dispatch_event("input")

            btn_confirm = self.page.locator(".modal button:has-text('Esporta'):visible, [role='dialog'] button:has-text('Esporta'):visible").first
            with self.page.expect_download(timeout=15000) as dl_info:
                btn_confirm.click()
            dl = dl_info.value
            dl.save_as(str(dest_csv))

            if filter_to_rows and fallback_rows:
                self._filtra_csv_per_fatture(dest_csv, fallback_rows)
            return dest_csv
        except Exception as e:
            self.log(f"Fallback generazione CSV locale ({e})...", "debug")
            with open(dest_csv, "w", encoding="utf-8-sig", newline="") as f:
                writer = csv.writer(f, delimiter=";")
                writer.writerow([
                    "Tipo fattura", "Tipo documento", "Numero fattura / Documento",
                    "Data emissione", "Data trasmissione",
                    "Codice fiscale fornitore", "Partita IVA fornitore", "Denominazione fornitore",
                    "Codice fiscale cliente", "Partita IVA cliente", "Denominazione cliente",
                    "Imponibile", "Imposta", "Sdi/file", "Fattura consegnata",
                    "Data ricezione", "Bollo virtuale",
                ])
                for r in fallback_rows:
                    writer.writerow([
                        r.get("tipo_fattura", ""),
                        r.get("tipo_documento", ""),
                        r.get("numero", ""),
                        r.get("data_emissione", ""),
                        "",
                        "",
                        r.get("controparte_id", ""),
                        r.get("controparte_id", ""),
                        "", "", "",
                        r.get("imponibile", ""),
                        r.get("imposta", ""),
                        r.get("id_sdi", ""),
                        r.get("stato_consegna", ""),
                        "",
                        r.get("bollo", ""),
                    ])
            return dest_csv

    @staticmethod
    def _filtra_csv_per_fatture(csv_path: Path, target_rows: List[Dict[str, Any]]):
        """Filtra il CSV ufficiale AdE mantenendo intestazione e sole righe delle fatture selezionate."""
        import csv
        raw_bytes = csv_path.read_bytes()
        text = None
        for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                text = raw_bytes.decode(enc)
                break
            except Exception:
                continue
        if text is None:
            return

        lines = text.splitlines()
        if len(lines) <= 1:
            return
        delim = ";" if lines[0].count(";") >= lines[0].count(",") else ","
        rows = list(csv.reader(lines, delimiter=delim))
        if len(rows) <= 1:
            return

        header = rows[0]
        sdi_idx = next((i for i, h in enumerate(header) if "sdi" in h.lower()), None)
        num_idx = next((i for i, h in enumerate(header) if "numero" in h.lower()), None)
        dt_idx = next((i for i, h in enumerate(header) if "data emiss" in h.lower()), None)

        target_sdis = {str(r.get("id_sdi", "")).strip().strip("'").strip() for r in target_rows if r.get("id_sdi")}
        target_pairs = {
            (str(r.get("numero", "")).strip().strip("'").strip(), str(r.get("data_emissione", "")).strip().strip("'").strip())
            for r in target_rows if r.get("numero")
        }

        filtered = [header]
        for row in rows[1:]:
            matched = False
            if sdi_idx is not None and sdi_idx < len(row):
                val_sdi = row[sdi_idx].strip().strip("'").strip()
                if val_sdi and val_sdi in target_sdis:
                    matched = True
            if not matched and num_idx is not None and num_idx < len(row):
                v_num = row[num_idx].strip().strip("'").strip()
                v_dt = row[dt_idx].strip().strip("'").strip() if (dt_idx is not None and dt_idx < len(row)) else ""
                if (v_num, v_dt) in target_pairs or (not v_dt and any(v_num == p[0] for p in target_pairs)):
                    matched = True
            if matched:
                filtered.append(row)

        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f, delimiter=delim)
            writer.writerows(filtered)

    @staticmethod
    def _genera_xlsx_da_csv(csv_path: Path, xlsx_path: Path) -> Path:
        """
        Genera un file .xlsx dal CSV mantenendo solo le colonne B, C, D, H, K, L, M, P
        (indici 1, 2, 3, 7, 10, 11, 12, 15) formattato per stampa B/N su A4 orizzontale.
        """
        import csv
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter

        raw_bytes = csv_path.read_bytes()
        text = None
        for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                text = raw_bytes.decode(enc)
                break
            except Exception:
                continue
        if text is None:
            raise RuntimeError("Impossibile decodificare il CSV per generare il file XLSX.")

        lines = text.splitlines()
        if not lines:
            raise RuntimeError("CSV vuoto.")
        delim = ";" if lines[0].count(";") >= lines[0].count(",") else ","
        all_rows = list(csv.reader(lines, delimiter=delim))

        # Colonne B(1), C(2), D(3), H(7), K(10), L(11), M(12), P(15)
        keep_indices = [1, 2, 3, 7, 10, 11, 12, 15]
        numeric_source_indices = {11, 12}  # L=Imponibile, M=Imposta

        wb = Workbook()
        ws = wb.active
        ws.title = "Fatture"

        thin = Side(border_style="thin", color="000000")
        border_cell = Border(left=thin, right=thin, top=thin, bottom=thin)
        header_fill = PatternFill(start_color="D9D9D9", end_color="D9D9D9", fill_type="solid")
        zebra_fill = PatternFill(start_color="F2F2F2", end_color="F2F2F2", fill_type="solid")
        header_font = Font(name="Calibri", size=14, bold=True, color="000000")
        body_font = Font(name="Calibri", size=13, color="000000")

        col_widths = [14] * len(keep_indices)
        for r_idx, src_row in enumerate(all_rows, start=1):
            is_header = (r_idx == 1)
            is_zebra = (not is_header and r_idx % 2 == 1)
            max_lines = 1
            for c_out_idx, src_idx in enumerate(keep_indices, start=1):
                raw_val = src_row[src_idx] if src_idx < len(src_row) else ""
                clean_val = str(raw_val).strip().strip("'").strip()

                cell = ws.cell(row=r_idx, column=c_out_idx)
                if not is_header and src_idx in numeric_source_indices and clean_val:
                    num_s = re.sub(r"[^\d,.-]", "", clean_val)
                    if "," in num_s and "." in num_s:
                        num_s = num_s.replace(".", "").replace(",", ".")
                    elif "," in num_s:
                        num_s = num_s.replace(",", ".")
                    try:
                        cell.value = float(num_s)
                        cell.number_format = "#,##0.00"
                    except Exception:
                        cell.value = clean_val
                else:
                    cell.value = clean_val

                cell.border = border_cell
                if is_header:
                    cell.font = header_font
                    cell.fill = header_fill
                    cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                else:
                    cell.font = body_font
                    if is_zebra:
                        cell.fill = zebra_fill
                    horiz = "right" if src_idx in numeric_source_indices else ("center" if src_idx in (3, 15) else "left")
                    cell.alignment = Alignment(horizontal=horiz, vertical="center", wrap_text=True)

                disp_len = len(clean_val)
                target_w = min(disp_len + 6, 42)
                if target_w > col_widths[c_out_idx - 1]:
                    col_widths[c_out_idx - 1] = target_w
                if disp_len > 36:
                    max_lines = max(max_lines, (disp_len // 34) + 1)

            if not is_header:
                ws.row_dimensions[r_idx].height = max(24, max_lines * 18)

        for c_out_idx, w in enumerate(col_widths, start=1):
            ws.column_dimensions[get_column_letter(c_out_idx)].width = max(14, w)

        ws.row_dimensions[1].height = 32
        ws.print_title_rows = "1:1"
        ws.page_margins.left = 0.25
        ws.page_margins.right = 0.25
        ws.page_margins.top = 0.35
        ws.page_margins.bottom = 0.35
        ws.page_margins.header = 0.15
        ws.page_margins.footer = 0.15
        ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
        ws.page_setup.paperSize = ws.PAPERSIZE_A4
        ws.page_setup.blackAndWhite = False
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0

        wb.save(str(xlsx_path))
        return xlsx_path

    def anteprima_pdf_fattura(self, inv: Dict[str, Any], modello_pdf: str = "comp") -> Path:
        """
        Scarica temporaneamente l'XML della singola fattura in TEMP, lo converte in PDF
        tramite MktPdfConverter (senza salvarlo nella cartella di destinazione) e restituisce
        il percorso del PDF temporaneo da aprire direttamente.
        """
        import tempfile
        self._check_cancel()
        if not self.is_alive:
            raise RuntimeError("Sessione browser non attiva.")

        num = (inv.get("numero") or "fattura").strip()
        dt_em = inv.get("data_emissione") or ""
        id_sdi = inv.get("id_sdi") or ""
        stem = sanitize_filename(f"Anteprima_{num}_{dt_em}_{id_sdi}", 80)

        tmp_dir = Path(tempfile.gettempdir()) / "UtilitaFattureAdE_Preview"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        dest_pdf = tmp_dir / f"{stem}.pdf"

        self.update_progress(0.25, f"Scaricamento XML fattura n. {num}...")
        xml_path: Optional[Path] = None
        try:
            xml_path = self._download_xml_via_ade(inv, tmp_dir, f"__preview_{stem}")
            self.update_progress(0.65, f"Conversione anteprima PDF fattura n. {num}...")
            mkt = MktPdfConverter(log_callback=self.log)
            mkt.convert_xml_to_pdf(xml_path, dest_pdf, modello_pdf=modello_pdf)
            self.update_progress(1.0, "Anteprima PDF pronta.")
            return dest_pdf
        except InterruptedError:
            raise
        except Exception as mkt_err:
            self.log(f"Anteprima MKT non riuscita ({mkt_err}); uso anteprima portale AdE...", "warning")
            self._apri_dettaglio_e_salva_pdf(inv, dest_pdf)
            self.update_progress(1.0, "Anteprima PDF pronta.")
            return dest_pdf
        finally:
            if xml_path and xml_path.exists():
                try:
                    xml_path.unlink()
                except Exception:
                    pass

    def _download_xml_via_ade(self, inv: Dict[str, Any], dest_dir: Path, base_stem: str) -> Path:
        """
        Scarica il file XML (o XML.P7M) della fattura tramite l'endpoint REST di cons-services.
        """
        href = (inv.get("dettaglio_href") or "").strip()
        raw_fid = href.rstrip("/").split("/")[-1] if href else ""
        # Negli URL /fatture/ricevute/0FPR..., il file_id API è senza lo zero iniziale (es. FPR...)
        if raw_fid and raw_fid.startswith("0") and len(raw_fid) > 4 and not raw_fid[1].isdigit():
            api_fid = raw_fid[1:]
        else:
            api_fid = raw_fid

        if api_fid:
            res = self.page.evaluate("""async (fid) => {
                const headers = {};
                ['x-appl', 'x-b2bcookie', 'x-token'].forEach(k => {
                    const v = window.localStorage.getItem(k);
                    if (v) headers[k] = v;
                });
                const url = `/cons/cons-services/rs/fatture/file/${fid}?v=${Date.now()}&tipoFile=FILE_FATTURA&download=1`;
                const resp = await fetch(url, { headers, cache: 'no-store' });
                if (resp.status !== 200) {
                    return { ok: false, status: resp.status };
                }
                const disp = resp.headers.get('content-disposition') || '';
                const buf = await resp.arrayBuffer();
                const bytes = Array.from(new Uint8Array(buf));
                return { ok: true, status: 200, disp, bytes };
            }""", api_fid)

            if res and res.get("ok") and res.get("bytes"):
                disp = res.get("disp") or ""
                ext = ".xml.p7m" if ".p7m" in disp.lower() else ".xml"
                xml_path = dest_dir / f"{base_stem}{ext}"
                with open(xml_path, "wb") as f:
                    f.write(bytes(res["bytes"]))
                return xml_path
            elif res and res.get("status") == 404:
                raise RuntimeError("Il file fattura è in corso di predisposizione su AdE (non ancora disponibile).")

        raise RuntimeError("Impossibile scaricare il file XML direttamente dall'API AdE.")

    def _apri_dettaglio_e_salva_pdf(self, inv: Dict[str, Any], dest_pdf: Path):
        """Apre la scheda dettaglio della singola fattura e salva il PDF tramite 'Visualizza file fattura'."""
        tipo_clean = "ricevute" if "ricev" in (inv.get("tipo_fattura") or "").lower() else "emesse"
        list_url = self.IVASERVIZI_RICEVUTE_URL if tipo_clean == "ricevute" else self.IVASERVIZI_EMESSE_URL

        href = (inv.get("dettaglio_href") or "").strip()
        id_sdi = (inv.get("id_sdi") or "").strip()

        # 1. Vai al dettaglio fattura (preferisci il click sul link Angular in tabella per preservare lo stato SPA)
        clicked = False
        if href:
            try:
                link_loc = self.page.locator(f"a[href='{href}']:visible").first
                if link_loc.count() > 0 and link_loc.is_visible():
                    link_loc.click()
                    clicked = True
            except Exception:
                pass

        if not clicked and href and ("dettaglio" in href.lower() or "/fatture/emesse/" in href.lower() or "/fatture/ricevute/" in href.lower()):
            full_url = href if href.startswith("http") else f"https://ivaservizi.agenziaentrate.gov.it{href}"
            self.page.goto(full_url, wait_until="domcontentloaded", timeout=20000)
            clicked = True

        if not clicked:
            if f"/fatture/{tipo_clean}" not in self.page.url.lower():
                self.page.goto(list_url, wait_until="domcontentloaded", timeout=20000)
                self._wait_network_idle(2000)

            # Cerca la riga per id_sdi o indice riga e clicca sull'icona dettaglio
            if id_sdi:
                row_loc = self.page.locator("table tbody tr").filter(has_text=id_sdi).first
                if row_loc.count() > 0:
                    btn = row_loc.locator("a, button").last
                    btn.click()
                    clicked = True

            if not clicked:
                row_idx = int(inv.get("dom_row_idx", 0))
                row_loc = self.page.locator("table tbody tr").nth(row_idx)
                btn = row_loc.locator("a, button").last
                btn.click()

        # Attendi caricamento pagina dettaglio (o messaggio 'in corso di predisposizione')
        btn_visualizza = self.page.locator(
            "button:has-text('Visualizza file fattura'), a:has-text('Visualizza file fattura')"
        ).first
        msg_predisp = self.page.locator("text=in corso di predisposizione").first

        t_det = time.time()
        while time.time() - t_det < 15.0:
            self._check_cancel()
            if btn_visualizza.is_visible():
                break
            if msg_predisp.is_visible():
                raise RuntimeError("Il file fattura è in corso di predisposizione su AdE (disponibile entro 72 ore dalla consegna).")
            time.sleep(0.25)

        if not btn_visualizza.is_visible():
            btn_visualizza.wait_for(state="visible", timeout=5000)
        self.page.wait_for_timeout(400)

        # 2. Clicca 'Visualizza file fattura' gestendo sia apertura popup/nuova scheda, sia download diretto, sia vista inline/modal
        pages_before = set(self.context.pages)
        download_obj: Optional[Download] = None

        def _on_dl(dl: Download):
            nonlocal download_obj
            download_obj = dl

        self.page.on("download", _on_dl)
        try:
            btn_visualizza.click()
            t_wait = time.time()
            new_page: Optional[Page] = None

            while time.time() - t_wait < 12.0:
                self._check_cancel()
                if download_obj is not None:
                    break
                curr_pages = set(self.context.pages)
                diff = curr_pages - pages_before
                if diff:
                    new_page = list(diff)[0]
                    break
                # Controlla se è apparso un modal/iframe o bottone Stampa/PDF nella pagina stessa
                if self.page.locator(".modal-body iframe, iframe[src*='fattura'], button:has-text('Stampa')").first.is_visible():
                    break
                time.sleep(0.25)

            if download_obj is not None:
                sugg = download_obj.suggested_filename or ""
                if sugg.lower().endswith(".pdf"):
                    download_obj.save_as(str(dest_pdf))
                    return
                else:
                    tmp_path = dest_pdf.with_suffix(Path(sugg).suffix or ".tmp")
                    download_obj.save_as(str(tmp_path))
                    return

            if new_page is not None:
                try:
                    new_page.wait_for_load_state("domcontentloaded", timeout=15000)
                    new_page.wait_for_timeout(800)
                    self._save_page_as_pdf(new_page, dest_pdf)
                finally:
                    try:
                        new_page.close()
                    except Exception:
                        pass
                return

            # Vista inline o modale ('Anteprima file fattura') nella pagina corrente
            self.page.wait_for_timeout(800)
            # Verifica se il portale AdE ha mostrato un errore applicativo invece della fattura
            try:
                err_banner = self.page.locator(".alert:has-text('Si è verificato un errore'), [role='alert']:has-text('Si è verificato un errore')").first
                if err_banner.is_visible():
                    raise RuntimeError("Il portale AdE ha restituito 'Si è verificato un errore' durante la visualizzazione della fattura.")
            except RuntimeError:
                raise
            except Exception:
                pass

            # Se è presente un iframe con la fattura renderizzata, stampa quello
            iframe_loc = self.page.locator(".modal-body iframe, iframe").first
            if iframe_loc.count() > 0 and iframe_loc.is_visible():
                src_url = iframe_loc.get_attribute("src") or ""
                if src_url and not src_url.startswith("javascript"):
                    pop = self.context.new_page()
                    try:
                        pop.goto(src_url if src_url.startswith("http") else f"https://ivaservizi.agenziaentrate.gov.it{src_url}", wait_until="domcontentloaded")
                        pop.wait_for_timeout(700)
                        self._save_page_as_pdf(pop, dest_pdf)
                        return
                    finally:
                        pop.close()

            # Se è aperta la modale 'Anteprima file fattura', estrai l'HTML della sola fattura senza backdrop/scrollbox
            modal_html = self.page.evaluate("""() => {
                const modal = document.querySelector('.modal.show, .modal[style*="display: block"], [role="dialog"]');
                if (!modal) return null;
                const body = modal.querySelector('.modal-body') || modal;
                const styles = Array.from(document.querySelectorAll('style, link[rel="stylesheet"]'))
                    .map(el => el.outerHTML).join('\\n');
                // Clona il contenuto rimuovendo eventuali bottoni Stampa/Chiudi o limiti di altezza/scroll
                const clone = body.cloneNode(true);
                clone.querySelectorAll('button, .modal-footer').forEach(b => b.remove());
                return `<!DOCTYPE html><html><head><meta charset="utf-8">${styles}
                <style>
                    html, body { background: #fff !important; margin: 0 !important; padding: 12px !important; overflow: visible !important; height: auto !important; }
                    * { max-height: none !important; overflow: visible !important; }
                </style></head><body>${clone.innerHTML}</body></html>`;
            }""")
            if modal_html:
                pop = self.context.new_page()
                try:
                    pop.set_content(modal_html, wait_until="load")
                    pop.wait_for_timeout(400)
                    self._save_page_as_pdf(pop, dest_pdf)
                finally:
                    pop.close()
                try:
                    btn_chiudi = self.page.locator(".modal button:has-text('Chiudi'), [role='dialog'] button:has-text('Chiudi')").first
                    if btn_chiudi.is_visible():
                        btn_chiudi.click()
                        self.page.wait_for_timeout(300)
                except Exception:
                    pass
                return

            self._save_page_as_pdf(self.page, dest_pdf)
        finally:
            try:
                self.page.remove_listener("download", _on_dl)
            except Exception:
                pass
            # Torna all'elenco fatture per l'eventuale fattura successiva
            try:
                if "dettaglio" in self.page.url.lower():
                    self.page.go_back(wait_until="domcontentloaded", timeout=10000)
                    self.page.wait_for_timeout(400)
            except Exception:
                pass

    def close(self):
        for obj, method in [(self.context, "close"), (self.browser, "close"), (self.playwright, "stop")]:
            if obj:
                try:
                    getattr(obj, method)()
                except Exception:
                    pass
        self.context = None
        self.browser = None
        self.playwright = None
        self.page = None
        self.is_logged_in = False


class AdeWorker(threading.Thread):
    """
    Worker thread dedicato per l'automazione Playwright dell'Agenzia delle Entrate.
    """

    def __init__(
        self,
        log_callback: Optional[Callable[[str, str], None]] = None,
        progress_callback: Optional[Callable[[float, str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        company_select_callback: Optional[Callable[[List[Dict[str, str]]], str]] = None,
        target_cf_callback: Optional[Callable[[str], str]] = None,
    ):
        super().__init__(daemon=True)
        self.queue = queue.Queue()
        self.log_callback = log_callback
        self.progress_callback = progress_callback
        self.cancel_event = cancel_event
        self.company_select_callback = company_select_callback
        self.target_cf_callback = target_cf_callback
        self.session: Optional[AdeFattureSession] = None
        self.running = True

    def run(self):
        try:
            import asyncio
            asyncio.set_event_loop(None)
        except Exception:
            pass
        self.session = AdeFattureSession(
            self.log_callback,
            self.progress_callback,
            self.cancel_event,
            self.company_select_callback,
            self.target_cf_callback,
        )
        while self.running:
            try:
                item = self.queue.get(timeout=0.5)
                if item is None:
                    break
                func, args, kwargs, callback, err_callback = item
                try:
                    res = func(self.session, *args, **kwargs)
                    if callback:
                        callback(res)
                except InterruptedError as ie:
                    if self.log_callback:
                        self.log_callback("Operazione interrotta dall'utente.", "warning")
                    if err_callback:
                        err_callback(ie)
                except Exception as e:
                    tb_str = traceback.format_exc()
                    if self.log_callback:
                        self.log_callback(f"Errore durante l'operazione: {e}", "error")
                    log_to_file(f"Errore worker: {e}\n{tb_str}", "ERROR")
                    if err_callback:
                        err_callback(e)
                finally:
                    self.queue.task_done()
            except queue.Empty:
                continue

        if self.session:
            try:
                self.session.close()
            except Exception:
                pass

    def submit(self, func, args=(), kwargs=None, callback=None, err_callback=None):
        if kwargs is None:
            kwargs = {}
        self.queue.put((func, args, kwargs, callback, err_callback))

    def stop(self):
        self.running = False
        self.queue.put(None)
