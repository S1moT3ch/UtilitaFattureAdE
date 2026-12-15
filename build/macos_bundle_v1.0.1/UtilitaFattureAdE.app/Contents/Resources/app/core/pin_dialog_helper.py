r"""
core/pin_dialog_helper.py
=========================
Modulo avanzato per il rilevamento, la diagnostica e la forzatura in primo piano (Foreground / Z-Order)
delle finestre di dialogo native per l'inserimento del PIN Smart Card / CNS
(Bit4id Universal Middleware, Windows Security / CredentialUIBroker, PKI Manager, Namirial, Aruba, ecc.)
in ambiente Windows a 64-bit.
"""

import os
import sys
import time
import threading
import subprocess
import ctypes
from ctypes import wintypes
from typing import Optional, Callable, Set


PIN_KEYWORDS = [
    "bit4",
    "pki manager",
    "smart card",
    "smartcard",
    "security provider",
    "sicurezza di windows",
    "windows security",
    "sicurezza windows",
    "inserimento pin",
    "inserire il pin",
    "inserire pin",
    "inserisci pin",
    "verifica pin",
    "immettere il pin",
    "immetti il pin",
    "enter pin",
    "namirial",
    "aruba",
    "infocert",
    "firma4ng",
    "minilector",
    "incard",
]


def allow_foreground_switch():
    """
    Informa Windows che il processo corrente autorizza qualsiasi altro processo a passare in primo piano,
    e azzera il ForegroundLockTimeout di sistema per la sessione corrente per consentire la visualizzazione
    immediata del dialogo senza blocchi o lampeggiamenti nella barra delle applicazioni.
    """
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
        user32.AllowSetForegroundWindow.restype = wintypes.BOOL
        user32.AllowSetForegroundWindow(0xFFFFFFFF)  # ASFW_ANY = -1

        # Disabilita il ForegroundLockTimeout di Windows per la sessione corrente (default 2147483647 ms)
        SPI_SETFOREGROUNDLOCKTIMEOUT = 0x2001
        SPIF_SENDCHANGE = 0x02
        user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
        user32.SystemParametersInfoW.restype = wintypes.BOOL
        user32.SystemParametersInfoW(SPI_SETFOREGROUNDLOCKTIMEOUT, 0, ctypes.c_void_p(0), SPIF_SENDCHANGE)
    except Exception:
        pass


def find_process_main_hwnd(pid: int) -> Optional[int]:
    """
    Individua ricorsivamente la vera finestra Win32 principale (toplevel con parent=0)
    appartenente al PID specificato.
    """
    if sys.platform != "win32" or not pid:
        return None
    try:
        user32 = ctypes.windll.user32
        main_hwnd = None
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def enum_cb(w_hwnd, lparam):
            nonlocal main_hwnd
            if not user32.IsWindowVisible(w_hwnd):
                return True
            w_pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(w_hwnd, ctypes.byref(w_pid))
            if w_pid.value == pid:
                if not user32.GetParent(w_hwnd):
                    main_hwnd = w_hwnd
                    return False
            return True

        user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
        return main_hwnd
    except Exception:
        return None


def force_window_to_foreground(
    hwnd: int,
    app_hwnd: Optional[int] = None,
    logger: Optional[Callable[[str, str], None]] = None
) -> bool:
    """
    Porta la finestra specificata da hwnd in primo piano e le assegna il focus di input.
    Supporta pienamente sia i dialoghi nativi Win32 standard (#32770) sia i moderni host XAML
    di sistema ('Credential Dialog Xaml Host' / CredentialUIBroker.exe) in Windows 10/11 x64,
    assicurando che l'applicazione principale rimanga aperta, ingrandita e visibile sullo sfondo
    senza essere ridotta a icona e senza subire sovrapposizioni da altre applicazioni.
    """
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        # Configurazione precisa di TUTTE le firme Win32 per architettura Windows x64
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.UINT
        ]
        user32.SetWindowPos.restype = wintypes.BOOL

        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL

        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.BringWindowToTop.restype = wintypes.BOOL

        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL

        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL

        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindow.restype = wintypes.BOOL

        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL

        user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
        user32.AllowSetForegroundWindow.restype = wintypes.BOOL

        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD

        user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        user32.AttachThreadInput.restype = wintypes.BOOL

        user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]
        user32.keybd_event.restype = None

        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND

        user32.SetActiveWindow.argtypes = [wintypes.HWND]
        user32.SetActiveWindow.restype = wintypes.HWND

        user32.SetFocus.argtypes = [wintypes.HWND]
        user32.SetFocus.restype = wintypes.HWND

        user32.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
        user32.SwitchToThisWindow.restype = None

        kernel32.GetLastError.argtypes = []
        kernel32.GetLastError.restype = wintypes.DWORD

        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD

        # 1. Autorizza switch foreground globale ed azzera il lock timeout di Windows
        allow_foreground_switch()

        # 2. Informazioni target e autorizzazione mirata al PID proprietario del dialogo PIN
        cls_buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls_buf, 256)
        cls_name = cls_buf.value.strip()

        target_pid = wintypes.DWORD()
        target_thread = user32.GetWindowThreadProcessId(hwnd, ctypes.byref(target_pid))
        target_pid_val = target_pid.value

        if target_pid_val > 0:
            user32.AllowSetForegroundWindow(target_pid_val)

        # 3. Individuazione finestra app se non fornita esplicitamente
        if not app_hwnd:
            app_hwnd = find_process_main_hwnd(os.getpid())

        # 4. Assicura che la finestra PIN sia mostrata (SW_RESTORE se ridotta, altrimenti SW_SHOW)
        SW_SHOW = 5
        SW_RESTORE = 9
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        else:
            user32.ShowWindow(hwnd, SW_SHOW)

        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_SHOWWINDOW = 0x0040
        SWP_NOACTIVATE = 0x0010

        # 5. Tentativo SetWindowPos diretto su hwnd (finestra popup PIN)
        HWND_TOP = ctypes.cast(ctypes.c_void_p(0), wintypes.HWND)
        top_res = user32.SetWindowPos(hwnd, HWND_TOP, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
        err_top = kernel32.GetLastError() if not top_res else 0

        HWND_TOPMOST = ctypes.cast(ctypes.c_void_p(-1), wintypes.HWND)
        topmost_res = user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
        err_topmost = kernel32.GetLastError() if not topmost_res else 0

        # 6. Assicura tassativamente che l'app principale (app_hwnd) rimanga NOTOPMOST
        # per non coprire mai le altre applicazioni dell'utente (Chrome, Excel, Word, ecc.)
        if app_hwnd and user32.IsWindow(app_hwnd):
            HWND_NOTOPMOST = ctypes.cast(ctypes.c_void_p(-2), wintypes.HWND)
            user32.SetWindowPos(app_hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

        # 7. AttachThreadInput: connette i thread di input per consentire il passaggio del focus
        cur_thread = kernel32.GetCurrentThreadId()
        fg_hwnd = user32.GetForegroundWindow()
        fg_thread = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
        app_thread = user32.GetWindowThreadProcessId(app_hwnd, None) if app_hwnd else 0

        attached_threads = []
        for tid in (fg_thread, target_thread, app_thread):
            if tid and tid != cur_thread and tid not in attached_threads:
                try:
                    if user32.AttachThreadInput(cur_thread, tid, True):
                        attached_threads.append(tid)
                except Exception:
                    pass

        user32.BringWindowToTop(hwnd)
        fg_res = user32.SetForegroundWindow(hwnd)
        err_fg = kernel32.GetLastError() if not fg_res else 0

        try:
            user32.SetActiveWindow(hwnd)
            user32.SetFocus(hwnd)
        except Exception:
            pass

        try:
            user32.SwitchToThisWindow(hwnd, True)
        except Exception:
            pass

        for tid in attached_threads:
            try:
                user32.AttachThreadInput(cur_thread, tid, False)
            except Exception:
                pass

        is_fg_now = (user32.GetForegroundWindow() == hwnd)

        if logger:
            logger(
                f"[PIN Focus Diagnostica] HWND: {hwnd} (PID: {target_pid_val}, Classe: '{cls_name}') | "
                f"SetWindowPos(HWND_TOPMOST): {bool(topmost_res)} (err={err_topmost}) | "
                f"SetForegroundWindow: {bool(fg_res)} (err={err_fg}) | "
                f"Focus confermato: {is_fg_now}",
                "info"
            )

        # 8. Pulsazione asincrona leggera per confermare il rendering (50ms, 150ms, 300ms)
        def _pulse_focus():
            for delay in (0.05, 0.15, 0.30):
                time.sleep(delay)
                try:
                    if not (user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd)):
                        break
                    if user32.GetForegroundWindow() != hwnd:
                        if target_pid_val > 0:
                            user32.AllowSetForegroundWindow(target_pid_val)
                        user32.BringWindowToTop(hwnd)
                        user32.SetForegroundWindow(hwnd)
                        user32.SwitchToThisWindow(hwnd, True)
                except Exception:
                    pass

        threading.Thread(target=_pulse_focus, daemon=True).start()

        return bool(top_res or topmost_res or fg_res)
    except Exception as e:
        if logger:
            logger(f"[PIN Focus Diagnostica] Errore forzatura foreground HWND {hwnd}: {e}", "warning")
        return False


_active_watcher_lock = threading.Lock()
_global_active_watcher: Optional["PinDialogWatcher"] = None


class PinDialogWatcher:
    """
    Watcher in background che monitora ad alta frequenza (ogni ~150ms) le finestre di sistema.
    Non appena rileva la comparsa della finestra del PIN (Bit4id, Namirial o Windows Security),
    la forza istantaneamente in primo piano e posiziona la finestra dell'applicazione subito
    dietro ad essa, mantenendo l'app visibile sullo sfondo.
    """
    def __init__(
        self,
        app_hwnd: Optional[int] = None,
        logger: Optional[Callable[[str, str], None]] = None,
        on_pin_shown: Optional[Callable[[int, str], None]] = None,
        on_pin_hidden: Optional[Callable[[], None]] = None
    ):
        self.app_hwnd = app_hwnd
        self.logger = logger
        self.on_pin_shown = on_pin_shown
        self.on_pin_hidden = on_pin_hidden
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._promoted_hwnds: Set[int] = set()
        self._active_pin_hwnd: Optional[int] = None

    @property
    def is_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self):
        global _global_active_watcher
        if sys.platform != "win32":
            return
        with _active_watcher_lock:
            if _global_active_watcher and _global_active_watcher.is_alive:
                # Se un watcher è già in esecuzione, evita duplicazioni di thread e aggiorna i riferimenti
                if self.app_hwnd:
                    _global_active_watcher.app_hwnd = self.app_hwnd
                if self.logger:
                    _global_active_watcher.logger = self.logger
                if self.on_pin_shown:
                    _global_active_watcher.on_pin_shown = self.on_pin_shown
                if self.on_pin_hidden:
                    _global_active_watcher.on_pin_hidden = self.on_pin_hidden
                return

            allow_foreground_switch()
            self._stop_event.clear()
            self._promoted_hwnds.clear()
            self._active_pin_hwnd = None
            self._thread = threading.Thread(target=self._run_loop, name="PinDialogWatcher", daemon=True)
            self._thread.start()
            _global_active_watcher = self

    def stop(self):
        global _global_active_watcher
        with _active_watcher_lock:
            self._stop_event.set()
            if self._thread and self._thread.is_alive():
                try:
                    self._thread.join(timeout=1.0)
                except Exception:
                    pass
            self._thread = None
            self._active_pin_hwnd = None
            if _global_active_watcher is self:
                _global_active_watcher = None

            # Assicura sempre che l'applicazione principale non resti in alcun modo TOPMOST
            try:
                if self.app_hwnd and ctypes.windll.user32.IsWindow(self.app_hwnd):
                    HWND_NOTOPMOST = ctypes.cast(ctypes.c_void_p(-2), wintypes.HWND)
                    ctypes.windll.user32.SetWindowPos(self.app_hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0010)
            except Exception:
                pass

    def _run_loop(self):
        user32 = ctypes.windll.user32
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        our_pid = os.getpid()

        def enum_windows_callback(hwnd, lparam):
            if self._stop_event.is_set():
                return False

            try:
                if not user32.IsWindowVisible(hwnd):
                    return True

                # Escludi le finestre appartenenti alla nostra applicazione
                target_pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(target_pid))
                if target_pid.value == our_pid:
                    return True

                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True

                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value.strip()
                if not title:
                    return True

                title_l = title.lower()

                # Escludi finestre di programmi noti
                if any(ign in title_l for ign in ["visual studio", "chrome", "firefox", "edge", "notepad", "esplora risorse"]):
                    return True

                # Verifica classe finestra
                cls_buf = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(hwnd, cls_buf, 256)
                cls_name = cls_buf.value.strip()

                # Verifica se il titolo corrisponde a una finestra di richiesta PIN
                is_pin_dlg = False
                for kw in PIN_KEYWORDS:
                    if kw in title_l:
                        is_pin_dlg = True
                        break

                if not is_pin_dlg:
                    # Match per parola singola "PIN"
                    if title_l == "pin" or " pin " in f" {title_l} " or "- pin" in title_l or ": pin" in title_l:
                        is_pin_dlg = True

                # Riconoscimento dialoghi Windows Credential Broker XAML o standard #32770
                if not is_pin_dlg:
                    if cls_name == "Credential Dialog Xaml Host":
                        is_pin_dlg = True
                    elif cls_name == "#32770" and any(k in title_l for k in ["sicurezza", "security", "autenticazione", "smart", "accesso", "pin", "provider"]):
                        is_pin_dlg = True

                if is_pin_dlg:
                    if hwnd not in self._promoted_hwnds:
                        self._promoted_hwnds.add(hwnd)
                        self._active_pin_hwnd = hwnd
                        if self.logger:
                            self.logger(
                                f"[PIN Focus Evento] Rilevata comparsa finestra PIN: '{title}' "
                                f"(HWND: {hwnd}, PID: {target_pid.value}, Classe: '{cls_name}'). "
                                "Assegnazione primo piano e focus...",
                                "info"
                            )
                        if self.on_pin_shown:
                            try:
                                self.on_pin_shown(hwnd, title)
                            except Exception:
                                pass

                        # Porta la finestra del PIN in primo piano e posiziona l'app subito dietro
                        force_window_to_foreground(hwnd, app_hwnd=self.app_hwnd, logger=self.logger)
            except Exception:
                pass

            return True

        cb = WNDENUMPROC(enum_windows_callback)

        while not self._stop_event.is_set():
            try:
                # Se avevamo una finestra PIN attiva, verifichiamo se è ancora visibile
                if self._active_pin_hwnd is not None:
                    is_alive = bool(user32.IsWindow(self._active_pin_hwnd) and user32.IsWindowVisible(self._active_pin_hwnd))
                    if not is_alive:
                        if self.logger:
                            self.logger(f"[PIN Focus Evento] Finestra PIN (HWND: {self._active_pin_hwnd}) chiusa/scomparsa. PIN inserito o dialogo chiuso.", "info")
                        if self.on_pin_hidden:
                            try:
                                self.on_pin_hidden()
                            except Exception:
                                pass
                        self._active_pin_hwnd = None

                user32.EnumWindows(cb, 0)
            except Exception:
                pass
            time.sleep(0.15)
