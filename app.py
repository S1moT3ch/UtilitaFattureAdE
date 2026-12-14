import os
import sys

os.environ.setdefault("NODE_SKIP_PLATFORM_CHECK", "1")
import math
import re
import threading
import subprocess
import webbrowser
from datetime import datetime, date
from dateutil.relativedelta import relativedelta
from pathlib import Path
from typing import Optional, List, Dict, Any, Callable, Tuple
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import customtkinter as ctk
from PIL import Image, ImageTk, ImageDraw

from core.config import (
    APP_NAME,
    APP_VERSION,
    load_config,
    save_config,
    get_config_file,
    LOG_DIR,
    LOG_FILE,
    log_to_file,
    cleanup_old_logs,
)
from core.ade_bot import AdeWorker, AdeFattureSession, AdeAuthenticationError
from core.browser_manager import BrowserNotFoundError, is_legacy_windows
from core.credentials_manager import load_users_from_excel
from core.smartcard_detector import get_smartcard_status, SmartCardInfo, format_expiry_date

ctk.set_appearance_mode("Light")
ctk.set_default_color_theme("blue")
ctk.set_default_color_theme("green")


def center_window(win: ctk.CTkToplevel, width: int, height: int):
    """Centra una finestra popup esattamente al centro dello schermo."""
    win.update_idletasks()
    sw = win.winfo_screenwidth()
    sh = win.winfo_screenheight()
    x = max(0, (sw - width) // 2)
    y = max(0, (sh - height) // 2)
    win.geometry(f"{width}x{height}+{x}+{y}")


def get_asset_path(filename: str) -> str:
    if hasattr(sys, "_MEIPASS"):
        base_dir = getattr(sys, "_MEIPASS")
    elif getattr(sys, "frozen", False):
        base_dir = os.path.dirname(sys.executable)
    else:
        base_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base_dir, "assets", filename)


_GLOBAL_ICON_PHOTOS: Optional[List[Any]] = None


def apply_window_icon(window):
    global _GLOBAL_ICON_PHOTOS
    try:
        ico_file = get_asset_path("app_icon.ico")
        png_file = get_asset_path("app_icon.png")

        if os.path.exists(png_file) and not getattr(window, "_icon_photos_applied", False):
            try:
                if _GLOBAL_ICON_PHOTOS is None:
                    src_img = Image.open(png_file)
                    _GLOBAL_ICON_PHOTOS = [
                        ImageTk.PhotoImage(src_img.resize((s, s), Image.Resampling.LANCZOS))
                        for s in (16, 20, 24, 28, 32, 40, 48, 64, 128, 256)
                    ]
                window._cached_icon_photos = _GLOBAL_ICON_PHOTOS
                window.iconphoto(True, *_GLOBAL_ICON_PHOTOS)
                window._icon_photos_applied = True
            except Exception:
                pass

        if sys.platform == "win32" and os.path.exists(ico_file):
            try:
                window.iconbitmap(ico_file)
            except Exception:
                pass
    except Exception:
        pass


def create_bootstrap_logout_icon(size: int = 16, color: Tuple[int, int, int] = (255, 255, 255)) -> Image.Image:
    scale = 4
    w = size * scale
    img = Image.new("RGBA", (w, w), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    stroke = max(2, int(1.5 * scale))
    pad = int(2 * scale)
    door_x = int(w * 0.56)
    draw.line([(door_x, pad), (pad, pad), (pad, w - pad), (door_x, w - pad)], fill=color + (255,), width=stroke)
    mid_y = w // 2
    arr_start = int(w * 0.38)
    arr_end = w - pad
    draw.line([(arr_start, mid_y), (arr_end, mid_y)], fill=color + (255,), width=stroke)
    head = int(w * 0.18)
    draw.line([(arr_end - head, mid_y - head), (arr_end, mid_y), (arr_end - head, mid_y + head)], fill=color + (255,), width=stroke)
    return img.resize((size, size), Image.Resampling.LANCZOS)


class CanvasSpinner(tk.Canvas):
    """Spinner vettoriale fluido ad alta definizione."""

    def __init__(self, master, size: int = 72, line_width: int = 4, **kwargs):
        super().__init__(master, width=size, height=size, highlightthickness=0, bd=0, **kwargs)
        self.size = size
        self.line_width = line_width
        self.angle = 0
        self._running = False
        self._job = None
        self._sync_bg()

    def _sync_bg(self):
        mode = ctk.get_appearance_mode()
        bg = "#161b22" if mode == "Dark" else "#ffffff"
        self.configure(bg=bg)

    def start(self):
        if self._running:
            return
        self._running = True
        self._animate()

    def stop(self):
        self._running = False
        if self._job:
            try:
                self.after_cancel(self._job)
            except Exception:
                pass
            self._job = None

    def _animate(self):
        if not self._running:
            return
        self._sync_bg()
        self.delete("all")
        pad = self.line_width + 4
        x0, y0, x1, y1 = pad, pad, self.size - pad, self.size - pad
        mode = ctk.get_appearance_mode()
        track_col = "#30363d" if mode == "Dark" else "#e5e7eb"
        arc_col = "#f59e0b" if mode == "Dark" else "#d97706"
        self.create_oval(x0, y0, x1, y1, outline=track_col, width=self.line_width)
        self.create_arc(x0, y0, x1, y1, start=self.angle, extent=110, style="arc", outline=arc_col, width=self.line_width)
        self.angle = (self.angle - 10) % 360
        self._job = self.after(20, self._animate)


class AnimatedProgressBar(tk.Canvas):
    """Barra di avanzamento arrotondata con animazione fluida."""

    def __init__(self, master, width: int = 480, height: int = 18, corner_radius: int = 9, **kwargs):
        super().__init__(master, width=width, height=height, highlightthickness=0, bd=0, **kwargs)
        self.bar_width = width
        self.bar_height = height
        self.radius = corner_radius
        self.target_val = 0.0
        self.curr_val = 0.0
        self._sync_bg()
        self._draw()

    def _sync_bg(self):
        mode = ctk.get_appearance_mode()
        self.configure(bg="#161b22" if mode == "Dark" else "#ffffff")

    def set(self, value: float):
        self.target_val = max(0.0, min(1.0, float(value)))
        self.curr_val = self.target_val
        self._draw()

    def _round_rect(self, x1, y1, x2, y2, r, **kwargs):
        pts = [
            x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
            x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
            x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
        ]
        return self.create_polygon(pts, smooth=True, **kwargs)

    def _draw(self):
        self._sync_bg()
        self.delete("all")
        mode = ctk.get_appearance_mode()
        track_col = "#21262d" if mode == "Dark" else "#e5e7eb"
        fill_col = "#10b981" if mode == "Dark" else "#0f766e"
        self._round_rect(0, 0, self.bar_width, self.bar_height, self.radius, fill=track_col, outline="")
        fw = int(self.bar_width * self.curr_val)
        if fw > self.radius * 2:
            self._round_rect(0, 0, fw, self.bar_height, self.radius, fill=fill_col, outline="")
        elif fw > 0:
            self.create_oval(0, 0, self.bar_height, self.bar_height, fill=fill_col, outline="")


class AdeTabSelector(ctk.CTkFrame):
    """Selettore tab con sottolineatura in stile Agenzia delle Entrate."""

    def __init__(self, master, values: List[str], command: Optional[Callable[[str], None]] = None, default_value: Optional[str] = None):
        super().__init__(master, fg_color="transparent")
        self.values = values
        self.command = command
        self.active_value = default_value or values[0]
        self.buttons: Dict[str, ctk.CTkButton] = {}
        self.lines: Dict[str, ctk.CTkFrame] = {}

        for i, val in enumerate(values):
            self.grid_columnconfigure(i, weight=1)
            btn = ctk.CTkButton(
                self,
                text=val,
                height=34,
                corner_radius=0,
                fg_color="transparent",
                hover_color=("#f1f5f9", "#21262d"),
                font=ctk.CTkFont(size=13, weight="bold"),
                command=lambda v=val: self._select(v),
            )
            btn.grid(row=0, column=i, sticky="ew")
            line = ctk.CTkFrame(self, height=2, corner_radius=0)
            line.grid(row=1, column=i, sticky="ew")
            self.buttons[val] = btn
            self.lines[val] = line

        self._refresh_styles()

    def _select(self, value: str):
        self.active_value = value
        self._refresh_styles()
        if self.command:
            self.command(value)

    def get(self) -> str:
        return self.active_value

    def set(self, value: str):
        if value in self.buttons:
            self.active_value = value
            self._refresh_styles()

    def _refresh_styles(self):
        for val, btn in self.buttons.items():
            line = self.lines[val]
            if val == self.active_value:
                btn.configure(text_color=("#0f766e", "#34d399"))
                line.configure(fg_color=("#0f766e", "#34d399"), height=2)
            else:
                btn.configure(text_color=("#6b7280", "#9ca3af"))
                line.configure(fg_color=("#e5e7eb", "#30363d"), height=1)


class UserSelectorDialog(ctk.CTkToplevel):
    """Finestra di selezione rapida utente da file Excel (.xls / .xlsx)."""

    def __init__(self, master, users: List[Dict[str, Any]], on_select: Callable[[Dict[str, Any]], None]):
        super().__init__(master)
        self.title(f"👥 Seleziona Utente — {APP_NAME}")
        self.geometry("760x510")
        self.minsize(640, 420)
        self.transient(master)
        self.grab_set()
        apply_window_icon(self)
        center_window(self, 760, 510)

        self.users = users
        self.on_select = on_select
        self.filtered_users = list(users)
        self.var_show_clear = ctk.BooleanVar(value=False)

        self._build_ui()
        self.bind("<Return>", lambda e: self._confirm_selection())
        self.bind("<Escape>", lambda e: self.destroy())

    def _build_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # Header
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 8))
        ctk.CTkLabel(hdr, text="👥", font=ctk.CTkFont(size=24)).pack(side="left", padx=(0, 12))
        hdr_txt = ctk.CTkFrame(hdr, fg_color="transparent")
        hdr_txt.pack(side="left", fill="x")
        ctk.CTkLabel(
            hdr_txt,
            text="Seleziona Utente per Login Rapido",
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color=("#0f172a", "#f8fafc"),
        ).pack(anchor="w")
        self.lbl_count = ctk.CTkLabel(
            hdr_txt,
            text=f"Visualizzati {len(self.users)} di {len(self.users)} utenti totali.",
            font=ctk.CTkFont(size=11),
            text_color=("#0f766e", "#34d399"),
        )
        self.lbl_count.pack(anchor="w")

        # Search bar
        self.entry_search = ctk.CTkEntry(
            self,
            placeholder_text="🔍  Cerca per Cognome, Nome, Codice Fiscale o P.IVA...",
            height=36,
            corner_radius=8,
        )
        self.entry_search.grid(row=1, column=0, sticky="ew", padx=20, pady=(4, 10))
        self.entry_search.bind("<KeyRelease>", lambda e: self._filter())
        self.after(100, self.entry_search.focus_set)

        # Tabella Treeview 5 colonne
        tbl_frame = ctk.CTkFrame(
            self,
            corner_radius=8,
            fg_color=("#ffffff", "#161b22"),
            border_width=1,
            border_color=("#cbd5e1", "#30363d"),
        )
        tbl_frame.grid(row=2, column=0, sticky="nsew", padx=20, pady=(0, 10))
        tbl_frame.grid_columnconfigure(0, weight=1)
        tbl_frame.grid_rowconfigure(0, weight=1)

        cols = ("nominativo", "cf", "pin", "pwd", "stato")
        self.tree_users = ttk.Treeview(tbl_frame, columns=cols, show="headings", selectmode="browse")
        self.tree_users.heading("nominativo", text="Nominativo / Ragione Sociale")
        self.tree_users.heading("cf", text="Codice Fiscale / P.IVA")
        self.tree_users.heading("pin", text="PIN Fisconline")
        self.tree_users.heading("pwd", text="Password")
        self.tree_users.heading("stato", text="Stato")

        self.tree_users.column("nominativo", width=230, anchor="w")
        self.tree_users.column("cf", width=155, anchor="center")
        self.tree_users.column("pin", width=110, anchor="center")
        self.tree_users.column("pwd", width=100, anchor="center")
        self.tree_users.column("stato", width=95, anchor="center")

        vsb = ttk.Scrollbar(tbl_frame, orient="vertical", command=self.tree_users.yview)
        self.tree_users.configure(yscrollcommand=vsb.set)
        self.tree_users.grid(row=0, column=0, sticky="nsew", padx=(2, 0), pady=2)
        vsb.grid(row=0, column=1, sticky="ns", pady=2, padx=(0, 2))

        self.tree_users.bind("<Double-1>", lambda e: self._confirm_selection())

        # Bottom bar
        btm = ctk.CTkFrame(self, fg_color="transparent")
        btm.grid(row=3, column=0, sticky="ew", padx=20, pady=(2, 16))

        ctk.CTkCheckBox(
            btm,
            text="Mostra credenziali in chiaro",
            variable=self.var_show_clear,
            font=ctk.CTkFont(size=12),
            command=self._render_list,
        ).pack(side="left")

        ctk.CTkButton(
            btm,
            text="✕  Annulla",
            width=100,
            height=34,
            corner_radius=8,
            fg_color=("#e2e8f0", "#21262d"),
            hover_color=("#cbd5e1", "#30363d"),
            text_color=("#0f172a", "#f8fafc"),
            command=self.destroy,
        ).pack(side="right", padx=(8, 0))

        ctk.CTkButton(
            btm,
            text="✓  Seleziona e Compila (Invio)",
            width=210,
            height=34,
            corner_radius=8,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color="#0f766e",
            hover_color="#115e59",
            text_color="#ffffff",
            command=self._confirm_selection,
        ).pack(side="right")

        self._render_list()

    def _filter(self):
        q = self.entry_search.get().strip().lower()
        if not q:
            self.filtered_users = list(self.users)
        else:
            self.filtered_users = [
                u for u in self.users
                if q in u.get("nominativo", "").lower() or q in u.get("cf", "").lower()
            ]
        self.lbl_count.configure(text=f"Visualizzati {len(self.filtered_users)} di {len(self.users)} utenti totali.")
        self._render_list()

    def _render_list(self):
        for iid in self.tree_users.get_children():
            self.tree_users.delete(iid)

        show_clear = self.var_show_clear.get()
        for idx, u in enumerate(self.filtered_users):
            pin_raw = u.get("pin", "")
            pwd_raw = u.get("password", "")
            has_pin = bool(pin_raw)
            has_pwd = bool(pwd_raw)

            if show_clear:
                pin_disp = pin_raw or "—"
                pwd_disp = pwd_raw or "—"
            else:
                pin_disp = ("•" * max(0, len(pin_raw) - 4) + pin_raw[-4:]) if has_pin else "—"
                pwd_disp = "••••••••" if has_pwd else "—"

            if has_pin and has_pwd:
                stato = "Completo"
            elif has_pin:
                stato = "Solo PIN"
            else:
                stato = "Incompleto"

            self.tree_users.insert(
                "",
                "end",
                iid=str(idx),
                values=(u.get("nominativo", ""), u.get("cf", ""), pin_disp, pwd_disp, stato),
            )

        children = self.tree_users.get_children()
        if children:
            self.tree_users.selection_set(children[0])
            self.tree_users.focus(children[0])

    def _confirm_selection(self):
        sel = self.tree_users.selection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(self.filtered_users):
            self.on_select(self.filtered_users[idx])
            self.destroy()


class CompanySelectorDialog(ctk.CTkToplevel):
    """Finestra modale per selezionare l'azienda delegata quando sono presenti più deleghe."""

    def __init__(self, master, options: List[Dict[str, str]]):
        super().__init__(master)
        self.title("Seleziona Azienda / Delega")
        self.geometry("560x400")
        self.transient(master)
        self.grab_set()
        apply_window_icon(self)
        center_window(self, 560, 400)

        self.result: str = options[0]["value"] if options else ""
        self.options = options

        ctk.CTkLabel(
            self,
            text="Seleziona l'azienda su cui operare:",
            font=ctk.CTkFont(size=15, weight="bold"),
        ).pack(padx=16, pady=(14, 8), anchor="w")

        scroll = ctk.CTkScrollableFrame(self)
        scroll.pack(fill="both", expand=True, padx=16, pady=(0, 14))

        for item in options:
            txt = item.get("text") or item.get("piva") or item.get("value")
            ctk.CTkButton(
                scroll,
                text=txt,
                anchor="w",
                height=36,
                fg_color=("#f1f5f9", "#1e293b"),
                hover_color=("#dbeafe", "#004781"),
                text_color=("#0f172a", "#f8fafc"),
                command=lambda v=item["value"]: self._pick(v),
            ).pack(fill="x", pady=3)

        self.protocol("WM_DELETE_WINDOW", self._cancel)

    def _pick(self, val: str):
        self.result = val
        self.destroy()

    def _cancel(self):
        self.destroy()


class SettingsDialog(ctk.CTkToplevel):
    """Finestra Impostazioni di Utilità Fatture AdE."""

    def __init__(self, master, config: dict, on_save: Callable[[dict], None]):
        super().__init__(master)
        self.title(f"Impostazioni — {APP_NAME}")
        self.geometry("620x560")
        self.transient(master)
        self.grab_set()
        apply_window_icon(self)
        center_window(self, 620, 540)

        self.config_data = dict(config)
        self.on_save = on_save
        self._build_ui()

    def _build_ui(self):
        scroll = ctk.CTkScrollableFrame(self)
        scroll.pack(fill="both", expand=True, padx=18, pady=16)

        ctk.CTkLabel(scroll, text="Preferenze Generali", font=ctk.CTkFont(size=16, weight="bold")).pack(anchor="w", pady=(0, 10))

        # Tema
        row_theme = ctk.CTkFrame(scroll, fg_color="transparent")
        row_theme.pack(fill="x", pady=6)
        ctk.CTkLabel(row_theme, text="Tema grafico:", width=180, anchor="w").pack(side="left")
        self.var_theme = ctk.StringVar(value=self.config_data.get("appearance_mode", "Light"))
        ctk.CTkOptionMenu(row_theme, values=["Light", "Dark"], variable=self.var_theme).pack(side="left")
        ctk.CTkOptionMenu(
            row_theme,
            values=["Light", "Dark"],
            variable=self.var_theme,
            fg_color="#0f766e",
            button_color="#115e59",
            button_hover_color="#134e4a",
        ).pack(side="left")

        # Browser headless
        self.var_headless = ctk.BooleanVar(value=bool(self.config_data.get("headless", False)))
        self.var_headless = ctk.BooleanVar(value=bool(self.config_data.get("headless", True)))
        ctk.CTkCheckBox(
            scroll,
            text="Esegui browser in background (modalità invisibile / headless)",
            variable=self.var_headless,
            fg_color="#0f766e",
            hover_color="#115e59",
        ).pack(anchor="w", pady=8)

        # Sottocartelle
        self.var_sub_comp = ctk.BooleanVar(value=bool(self.config_data.get("subfolder_per_company", True)))
        ctk.CTkCheckBox(
            scroll,
            text="Crea sottocartella dedicata per ciascuna Azienda / P.IVA",
            variable=self.var_sub_comp,
        ).pack(anchor="w", pady=4)

        self.var_sub_type = ctk.BooleanVar(value=bool(self.config_data.get("subfolder_per_type", True)))
        ctk.CTkCheckBox(
            scroll,
            text="Separa i PDF in sottocartelle Fatture_Emessa / Fatture_Ricevuta",
            variable=self.var_sub_type,
        ).pack(anchor="w", pady=4)

        self.var_save_xml = ctk.BooleanVar(value=bool(self.config_data.get("save_xml_too", False)))
        ctk.CTkCheckBox(
            scroll,
            text="Conserva anche il file .xml / .p7m originale accanto al PDF",
            variable=self.var_save_xml,
        ).pack(anchor="w", pady=4)

        row_mkt = ctk.CTkFrame(scroll, fg_color="transparent")
        row_mkt.pack(fill="x", pady=6)
        ctk.CTkLabel(row_mkt, text="Modello PDF (MKT.it):", width=180, anchor="w").pack(side="left")
        curr_model_label = "Formato Ministeriale" if self.config_data.get("mkt_pdf_model") == "mini" else "Formato Compatto"
        self.var_mkt_model = ctk.StringVar(value=curr_model_label)
        ctk.CTkOptionMenu(row_mkt, values=["Formato Compatto", "Formato Ministeriale"], variable=self.var_mkt_model).pack(side="left")

        # Cartella Output
        ctk.CTkLabel(scroll, text="Cartella Base Salvataggio:", font=ctk.CTkFont(weight="bold")).pack(anchor="w", pady=(12, 4))
        ctk.CTkLabel(scroll, text="Cartella Base Salvataggio (Fatture_AdE):", font=ctk.CTkFont(weight="bold")).pack(anchor="w", pady=(12, 4))
        row_out = ctk.CTkFrame(scroll, fg_color="transparent")
        row_out.pack(fill="x", pady=(0, 8))
        self.entry_out = ctk.CTkEntry(row_out)
        self.entry_out.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.entry_out.insert(0, self.config_data.get("output_dir", ""))
        ctk.CTkButton(row_out, text="Sfoglia...", width=80, command=self._browse_out).pack(side="right")
        ctk.CTkButton(row_out, text="Sfoglia...", width=80, fg_color="#0f766e", hover_color="#115e59", command=self._browse_out).pack(side="right")

        # File Excel Credenziali
        ctk.CTkLabel(scroll, text="File Excel Elenco Credenziali (.xls / .xlsx):", font=ctk.CTkFont(weight="bold")).pack(anchor="w", pady=(10, 4))
        row_xls = ctk.CTkFrame(scroll, fg_color="transparent")
        row_xls.pack(fill="x", pady=(0, 8))
        self.entry_xls = ctk.CTkEntry(row_xls)
        self.entry_xls.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.entry_xls.insert(0, self.config_data.get("credentials_excel_path", ""))
        ctk.CTkButton(row_xls, text="Sfoglia...", width=80, command=self._browse_xls).pack(side="right")
        ctk.CTkButton(row_xls, text="Sfoglia...", width=80, fg_color="#0f766e", hover_color="#115e59", command=self._browse_xls).pack(side="right")

        # Custom Browser Path
        ctk.CTkLabel(scroll, text="Percorso Browser Personalizzato (opzionale):", font=ctk.CTkFont(weight="bold")).pack(anchor="w", pady=(10, 4))
        row_brw = ctk.CTkFrame(scroll, fg_color="transparent")
        row_brw.pack(fill="x", pady=(0, 8))
        self.entry_browser = ctk.CTkEntry(row_brw, placeholder_text="Lascia vuoto per rilevamento automatico")
        self.entry_browser.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.entry_browser.insert(0, self.config_data.get("custom_browser_path", ""))
        ctk.CTkButton(row_brw, text="Sfoglia...", width=80, command=self._browse_exe).pack(side="right")
        ctk.CTkButton(row_brw, text="Sfoglia...", width=80, fg_color="#0f766e", hover_color="#115e59", command=self._browse_exe).pack(side="right")

        # Retention Log
        row_ret = ctk.CTkFrame(scroll, fg_color="transparent")
        row_ret.pack(fill="x", pady=(10, 8))
        ctk.CTkLabel(row_ret, text="Conservazione log (giorni):", width=180, anchor="w").pack(side="left")
        self.entry_ret = ctk.CTkEntry(row_ret, width=80)
        self.entry_ret.pack(side="left")
        self.entry_ret.insert(0, str(self.config_data.get("log_retention_days", 15)))

        # Bottoni Salva / Annulla
        btn_bar = ctk.CTkFrame(self, fg_color="transparent")
        btn_bar.pack(fill="x", padx=18, pady=(0, 14))
        ctk.CTkButton(btn_bar, text="Annulla", fg_color="#64748b", hover_color="#475569", command=self.destroy).pack(side="right", padx=(8, 0))
        ctk.CTkButton(btn_bar, text="Salva Impostazioni", fg_color="#0f766e", hover_color="#115e59", command=self._save).pack(side="right")

    def _browse_out(self):
        d = filedialog.askdirectory(initialdir=self.entry_out.get() or str(Path.home()))
        if d:
            self.entry_out.delete(0, "end")
            self.entry_out.insert(0, d)

    def _browse_xls(self):
        f = filedialog.askopenfilename(filetypes=[("Excel", "*.xls *.xlsx")])
        if f:
            self.entry_xls.delete(0, "end")
            self.entry_xls.insert(0, f)

    def _browse_exe(self):
        f = filedialog.askopenfilename(filetypes=[("Eseguibile", "*.exe"), ("Tutti i file", "*.*")])
        if f:
            self.entry_browser.delete(0, "end")
            self.entry_browser.insert(0, f)

    def _save(self):
        self.config_data["appearance_mode"] = self.var_theme.get()
        self.config_data["headless"] = self.var_headless.get()
        self.config_data["subfolder_per_company"] = self.var_sub_comp.get()
        self.config_data["subfolder_per_type"] = self.var_sub_type.get()
        self.config_data["save_xml_too"] = self.var_save_xml.get()
        self.config_data["mkt_pdf_model"] = "mini" if "ministeriale" in self.var_mkt_model.get().lower() else "comp"
        self.config_data["output_dir"] = self.entry_out.get().strip() or str(Path.home() / "Documents" / "Fatture_AdE")
        self.config_data["credentials_excel_path"] = self.entry_xls.get().strip()
        self.config_data["custom_browser_path"] = self.entry_browser.get().strip()
        try:
            self.config_data["log_retention_days"] = max(1, int(self.entry_ret.get().strip()))
        except Exception:
            self.config_data["log_retention_days"] = 15

        self.on_save(self.config_data)
        self.destroy()


class UtilitaFattureApp(ctk.CTk):
    """
    Applicazione desktop 'Utilità Fatture AdE' per la consultazione e lo scaricamento
    in PDF delle Fatture Emesse e Ricevute dal portale dell'Agenzia delle Entrate.
    """

    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} — Agenzia delle Entrate (v{APP_VERSION})")
        self.geometry("1240x860")
        self.minsize(1050, 720)

        if sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SCTechnologies.UtilitaFattureAdE.1")
            except Exception:
                pass
        apply_window_icon(self)
        self.after(50, lambda: self.state("zoomed"))

        self.config = load_config()
        try:
            log_to_file("=================================================================", "INFO")
            log_to_file(f"Avvio applicativo {APP_NAME} v{APP_VERSION}", "INFO")
            log_to_file(f"File configurazione: {get_config_file()}", "INFO")
            retention = int(self.config.get("log_retention_days", 15))
            if retention > 0:
                cleanup_old_logs(retention)
        except Exception:
            pass

        initial_appearance = str(self.config.get("appearance_mode", "Light")).capitalize()
        if initial_appearance in ("Light", "Dark", "System"):
            ctk.set_appearance_mode(initial_appearance)

        self.worker: Optional[AdeWorker] = None
        self.cancel_event = threading.Event()
        self.is_busy = False
        self.current_screen = "login"
        self.active_piva = ""
        self.active_company_name = ""
        self._users_list: List[Dict[str, Any]] = []
        self._invoices_data: List[Dict[str, Any]] = []
        self._filtered_invoices: List[Dict[str, Any]] = []
        self._current_tipo_fattura = "emesse"

        self.configure(fg_color=("#f3f4f6", "#111317"))
        self.protocol("WM_DELETE_WINDOW", self._on_window_close_request)

        self._setup_ui()
        self._apply_treeview_theme()
        self._set_default_dates()
        self._reload_credentials_from_excel()

        self.bind_all("<Control-a>", lambda e: self._open_user_selector())
        self.bind_all("<Control-s>", lambda e: self._open_settings())
        self.bind("<Return>", self._on_enter_pressed)

        self._show_screen("login")
        self.after(150, self._set_initial_focus)

    def _setup_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=0)
        self.grid_rowconfigure(1, weight=1)
        self.grid_rowconfigure(2, weight=0)

        # 1. TOP BAR ISTITUZIONALE GRAPHITE (#1c2128) CON LOGO SCTECHNOLOGIES
        self.top_bar = ctk.CTkFrame(self, height=50, corner_radius=0, fg_color="#1c2128")
        self.top_bar.grid(row=0, column=0, sticky="ew")
        self.top_bar.pack_propagate(False)

        logo_path = get_asset_path("sctechnologies_header_custom.png")
        if os.path.exists(logo_path):
            self.header_logo_img = ctk.CTkImage(
                light_image=Image.open(logo_path),
                dark_image=Image.open(logo_path),
                size=(192, 34),
            )
            ctk.CTkLabel(self.top_bar, image=self.header_logo_img, text="").pack(side="left", padx=(18, 12), pady=8)
        else:
            ctk.CTkLabel(
                self.top_bar,
                text="SCTechnologies",
                font=ctk.CTkFont(size=15, weight="bold"),
                text_color="#ffffff",
            ).pack(side="left", padx=20, pady=8)

        self.header_right = ctk.CTkFrame(self.top_bar, fg_color="transparent")
        self.header_right.pack(side="right", padx=16, pady=10)

        logout_pil_img = create_bootstrap_logout_icon(16, color=(255, 255, 255))
        self.logout_icon = ctk.CTkImage(light_image=logout_pil_img, dark_image=logout_pil_img, size=(16, 16))

        self.btn_header_logout = ctk.CTkButton(
            self.header_right,
            text=" Disconnetti",
            image=self.logout_icon,
            compound="left",
            width=116,
            height=28,
            corner_radius=6,
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color="#8b1e28",
            hover_color="#991b1b",
            border_width=1,
            border_color="#f87171",
            text_color="#ffffff",
            command=self._on_logout,
        )

        self.btn_header_settings = ctk.CTkButton(
            self.header_right,
            text="⚙ Impostazioni",
            width=116,
            height=28,
            corner_radius=6,
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color="#2d333b",
            hover_color="#373e47",
            border_width=1,
            border_color="#0f766e",
            text_color="#ffffff",
            command=self._open_settings,
        )

        # 2. MAIN CONTAINER (tutte le schermate grigliate una volta sola -> switch istantaneo con tkraise)
        self.main_container = ctk.CTkFrame(self, fg_color="transparent")
        self.main_container.grid(row=1, column=0, sticky="nsew", padx=16, pady=12)
        self.main_container.grid_columnconfigure(0, weight=1)
        self.main_container.grid_rowconfigure(0, weight=1)

        self._build_screen_login()
        self._build_screen_progress()
        self._build_screen_choose_type()
        self._build_screen_results()

        for scr in (self.screen_login, self.screen_progress, self.screen_choose_type, self.screen_results):
            scr.grid(row=0, column=0, sticky="nsew")

        # 3. FOOTER BAR ISTITUZIONALE (#1c2128)
        self.footer_bar = ctk.CTkFrame(self, height=28, corner_radius=0, fg_color="#1c2128")
        self.footer_bar.grid(row=2, column=0, sticky="ew")
        self.footer_bar.pack_propagate(False)

        ctk.CTkLabel(
            self.footer_bar,
            text=f"{APP_NAME} v{APP_VERSION}  •  Sviluppato da SC Technologies",
            font=ctk.CTkFont(size=11),
            text_color="#d1d5db",
        ).pack(side="right", padx=20)

    def _build_screen_login(self):
        self.screen_login = ctk.CTkFrame(self.main_container, fg_color="transparent")
        self.screen_login.grid_columnconfigure(0, weight=1)
        self.screen_login.grid_rowconfigure(0, weight=1)

        center_wrapper = ctk.CTkFrame(self.screen_login, fg_color="transparent")
        center_wrapper.place(relx=0.5, rely=0.5, anchor="center")

        ade_logo_light = get_asset_path("logo_ade_light.png")
        ade_logo_dark = get_asset_path("logo_ade_dark.png")
        if os.path.exists(ade_logo_light) and os.path.exists(ade_logo_dark):
            self.ade_login_logo_img = ctk.CTkImage(
                light_image=Image.open(ade_logo_light),
                dark_image=Image.open(ade_logo_dark),
                size=(182, 56),
            )
            ctk.CTkLabel(center_wrapper, image=self.ade_login_logo_img, text="").pack(pady=(0, 12))

        ctk.CTkLabel(
            center_wrapper,
            text="Accedi all'area riservata",
            font=ctk.CTkFont(size=25, weight="bold"),
            text_color=("#0f172a", "#f8fafc"),
        ).pack(pady=(0, 16))

        login_card = ctk.CTkFrame(
            center_wrapper,
            width=480,
            corner_radius=12,
            fg_color=("#ffffff", "#161b22"),
            border_width=1,
            border_color=("#cbd5e1", "#30363d"),
        )
        login_card.pack()

        self.seg_login_mode = AdeTabSelector(
            login_card,
            values=["Fisconline/Entratel", "Smart Card / CNS"],
            command=self._on_login_mode_changed,
            default_value="Fisconline/Entratel",
        )
        self.seg_login_mode.pack(fill="x", padx=34, pady=(20, 0))

        # --- Card Fisconline / Entratel (stile pulito come screenshot) ---
        self.card_fisconline = ctk.CTkFrame(login_card, fg_color="transparent")
        self.card_fisconline.pack(fill="x", padx=32, pady=(14, 26))

        ctk.CTkLabel(
            self.card_fisconline,
            text="Accedi con le credenziali dell'Agenzia delle Entrate (Fisconline o Entratel).",
            font=ctk.CTkFont(size=12),
            text_color=("#475569", "#94a3b8"),
            wraplength=400,
            justify="left",
        ).pack(anchor="w", pady=(0, 14))

        # Banner errore login
        self.login_error_box = ctk.CTkFrame(
            self.card_fisconline,
            fg_color=("#fee2e2", "#450a0a"),
            border_width=1,
            border_color=("#ef4444", "#b91c1c"),
            corner_radius=8,
        )
        self.lbl_login_error_msg = ctk.CTkLabel(
            self.login_error_box,
            text="",
            font=ctk.CTkFont(size=11),
            text_color=("#991b1b", "#fca5a5"),
            wraplength=390,
            justify="left",
        )
        self.lbl_login_error_msg.pack(anchor="w", padx=12, pady=8)

        # Campo CF
        ctk.CTkLabel(
            self.card_fisconline,
            text="Codice Fiscale / Nome Utente:",
            font=ctk.CTkFont(size=12, weight="bold"),
        ).pack(anchor="w", pady=(0, 4))

        self.entry_cf = ctk.CTkEntry(
            self.card_fisconline,
            width=400,
            height=40,
            corner_radius=8,
            placeholder_text="Codice Fiscale",
            border_color=("#cbd5e1", "#30363d"),
        )
        self.entry_cf.pack(fill="x", pady=(0, 12))
        if self.config.get("cf"):
            self.entry_cf.insert(0, self.config["cf"])

        # Password con pulsante mostra/nascondi
        ctk.CTkLabel(
            self.card_fisconline,
            text="Password:",
            font=ctk.CTkFont(size=12, weight="bold"),
        ).pack(anchor="w", pady=(0, 4))

        row_pwd = ctk.CTkFrame(self.card_fisconline, fg_color="transparent")
        row_pwd.pack(fill="x", pady=(0, 12))
        row_pwd.grid_columnconfigure(0, weight=1)

        self.entry_password = ctk.CTkEntry(
            row_pwd,
            height=40,
            corner_radius=8,
            show="•",
            placeholder_text="Password Fisconline",
            border_color=("#cbd5e1", "#30363d"),
        )
        self.entry_password.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        if self.config.get("password"):
            self.entry_password.insert(0, self.config["password"])

        self._pwd_visible = False
        self.btn_toggle_pwd = ctk.CTkButton(
            row_pwd,
            text="👁",
            width=40,
            height=40,
            corner_radius=8,
            fg_color=("#f8fafc", "#21262d"),
            hover_color=("#e2e8f0", "#30363d"),
            text_color=("#475569", "#cbd5e1"),
            border_width=1,
            border_color=("#cbd5e1", "#30363d"),
            command=self._toggle_pwd_visibility,
        )
        self.btn_toggle_pwd.grid(row=0, column=1)

        # PIN con pulsante mostra/nascondi
        ctk.CTkLabel(
            self.card_fisconline,
            text="Codice PIN Fisconline:",
            font=ctk.CTkFont(size=12, weight="bold"),
        ).pack(anchor="w", pady=(0, 4))

        row_pin = ctk.CTkFrame(self.card_fisconline, fg_color="transparent")
        row_pin.pack(fill="x", pady=(0, 18))
        row_pin.grid_columnconfigure(0, weight=1)

        self.entry_pin = ctk.CTkEntry(
            row_pin,
            height=40,
            corner_radius=8,
            show="•",
            placeholder_text="PIN Fisconline / Entratel",
            border_color=("#cbd5e1", "#30363d"),
        )
        self.entry_pin.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        if self.config.get("pin"):
            self.entry_pin.insert(0, self.config["pin"])

        self._pin_visible = False
        self.btn_toggle_pin = ctk.CTkButton(
            row_pin,
            text="👁",
            width=40,
            height=40,
            corner_radius=8,
            fg_color=("#f8fafc", "#21262d"),
            hover_color=("#e2e8f0", "#30363d"),
            text_color=("#475569", "#cbd5e1"),
            border_width=1,
            border_color=("#cbd5e1", "#30363d"),
            command=self._toggle_pin_visibility,
        )
        self.btn_toggle_pin.grid(row=0, column=1)

        self.btn_login = ctk.CTkButton(
            self.card_fisconline,
            text="Accedi",
            height=42,
            corner_radius=8,
            font=ctk.CTkFont(size=14, weight="bold"),
            fg_color="#0f766e",
            hover_color="#115e59",
            command=self._start_login_process,
        )
        self.btn_login.pack(fill="x")

        # --- Card Smart Card / CNS ---
        self.card_cns = ctk.CTkFrame(login_card, fg_color="transparent")
        self.lbl_cns_status = ctk.CTkLabel(
            self.card_cns,
            text="Verifica lettore Smart Card / CNS in corso...",
            font=ctk.CTkFont(size=12),
            wraplength=410,
            justify="left",
        )
        self.lbl_cns_status.pack(anchor="w", pady=(0, 14))

        self.btn_login_cns = ctk.CTkButton(
            self.card_cns,
            text="🔐 Accedi con Smart Card / CNS",
            height=42,
            corner_radius=8,
            font=ctk.CTkFont(size=14, weight="bold"),
            fg_color="#0f766e",
            hover_color="#115e59",
            command=self._start_login_process_cns,
        )
        self.btn_login_cns.pack(fill="x", pady=(0, 10))

        ctk.CTkButton(
            self.card_cns,
            text="🔄 Aggiorna stato Smart Card",
            height=32,
            fg_color=("#f1f5f9", "#21262d"),
            text_color=("#334155", "#cbd5e1"),
            command=self._refresh_cns_status,
        ).pack(fill="x")

    def _on_login_mode_changed(self, mode: str):
        if mode == "Fisconline/Entratel":
            self.card_cns.pack_forget()
            self.card_fisconline.pack(fill="x", padx=34, pady=(14, 24))
        else:
            self.card_fisconline.pack_forget()
            self.card_cns.pack(fill="x", padx=34, pady=(14, 24))
            self._refresh_cns_status()

    def _refresh_cns_status(self):
        try:
            info: SmartCardInfo = get_smartcard_status()
            if info and info.has_certificate:
                exp = format_expiry_date(info.valid_to) if hasattr(info, "valid_to") else ""
                self.lbl_cns_status.configure(
                    text=f"✅ Certificato rilevato: {info.subject_cn or 'Smart Card'}\nScadenza: {exp}",
                    text_color=("#15803d", "#4ade80"),
                )
            else:
                self.lbl_cns_status.configure(
                    text="⚠️ Nessuna Smart Card / CNS rilevata. Inserisci il dispositivo nel lettore e riprova.",
                    text_color=("#b45309", "#fbbf24"),
                )
        except Exception as e:
            self.lbl_cns_status.configure(text=f"Stato lettore CNS: {e}", text_color="#64748b")

    def _build_screen_progress(self):
        self.screen_progress = ctk.CTkFrame(self.main_container, fg_color="transparent")
        self.screen_progress.grid_columnconfigure(0, weight=1)
        self.screen_progress.grid_rowconfigure(0, weight=1)

        center_card = ctk.CTkFrame(
            self.screen_progress,
            width=640,
            corner_radius=18,
            fg_color=("#ffffff", "#161b22"),
            border_width=1,
            border_color=("#cbd5e1", "#30363d"),
        )
        center_card.place(relx=0.5, rely=0.5, anchor="center")

        pad_box = ctk.CTkFrame(center_card, fg_color="transparent")
        pad_box.pack(fill="x", padx=36, pady=32)

        self.big_spinner = CanvasSpinner(pad_box, size=72, line_width=4)
        self.big_spinner.pack(pady=(0, 14))

        self.lbl_big_perc = ctk.CTkLabel(
            pad_box,
            text="0%",
            font=ctk.CTkFont(size=36, weight="bold"),
            text_color=("#ea580c", "#fb923c"),
        )
        self.lbl_big_perc.pack(pady=(0, 10))

        self.big_progress_bar = AnimatedProgressBar(pad_box, width=480, height=18, corner_radius=9)
        self.big_progress_bar.pack(pady=(0, 18))

        self.box_single_line = ctk.CTkFrame(
            pad_box,
            height=44,
            corner_radius=8,
            fg_color=("#f8fafc", "#0d1117"),
            border_width=1,
            border_color=("#cbd5e1", "#21262d"),
        )
        self.box_single_line.pack(fill="x", pady=(0, 22))
        self.box_single_line.pack_propagate(False)

        inner_box = ctk.CTkFrame(self.box_single_line, fg_color="transparent")
        inner_box.place(relx=0.5, rely=0.5, anchor="center")

        ctk.CTkLabel(inner_box, text="⚡", font=ctk.CTkFont(size=14)).pack(side="left", padx=(0, 8))
        self.lbl_single_line_status = ctk.CTkLabel(
            inner_box,
            text="Avvio worker Playwright per Agenzia delle Entrate...",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=("#003366", "#f8fafc"),
            anchor="center",
        )
        self.lbl_single_line_status.pack(side="left")

        self.btn_stop = ctk.CTkButton(
            pad_box,
            text="⏹  INTERROMPI OPERAZIONE",
            font=ctk.CTkFont(size=12, weight="bold"),
            height=38,
            corner_radius=8,
            fg_color=("#fee2e2", "#450a0a"),
            hover_color=("#fecaca", "#7f1d1d"),
            text_color="#dc2626",
            border_width=1,
            border_color="#fca5a5",
            command=self._stop_process,
        )
        self.btn_stop.pack()

    def _build_screen_choose_type(self):
        """Schermata intermedia post-login per scegliere Fatture Emesse o Fatture Ricevute."""
        self.screen_choose_type = ctk.CTkFrame(self.main_container, fg_color="transparent")
        self.screen_choose_type.grid_columnconfigure(0, weight=1)
        self.screen_choose_type.grid_rowconfigure(0, weight=1)

        center_box = ctk.CTkFrame(self.screen_choose_type, fg_color="transparent")
        center_box.place(relx=0.5, rely=0.5, anchor="center")

        self.lbl_choose_company = ctk.CTkLabel(
            center_box,
            text="🏢 Utenza connessa",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=("#0f766e", "#34d399"),
        )
        self.lbl_choose_company.pack(pady=(0, 6))

        ctk.CTkLabel(
            center_box,
            text="Quali fatture desideri consultare?",
            font=ctk.CTkFont(size=24, weight="bold"),
            text_color=("#111827", "#f9fafb"),
        ).pack(pady=(0, 6))

        ctk.CTkLabel(
            center_box,
            text="Seleziona la sezione del portale Agenzia delle Entrate da caricare.",
            font=ctk.CTkFont(size=13),
            text_color=("#4b5563", "#9ca3af"),
        ).pack(pady=(0, 22))

        cards_row = ctk.CTkFrame(center_box, fg_color="transparent")
        cards_row.pack()

        # Card Emesse
        card_em = ctk.CTkFrame(
            cards_row,
            width=260,
            height=210,
            corner_radius=14,
            fg_color=("#ffffff", "#1c2128"),
            border_width=1,
            border_color=("#d1d5db", "#30363d"),
        )
        card_em.grid(row=0, column=0, padx=12)
        card_em.pack_propagate(False)

        ctk.CTkLabel(card_em, text="📤", font=ctk.CTkFont(size=38)).pack(pady=(22, 8))
        ctk.CTkLabel(card_em, text="Fatture Emesse", font=ctk.CTkFont(size=17, weight="bold")).pack(pady=(0, 4))
        ctk.CTkLabel(
            card_em,
            text="Consulta ed esporta \nle fatture emesse verso clienti.",
            font=ctk.CTkFont(size=11),
            text_color=("#6b7280", "#9ca3af"),
            justify="center",
        ).pack(pady=(0, 14))
        ctk.CTkButton(
            card_em,
            text="Apri Emesse",
            width=180,
            height=36,
            corner_radius=8,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color="#0f766e",
            hover_color="#115e59",
            command=lambda: self._choose_invoice_type("emesse"),
        ).pack()

        # Card Ricevute
        card_ric = ctk.CTkFrame(
            cards_row,
            width=260,
            height=210,
            corner_radius=14,
            fg_color=("#ffffff", "#1c2128"),
            border_width=1,
            border_color=("#d1d5db", "#30363d"),
        )
        card_ric.grid(row=0, column=1, padx=12)
        card_ric.pack_propagate(False)

        ctk.CTkLabel(card_ric, text="📥", font=ctk.CTkFont(size=38)).pack(pady=(22, 8))
        ctk.CTkLabel(card_ric, text="Fatture Ricevute", font=ctk.CTkFont(size=17, weight="bold")).pack(pady=(0, 4))
        ctk.CTkLabel(
            card_ric,
            text="Consulta ed esporta \nle fatture ricevute da fornitori.",
            font=ctk.CTkFont(size=11),
            text_color=("#6b7280", "#9ca3af"),
            justify="center",
        ).pack(pady=(0, 14))
        ctk.CTkButton(
            card_ric,
            text="Apri Ricevute",
            width=180,
            height=36,
            corner_radius=8,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color="#d97706",
            hover_color="#b45309",
            command=lambda: self._choose_invoice_type("ricevute"),
        ).pack()

    def _build_screen_results(self):
        self.screen_results = ctk.CTkFrame(self.main_container, fg_color="transparent")
        self.screen_results.grid_columnconfigure(0, weight=1)
        self.screen_results.grid_rowconfigure(3, weight=1)

        # 1. BARRA AZIENDA CONNESSA & TIPO FATTURE
        top_bar = ctk.CTkFrame(
            self.screen_results,
            height=50,
            corner_radius=12,
            fg_color=("#ffffff", "#161b22"),
            border_width=1,
            border_color=("#cbd5e1", "#30363d"),
        )
        top_bar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        top_bar.grid_columnconfigure(0, weight=1)

        self.lbl_active_company = ctk.CTkLabel(
            top_bar,
            text="🏢 Utenza Attiva: Rilevamento...",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=("#0f766e", "#34d399"),
        )
        self.lbl_active_company.grid(row=0, column=0, padx=14, pady=10, sticky="w")

        self.seg_tipo_fattura = AdeTabSelector(
            top_bar,
            values=["Fatture Emesse", "Fatture Ricevute"],
            command=self._on_tipo_fattura_changed,
            default_value="Fatture Emesse",
        )
        self.seg_tipo_fattura.grid(row=0, column=1, padx=14, pady=7, sticky="e")

        # 2. PANNELLO PERIODO, DESTINAZIONE & AZIONI PDF
        panel_ctrl = ctk.CTkFrame(
            self.screen_results,
            corner_radius=12,
            fg_color=("#ffffff", "#161b22"),
            border_width=1,
            border_color=("#cbd5e1", "#30363d"),
        )
        panel_ctrl.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        panel_ctrl.grid_columnconfigure(0, weight=2)
        panel_ctrl.grid_columnconfigure(1, weight=3)
        panel_ctrl.grid_columnconfigure(2, weight=2)

        # Col 0: Periodo
        col_dates = ctk.CTkFrame(panel_ctrl, fg_color="transparent")
        col_dates.grid(row=0, column=0, padx=14, pady=10, sticky="nsew")

        ctk.CTkLabel(
            col_dates,
            text="Periodo Ricerca (Dal — Al):",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=("#334155", "#cbd5e1"),
        ).pack(anchor="w", pady=(0, 3))

        row_d = ctk.CTkFrame(col_dates, fg_color="transparent")
        row_d.pack(fill="x", pady=(0, 4))
        row_d.grid_columnconfigure(0, weight=1)
        row_d.grid_columnconfigure(1, weight=1)

        self.entry_date_from = ctk.CTkEntry(row_d, height=32, placeholder_text="Dal: GG/MM/AAAA")
        self.entry_date_from.grid(row=0, column=0, sticky="ew", padx=(0, 3))
        self.entry_date_to = ctk.CTkEntry(row_d, height=32, placeholder_text="Al: GG/MM/AAAA")
        self.entry_date_to.grid(row=0, column=1, sticky="ew", padx=(3, 0))

        row_short = ctk.CTkFrame(col_dates, fg_color="transparent")
        row_short.pack(fill="x")
        row_short.pack(fill="x", pady=(0, 4))
        for c in range(3):
            row_short.grid_columnconfigure(c, weight=1)
        ctk.CTkButton(
            row_short, text="Mese Corrente", height=24, font=ctk.CTkFont(size=10, weight="bold"),
            fg_color=("#f1f5f9", "#21262d"), text_color=("#334155", "#cbd5e1"),
            command=self._set_current_month,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 2))
        ctk.CTkButton(
            row_short, text="◀ Mese Prec.", height=24, font=ctk.CTkFont(size=10, weight="bold"),
            fg_color=("#f1f5f9", "#21262d"), text_color=("#334155", "#cbd5e1"),
            command=self._step_one_month_back,
        ).grid(row=0, column=1, sticky="ew", padx=2)
        ctk.CTkButton(
            row_short, text="Mese Succ. ▶", height=24, font=ctk.CTkFont(size=10, weight="bold"),
            fg_color=("#f1f5f9", "#21262d"), text_color=("#334155", "#cbd5e1"),
            command=self._step_one_month_forward,
        ).grid(row=0, column=2, sticky="ew", padx=(2, 0))

        # Riga Trimestre con frecce ◀ / Trimestre / ▶
        row_quarter = ctk.CTkFrame(col_dates, fg_color="transparent")
        row_quarter.pack(fill="x")
        row_quarter.grid_columnconfigure(0, weight=0)
        row_quarter.grid_columnconfigure(1, weight=1)
        row_quarter.grid_columnconfigure(2, weight=0)

        self.btn_q_prev = ctk.CTkButton(
            row_quarter, text="◀", width=34, height=24, font=ctk.CTkFont(size=10, weight="bold"),
            fg_color=("#f1f5f9", "#21262d"), text_color=("#334155", "#cbd5e1"),
            command=lambda: self._step_quarter(-1),
        )
        self.btn_q_prev.grid(row=0, column=0, padx=(0, 3))

        self.btn_quarter = ctk.CTkButton(
            row_quarter, text="Trimestre", height=24, font=ctk.CTkFont(size=10, weight="bold"),
            fg_color=("#ecfdf5", "#064e3b"), hover_color=("#d1fae5", "#065f46"),
            text_color=("#0f766e", "#34d399"), border_width=1, border_color=("#a7f3d0", "#059669"),
            command=self._set_current_quarter,
        )
        self.btn_quarter.grid(row=0, column=1, sticky="ew", padx=2)

        self.btn_q_next = ctk.CTkButton(
            row_quarter, text="▶", width=34, height=24, font=ctk.CTkFont(size=10, weight="bold"),
            fg_color=("#f1f5f9", "#21262d"), text_color=("#334155", "#cbd5e1"),
            command=lambda: self._step_quarter(1),
        )
        self.btn_q_next.grid(row=0, column=2, padx=(3, 0))

        # Col 1: Cartella Destinazione
        col_dest = ctk.CTkFrame(panel_ctrl, fg_color="transparent")
        col_dest.grid(row=0, column=1, padx=10, pady=10, sticky="nsew")
        col_dest.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            col_dest,
            text="Cartella Destinazione (Fatture_AdE / NomeAzienda):",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=("#334155", "#cbd5e1"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 3))

        self.entry_out_dir = ctk.CTkEntry(col_dest, height=32)
        self.entry_out_dir.grid(row=1, column=0, sticky="ew", padx=(0, 6))
        self.entry_out_dir.insert(0, self.config.get("output_dir", str(Path.home() / "Documents" / "Fatture_AdE")))

        ctk.CTkButton(
            col_dest, text="Sfoglia...", width=76, height=32,
            fg_color=("#f1f5f9", "#21262d"), text_color=("#334155", "#cbd5e1"),
            command=self._browse_folder,
        ).grid(row=1, column=1, padx=(0, 4))

        ctk.CTkButton(
            col_dest, text="📂 Apri", width=70, height=32,
            fg_color=("#f1f5f9", "#21262d"), text_color=("#334155", "#cbd5e1"),
            command=self._open_output_folder,
        ).grid(row=1, column=2)

        # Filtro rapido tabella
        self.entry_filter = ctk.CTkEntry(col_dest, height=28, placeholder_text="🔎 Filtra tabella per numero, controparte, SdI...")
        self.entry_filter.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        self.entry_filter.bind("<KeyRelease>", lambda e: self._apply_table_filter())

        # Col 2: Bottoni Azioni
        col_actions = ctk.CTkFrame(panel_ctrl, fg_color="transparent")
        col_actions.grid(row=0, column=2, padx=14, pady=10, sticky="nsew")
        col_actions.grid_columnconfigure(0, weight=1)

        self.btn_search_invoices = ctk.CTkButton(
            col_actions,
            text="🔍 Carica / Aggiorna Fatture",
            height=34,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color="#0f766e",
            hover_color="#115e59",
            command=self._reload_invoices_period,
        )
        self.btn_search_invoices.pack(fill="x", pady=(0, 6))

        row_dl = ctk.CTkFrame(col_actions, fg_color="transparent")
        row_dl.pack(fill="x")
        row_dl.grid_columnconfigure(0, weight=1)
        row_dl.grid_columnconfigure(1, weight=1)

        self.btn_download_selected = ctk.CTkButton(
            row_dl,
            text="📥 Scarica XML + CSV Sel.",
            height=34,
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color="#15803d",
            hover_color="#166534",
            command=lambda: self._download_xml_and_csv(selected_only=True),
        )
        self.btn_download_selected.grid(row=0, column=0, sticky="ew", padx=(0, 3))

        self.btn_download_all = ctk.CTkButton(
            row_dl,
            text="📥 Scarica Tutti (XML+CSV)",
            height=34,
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color="#d97706",
            hover_color="#b45309",
            command=lambda: self._download_xml_and_csv(selected_only=False),
        )
        self.btn_download_all.grid(row=0, column=1, sticky="ew", padx=(3, 0))

        # 3. KPI SUMMARY BAR
        kpi_bar = ctk.CTkFrame(self.screen_results, fg_color="transparent")
        kpi_bar.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        for i in range(4):
            kpi_bar.grid_columnconfigure(i, weight=1)

        self.lbl_kpi_count = self._create_kpi_card(kpi_bar, 0, "Fatture Individuate", "0", ("#1f2937", "#f9fafb"))
        self.lbl_kpi_selected = self._create_kpi_card(kpi_bar, 1, "Selezionate", "0", ("#0f766e", "#34d399"))
        self.lbl_kpi_imponibile = self._create_kpi_card(kpi_bar, 2, "Totale Imponibile", "€ 0,00", ("#1f2937", "#f9fafb"))
        self.lbl_kpi_imposta = self._create_kpi_card(kpi_bar, 3, "Totale Imposta", "€ 0,00", ("#d97706", "#fbbf24"))

        # 4. TABELLA FATTURE
        table_card = ctk.CTkFrame(
            self.screen_results,
            corner_radius=12,
            fg_color=("#ffffff", "#161b22"),
            border_width=1,
            border_color=("#cbd5e1", "#30363d"),
        )
        table_card.grid(row=3, column=0, sticky="nsew", pady=(0, 8))
        table_card.grid_columnconfigure(0, weight=1)
        table_card.grid_rowconfigure(1, weight=1)

        t_header = ctk.CTkFrame(table_card, fg_color="transparent")
        t_header.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 4))
        ctk.CTkLabel(
            t_header,
            text="Elenco Fatture (doppio click su una riga per aprire il PDF in anteprima)",
            font=ctk.CTkFont(size=12, weight="bold"),
        ).pack(side="left")

        ctk.CTkButton(
            t_header, text="Deseleziona", width=90, height=24, font=ctk.CTkFont(size=10, weight="bold"),
            fg_color=("#f1f5f9", "#21262d"), text_color=("#334155", "#cbd5e1"),
            command=self._deselect_all_rows,
        ).pack(side="right", padx=(4, 0))
        ctk.CTkButton(
            t_header, text="Seleziona Tutte", width=100, height=24, font=ctk.CTkFont(size=10, weight="bold"),
            fg_color=("#f1f5f9", "#21262d"), text_color=("#334155", "#cbd5e1"),
            command=self._select_all_rows,
        ).pack(side="right")

        tree_wrap = ctk.CTkFrame(table_card, fg_color="transparent")
        tree_wrap.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 10))
        tree_wrap.grid_columnconfigure(0, weight=1)
        tree_wrap.grid_rowconfigure(0, weight=1)

        cols = ("tipo_doc", "numero", "data", "controparte", "imponibile", "imposta", "sdi", "stato", "bollo")
        self.tree = ttk.Treeview(tree_wrap, columns=cols, show="headings", selectmode="extended")
        headings = {
            "tipo_doc": ("Tipo Documento", 190),
            "numero": ("Numero Doc.", 110),
            "data": ("Data Emiss.", 95),
            "controparte": ("Controparte (P.IVA/CF)", 140),
            "imponibile": ("Imponibile", 105),
            "imposta": ("Imposta", 95),
            "sdi": ("Id SdI / File", 125),
            "stato": ("Consegna / Ricezione", 170),
            "bollo": ("Bollo", 60),
        }
        for c, (txt, w) in headings.items():
            self.tree.heading(c, text=txt)
            anchor = "e" if c in ("imponibile", "imposta") else ("center" if c in ("data", "bollo") else "w")
            self.tree.column(c, width=w, anchor=anchor)

        vsb = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")

        self.tree.bind("<<TreeviewSelect>>", lambda e: self._update_selected_kpi())
        self.tree.bind("<Double-1>", self._on_row_double_click)

        # 5. LOG OPERAZIONI
        log_card = ctk.CTkFrame(
            self.screen_results,
            height=120,
            corner_radius=12,
            fg_color=("#ffffff", "#161b22"),
            border_width=1,
            border_color=("#cbd5e1", "#30363d"),
        )
        log_card.grid(row=4, column=0, sticky="ew")
        log_card.pack_propagate(False)

        self.txt_log = ctk.CTkTextbox(log_card, font=ctk.CTkFont(family="Consolas", size=11), wrap="word")
        self.txt_log.pack(fill="both", expand=True, padx=8, pady=8)
        self.txt_log.configure(state="disabled")

    def _create_kpi_card(self, parent, col: int, title: str, value: str, text_color) -> ctk.CTkLabel:
        card = ctk.CTkFrame(
            parent,
            corner_radius=10,
            fg_color=("#ffffff", "#161b22"),
            border_width=1,
            border_color=("#cbd5e1", "#30363d"),
        )
        card.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 4, 0 if col == 3 else 4))
        ctk.CTkLabel(card, text=title, font=ctk.CTkFont(size=11), text_color=("#64748b", "#94a3b8")).pack(anchor="w", padx=12, pady=(8, 0))
        lbl_val = ctk.CTkLabel(card, text=value, font=ctk.CTkFont(size=18, weight="bold"), text_color=text_color)
        lbl_val.pack(anchor="w", padx=12, pady=(0, 8))
        return lbl_val

    def _apply_treeview_theme(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        is_dark = ctk.get_appearance_mode() == "Dark"
        bg = "#161b22" if is_dark else "#ffffff"
        fg = "#f8fafc" if is_dark else "#0f172a"
        head_bg = "#21262d" if is_dark else "#f1f5f9"
        sel_bg = "#004781"
        style.configure("Treeview", background=bg, foreground=fg, fieldbackground=bg, rowheight=28, font=("Segoe UI", 10))
        style.configure("Treeview.Heading", background=head_bg, foreground=fg, font=("Segoe UI", 10, "bold"), relief="flat")
        style.map("Treeview", background=[("selected", "#0f766e")], foreground=[("selected", "#ffffff")])

    def _toggle_pwd_visibility(self):
        self._pwd_visible = not getattr(self, "_pwd_visible", False)
        self.entry_password.configure(show="" if self._pwd_visible else "•")

    def _toggle_pin_visibility(self):
        self._pin_visible = not getattr(self, "_pin_visible", False)
        self.entry_pin.configure(show="" if self._pin_visible else "•")

    def _show_screen(self, name: str):
        self.current_screen = name
        mapping = {
            "login": self.screen_login,
            "progress": self.screen_progress,
            "choose_type": self.screen_choose_type,
            "results": self.screen_results,
        }
        target = mapping.get(name, self.screen_login)

        if name == "login":
            self.btn_header_logout.pack_forget()
            self.btn_header_settings.pack_forget()
            self.big_spinner.stop()
        elif name == "progress":
            self.btn_header_settings.pack_forget()
            self.big_spinner.start()
        elif name == "choose_type":
            self.btn_header_logout.pack(side="right")
            self.btn_header_settings.pack(side="right", padx=(0, 8))
            self.big_spinner.stop()
        elif name == "results":
            self.btn_header_logout.pack(side="right")
            self.btn_header_settings.pack(side="right", padx=(0, 8))
            self.big_spinner.stop()

        target.tkraise()
        self.update_idletasks()

    def _set_initial_focus(self):
        if self.current_screen == "login":
            if not self.entry_cf.get():
                self.entry_cf.focus_set()
            elif not self.entry_password.get():
                self.entry_password.focus_set()
            else:
                self.entry_pin.focus_set()

    def _set_default_dates(self):
        today = date.today()
        first_day = today.replace(day=1)
        self.entry_date_from.delete(0, "end")
        self.entry_date_from.insert(0, first_day.strftime("%d/%m/%Y"))
        self.entry_date_to.delete(0, "end")
        self.entry_date_to.insert(0, today.strftime("%d/%m/%Y"))
        self._active_q_year = today.year
        self._active_q_num = (today.month - 1) // 3 + 1
        self._update_quarter_nav_state()

    def _set_current_month(self):
        self._set_default_dates()

    def _get_quarter_dates(self, year: int, q_num: int) -> Tuple[date, date]:
        start_month = (q_num - 1) * 3 + 1
        start_dt = date(year, start_month, 1)
        end_dt = (start_dt + relativedelta(months=3) - relativedelta(days=1))
        return start_dt, end_dt

    def _update_quarter_nav_state(self):
        today = date.today()
        curr_y = today.year
        curr_q = (today.month - 1) // 3 + 1
        q_y = getattr(self, "_active_q_year", curr_y)
        q_n = getattr(self, "_active_q_num", curr_q)
        is_current_or_future = (q_y, q_n) >= (curr_y, curr_q)
        if hasattr(self, "btn_q_next"):
            self.btn_q_next.configure(state="disabled" if is_current_or_future else "normal")
        if hasattr(self, "btn_quarter"):
            self.btn_quarter.configure(text=f"Trimestre (Q{q_n} {q_y})")

    def _set_current_quarter(self):
        today = date.today()
        self._active_q_year = today.year
        self._active_q_num = (today.month - 1) // 3 + 1
        d_from, d_to = self._get_quarter_dates(self._active_q_year, self._active_q_num)
        self.entry_date_from.delete(0, "end")
        self.entry_date_from.insert(0, d_from.strftime("%d/%m/%Y"))
        self.entry_date_to.delete(0, "end")
        self.entry_date_to.insert(0, d_to.strftime("%d/%m/%Y"))
        self._update_quarter_nav_state()
        if self.worker and self.worker.session and self.worker.session.is_alive and not self.is_busy:
            self._reload_invoices_period()

    def _step_quarter(self, delta: int):
        today = date.today()
        curr_y = today.year
        curr_q = (today.month - 1) // 3 + 1
        q_y = getattr(self, "_active_q_year", curr_y)
        q_n = getattr(self, "_active_q_num", curr_q)

        new_q = q_n + delta
        new_y = q_y
        if new_q < 1:
            new_q = 4
            new_y -= 1
        elif new_q > 4:
            new_q = 1
            new_y += 1

        if (new_y, new_q) > (curr_y, curr_q):
            return

        self._active_q_year = new_y
        self._active_q_num = new_q
        d_from, d_to = self._get_quarter_dates(new_y, new_q)
        self.entry_date_from.delete(0, "end")
        self.entry_date_from.insert(0, d_from.strftime("%d/%m/%Y"))
        self.entry_date_to.delete(0, "end")
        self.entry_date_to.insert(0, d_to.strftime("%d/%m/%Y"))
        self._update_quarter_nav_state()
        if self.worker and self.worker.session and self.worker.session.is_alive and not self.is_busy:
            self._reload_invoices_period()

    def _step_one_month_back(self):
        self._shift_month(-1)

    def _step_one_month_forward(self):
        self._shift_month(1)

    def _shift_month(self, delta: int):
        try:
            d_from = datetime.strptime(self.entry_date_from.get().strip(), "%d/%m/%Y").date()
        except Exception:
            d_from = date.today().replace(day=1)
        new_start = (d_from.replace(day=1) + relativedelta(months=delta))
        new_end = (new_start + relativedelta(months=1) - relativedelta(days=1))
        self.entry_date_from.delete(0, "end")
        self.entry_date_from.insert(0, new_start.strftime("%d/%m/%Y"))
        self.entry_date_to.delete(0, "end")
        self.entry_date_to.insert(0, new_end.strftime("%d/%m/%Y"))

    def _reload_credentials_from_excel(self):
        xls_path = self.config.get("credentials_excel_path", "")
        if xls_path and os.path.exists(xls_path):
            self._users_list = load_users_from_excel(xls_path)
        else:
            self._users_list = []

    def _open_user_selector(self):
        if not self._users_list:
            messagebox.showinfo(
                "Elenco Utenti",
                "Nessun file Excel credenziali configurato.\nPuoi impostarlo in Impostazioni (⚙).",
                parent=self,
            )
            return
        UserSelectorDialog(self, self._users_list, self._apply_selected_user)

    def _apply_selected_user(self, user: Dict[str, Any]):
        self.entry_cf.delete(0, "end")
        self.entry_cf.insert(0, user.get("cf", ""))
        self.entry_password.delete(0, "end")
        self.entry_password.insert(0, user.get("password", ""))
        self.entry_pin.delete(0, "end")
        self.entry_pin.insert(0, user.get("pin", ""))

    def _open_settings(self):
        SettingsDialog(self, self.config, self._on_settings_saved)

    def _on_settings_saved(self, new_cfg: dict):
        self.config = new_cfg
        save_config(self.config)
        ctk.set_appearance_mode(self.config.get("appearance_mode", "Light"))
        self._apply_treeview_theme()
        self._reload_credentials_from_excel()
        self.entry_out_dir.delete(0, "end")
        self.entry_out_dir.insert(0, self.config.get("output_dir", ""))

    def _browse_folder(self):
        d = filedialog.askdirectory(initialdir=self.entry_out_dir.get() or str(Path.home()))
        if d:
            self.entry_out_dir.delete(0, "end")
            self.entry_out_dir.insert(0, d)
            self.config["output_dir"] = d
            save_config(self.config)

    def _open_output_folder(self):
        p = Path(self.entry_out_dir.get().strip() or self.config.get("output_dir", ""))
        p.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(p))
        else:
            subprocess.Popen(["xdg-open", str(p)])

    def _append_log(self, msg: str, level: str = "info"):
        def _do():
            ts = datetime.now().strftime("%H:%M:%S")
            self.txt_log.configure(state="normal")
            self.txt_log.insert("end", f"[{ts}] [{level.upper()}] {msg}\n")
            self.txt_log.see("end")
            self.txt_log.configure(state="disabled")
        self.after(0, _do)

    def _update_progress_ui(self, prog: float, text: str):
        def _do():
            self.big_progress_bar.set(prog)
            self.lbl_big_perc.configure(text=f"{int(round(prog * 100))}%")
            self.lbl_single_line_status.configure(text=text)
        self.after(0, _do)

    def _ensure_worker(self):
        if not self.worker or not self.worker.is_alive():
            self.cancel_event.clear()
            self.worker = AdeWorker(
                log_callback=self._append_log,
                progress_callback=self._update_progress_ui,
                cancel_event=self.cancel_event,
                company_select_callback=self._ask_company_from_worker,
            )
            self.worker.start()

    def _ask_company_from_worker(self, options: List[Dict[str, str]]) -> str:
        ev = threading.Event()
        holder = {"val": options[0]["value"] if options else ""}

        def _show():
            dlg = CompanySelectorDialog(self, options)
            self.wait_window(dlg)
            holder["val"] = dlg.result
            ev.set()

        self.after(0, _show)
        ev.wait()
        return holder["val"]

    def _on_enter_pressed(self, event=None):
        if self.current_screen == "login" and not self.is_busy:
            if self.seg_login_mode.get() == "Fisconline/Entratel":
                self._start_login_process()

    def _start_login_process(self):
        cf = self.entry_cf.get().strip().upper()
        pwd = self.entry_password.get()
        pin = self.entry_pin.get().strip()
        piva = self.config.get("piva", "").strip()

        if not cf or not pwd or not pin:
            self.lbl_login_error_msg.configure(text="Inserisci Codice Fiscale, Password e PIN per accedere.")
            self.login_error_box.pack(fill="x", pady=(0, 10))
            return

        self.login_error_box.pack_forget()
        self.config["cf"] = cf
        self.config["password"] = pwd
        self.config["pin"] = pin
        self.config["save_credentials"] = True
        save_config(self.config)

        self._launch_connection_task(use_cns=False, cf=cf, pwd=pwd, pin=pin, piva=piva)

    def _start_login_process_cns(self):
        self.login_error_box.pack_forget()
        piva = self.config.get("piva", "").strip()
        self._launch_connection_task(use_cns=True, cf="", pwd="", pin="", piva=piva)

    def _launch_connection_task(self, use_cns: bool, cf: str, pwd: str, pin: str, piva: str):
        self.is_busy = True
        self.cancel_event.clear()
        self._show_screen("progress")
        self._update_progress_ui(0.02, "Inizializzazione connessione Agenzia delle Entrate...")
        self._ensure_worker()

        if self.worker.session:
            self.worker.session.custom_browser_path = self.config.get("custom_browser_path", "")

        def _task(sess: AdeFattureSession):
            sess.custom_browser_path = self.config.get("custom_browser_path", "")
            return sess.connetti_ad_ade(
                cf=cf,
                password=pwd,
                pin=pin,
                piva=piva,
                headless=bool(self.config.get("headless", True)),
                use_cns=use_cns,
            )

        def _on_ok(info):
            def _ui():
                self.is_busy = False
                if self.worker and self.worker.session:
                    self.active_piva = self.worker.session.active_piva
                    self.active_company_name = self.worker.session.company_name
                comp_txt = self.active_company_name or self.active_piva or cf
                self.lbl_active_company.configure(text=f"🏢 Utenza Attiva: {comp_txt}")
                self.lbl_choose_company.configure(text=f"🏢 Utenza connessa: {comp_txt}")

                # Imposta cartella visualizzata: <base_output_dir>\<NomeAzienda>
                from core.ade_bot import sanitize_filename
                base_out = self.config.get("output_dir", str(Path.home() / "Documents" / "Fatture_AdE"))
                comp_dir = str(Path(base_out) / sanitize_filename(comp_txt, 60))
                self.entry_out_dir.delete(0, "end")
                self.entry_out_dir.insert(0, comp_dir)

                self._show_screen("choose_type")
            self.after(0, _ui)

        def _on_err(err):
            def _ui():
                self.is_busy = False
                if isinstance(err, AdeAuthenticationError):
                    self.lbl_login_error_msg.configure(text=str(err))
                    self.login_error_box.pack(fill="x", pady=(0, 10))
                    self._show_screen("login")
                elif isinstance(err, BrowserNotFoundError):
                    messagebox.showerror("Browser non trovato", str(err), parent=self)
                    self._show_screen("login")
                elif isinstance(err, InterruptedError):
                    self._show_screen("login")
                else:
                    messagebox.showerror("Errore Connessione AdE", str(err), parent=self)
                    self._show_screen("login")
            self.after(0, _ui)

        self.worker.submit(_task, callback=_on_ok, err_callback=_on_err)

    def _launch_invoice_sorter_pdf(self, source_dir: str, csv_file: str):
        """Avvia InvoiceSorterPDF precaricando modalità (emesse/ricevute), cartella XML e CSV."""
        sorter_dir = Path(r"d:\SIMONE\Sites\InvoiceSorterPDF")
        sorter_script = sorter_dir / "app_gui.py"
        installed_exes = [
            Path(r"C:\Program Files (x86)\InvoiceSorterPDF\InvoiceSorterPDF.exe"),
            Path(r"C:\Program Files\InvoiceSorterPDF\InvoiceSorterPDF.exe"),
        ]

        extra_args = ["--mode", self._current_tipo_fattura, "--source", str(source_dir)]
        if csv_file and os.path.isfile(csv_file):
            extra_args.extend(["--csv", str(csv_file)])

        if not getattr(sys, "frozen", False) and sorter_script.exists():
            cmd = [sys.executable, str(sorter_script)] + extra_args
            cwd = str(sorter_dir)
        else:
            exe_found = next((p for p in installed_exes if p.exists()), None)
            if exe_found:
                cmd = [str(exe_found)] + extra_args
                cwd = str(exe_found.parent)
            elif sorter_script.exists():
                cmd = ["python", str(sorter_script)] + extra_args
                cwd = str(sorter_dir)
            else:
                messagebox.showwarning(
                    "Invoice Sorter PDF non trovato",
                    f"Impossibile trovare {sorter_script} o l'eseguibile installato.",
                    parent=self,
                )
                return

        try:
            subprocess.Popen(cmd, cwd=cwd)
            self._append_log(f"Avviato Invoice Sorter PDF ({self._current_tipo_fattura}) su {source_dir}", "success")
        except Exception as e:
            messagebox.showerror("Errore Avvio Invoice Sorter PDF", str(e), parent=self)

    def _choose_invoice_type(self, tipo: str):
        self._current_tipo_fattura = "ricevute" if "ricev" in tipo.lower() else "emesse"
        self.seg_tipo_fattura.set("Fatture Ricevute" if self._current_tipo_fattura == "ricevute" else "Fatture Emesse")
        self._reload_invoices_period()

    def _on_tipo_fattura_changed(self, label: str):
        new_tipo = "ricevute" if "ricev" in label.lower() else "emesse"
        if new_tipo == self._current_tipo_fattura:
            return
        self._current_tipo_fattura = new_tipo
        if self.worker and self.worker.session and self.worker.session.is_alive:
            self._reload_invoices_period()

    def _reload_invoices_period(self):
        if self.is_busy or not self.worker or not self.worker.session or not self.worker.session.is_alive:
            return
        self.is_busy = True
        self.cancel_event.clear()
        self._show_screen("progress")
        df = self.entry_date_from.get().strip()
        dt = self.entry_date_to.get().strip()
        tipo = self._current_tipo_fattura

        def _task(sess: AdeFattureSession):
            return sess.carica_elenco_fatture(tipo_fattura=tipo, date_from=df, date_to=dt)

        def _on_ok(rows):
            def _ui():
                self.is_busy = False
                self._populate_invoices(rows or [])
                self._show_screen("results")
            self.after(0, _ui)

        def _on_err(err):
            def _ui():
                self.is_busy = False
                self._show_screen("results")
                if not isinstance(err, InterruptedError):
                    messagebox.showerror("Errore Caricamento Fatture", str(err), parent=self)
            self.after(0, _ui)

        self.worker.submit(_task, callback=_on_ok, err_callback=_on_err)

    def _launch_invoice_sorter_pdf(self, source_dir: str, csv_file: str):
        """Avvia InvoiceSorterPDF precaricando modalità (emesse/ricevute), cartella XML e CSV."""
        sorter_dir = Path(r"d:\SIMONE\Sites\InvoiceSorterPDF")
        sorter_script = sorter_dir / "app_gui.py"
        installed_exes = [
            Path(r"C:\Program Files (x86)\InvoiceSorterPDF\InvoiceSorterPDF.exe"),
            Path(r"C:\Program Files\InvoiceSorterPDF\InvoiceSorterPDF.exe"),
        ]

        extra_args = ["--mode", self._current_tipo_fattura, "--source", str(source_dir)]
        if csv_file and os.path.isfile(csv_file):
            extra_args.extend(["--csv", str(csv_file)])

        if not getattr(sys, "frozen", False) and sorter_script.exists():
            cmd = [sys.executable, str(sorter_script)] + extra_args
            cwd = str(sorter_dir)
        else:
            exe_found = next((p for p in installed_exes if p.exists()), None)
            if exe_found:
                cmd = [str(exe_found)] + extra_args
                cwd = str(exe_found.parent)
            elif sorter_script.exists():
                cmd = ["python", str(sorter_script)] + extra_args
                cwd = str(sorter_dir)
            else:
                messagebox.showwarning(
                    "Invoice Sorter PDF non trovato",
                    f"Impossibile trovare {sorter_script} o l'eseguibile installato.",
                    parent=self,
                )
                return

        try:
            subprocess.Popen(cmd, cwd=cwd)
            self._append_log(f"Avviato Invoice Sorter PDF ({self._current_tipo_fattura}) su {source_dir}", "success")
        except Exception as e:
            messagebox.showerror("Errore Avvio Invoice Sorter PDF", str(e), parent=self)

    @staticmethod
    def _parse_euro(val: str) -> float:
        s = re.sub(r"[^\d,.-]", "", str(val or "")).strip()
        if not s:
            return 0.0
        if "," in s and "." in s:
            s = s.replace(".", "").replace(",", ".")
        elif "," in s:
            s = s.replace(",", ".")
        try:
            return float(s)
        except Exception:
            return 0.0

    @staticmethod
    def _fmt_euro(val: float) -> str:
        return f"€ {val:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

    def _populate_invoices(self, rows: List[Dict[str, Any]]):
        self._invoices_data = list(rows)
        self._apply_table_filter()

    def _apply_table_filter(self):
        q = self.entry_filter.get().strip().lower() if hasattr(self, "entry_filter") else ""
        if not q:
            self._filtered_invoices = list(self._invoices_data)
        else:
            self._filtered_invoices = [
                r for r in self._invoices_data
                if q in str(r.get("numero", "")).lower()
                or q in str(r.get("controparte_id", "")).lower()
                or q in str(r.get("id_sdi", "")).lower()
                or q in str(r.get("tipo_documento", "")).lower()
            ]

        for item in self.tree.get_children():
            self.tree.delete(item)

        tot_imp = 0.0
        tot_iva = 0.0
        for idx, r in enumerate(self._filtered_invoices):
            self.tree.insert(
                "",
                "end",
                iid=str(idx),
                values=(
                    r.get("tipo_documento", ""),
                    r.get("numero", ""),
                    r.get("data_emissione", ""),
                    r.get("controparte_id", ""),
                    r.get("imponibile", ""),
                    r.get("imposta", ""),
                    r.get("id_sdi", ""),
                    r.get("stato_consegna", ""),
                    r.get("bollo", ""),
                ),
            )
            tot_imp += self._parse_euro(r.get("imponibile", ""))
            tot_iva += self._parse_euro(r.get("imposta", ""))

        self.lbl_kpi_count.configure(text=str(len(self._filtered_invoices)))
        self.lbl_kpi_imponibile.configure(text=self._fmt_euro(tot_imp))
        self.lbl_kpi_imposta.configure(text=self._fmt_euro(tot_iva))
        self._update_selected_kpi()

    def _update_selected_kpi(self):
        self.lbl_kpi_selected.configure(text=str(len(self.tree.selection())))

    def _select_all_rows(self):
        self.tree.selection_set(self.tree.get_children())
        self._update_selected_kpi()

    def _deselect_all_rows(self):
        self.tree.selection_remove(self.tree.selection())
        self._update_selected_kpi()

    def _on_row_double_click(self, event=None):
        sel = self.tree.selection()
        if not sel or self.is_busy or not self.worker or not self.worker.session or not self.worker.session.is_alive:
            return
        inv = self._filtered_invoices[int(sel[0])]
        modello_pdf = str(self.config.get("mkt_pdf_model", "comp"))

        self.is_busy = True
        self.cancel_event.clear()
        self._show_screen("progress")

        def _task(sess: AdeFattureSession):
            return sess.anteprima_pdf_fattura(inv, modello_pdf=modello_pdf)

        def _on_ok(pdf_path):
            def _ui():
                self.is_busy = False
                self._show_screen("results")
                if pdf_path and os.path.exists(str(pdf_path)):
                    if sys.platform == "win32":
                        os.startfile(str(pdf_path))
                    else:
                        subprocess.Popen(["xdg-open", str(pdf_path)])
            self.after(0, _ui)

        def _on_err(err):
            def _ui():
                self.is_busy = False
                self._show_screen("results")
                if not isinstance(err, InterruptedError):
                    messagebox.showerror("Errore Anteprima PDF", str(err), parent=self)
            self.after(0, _ui)

        self.worker.submit(_task, callback=_on_ok, err_callback=_on_err)

    def _download_xml_and_csv(self, selected_only: bool):
        if self.is_busy or not self.worker or not self.worker.session or not self.worker.session.is_alive:
            return

        if selected_only:
            sel_ids = self.tree.selection()
            if not sel_ids:
                messagebox.showwarning("Nessuna selezione", "Seleziona almeno una fattura dalla tabella.", parent=self)
                return
            targets = [self._filtered_invoices[int(iid)] for iid in sel_ids]
        else:
            targets = list(self._filtered_invoices)
            if not targets:
                messagebox.showwarning("Elenco vuoto", "Non ci sono fatture da scaricare.", parent=self)
                return

        base_out_dir = self.config.get("output_dir", str(Path.home() / "Documents" / "Fatture_AdE"))
        df = self.entry_date_from.get().strip()
        dt = self.entry_date_to.get().strip()

        self.is_busy = True
        self.cancel_event.clear()
        self._show_screen("progress")

        def _task(sess: AdeFattureSession):
            return sess.scarica_xml_e_csv_fatture(
                invoices=targets,
                base_output_dir=base_out_dir,
                date_from=df,
                date_to=dt,
                export_csv=True,
            )

        def _on_ok(res):
            def _ui():
                self.is_busy = False
                self._show_screen("results")
                dl_cnt = res.get("downloaded", 0)
                fail_cnt = res.get("failed", 0)
                dest = res.get("dest_dir", base_out_dir)
                csv_f = res.get("csv_file", "")
                msg = f"Scaricati {dl_cnt} file XML su {len(targets)} fatture.\n"
                if csv_f:
                    msg += f"CSV esportato: {os.path.basename(csv_f)}\n"
                msg += f"Cartella: {dest}\n\n"
                msg += "Vuoi importare direttamente questi dati in una nuova sessione di Invoice Sorter PDF?"
                if fail_cnt > 0:
                    msg += f"\n\n(Non riuscite {fail_cnt}: " + ", ".join(res.get("failed_items", [])[:3]) + ")"

                if messagebox.askyesno("Scaricamento Completato — Apri in Invoice Sorter PDF", msg, parent=self):
                    self._launch_invoice_sorter_pdf(dest, csv_f)
            self.after(0, _ui)

        def _on_err(err):
            def _ui():
                self.is_busy = False
                self._show_screen("results")
                if not isinstance(err, InterruptedError):
                    messagebox.showerror("Errore Scaricamento XML", str(err), parent=self)
            self.after(0, _ui)

        self.worker.submit(_task, callback=_on_ok, err_callback=_on_err)

    def _launch_invoice_sorter_pdf(self, source_dir: str, csv_file: str):
        """Avvia InvoiceSorterPDF precaricando modalità (emesse/ricevute), cartella XML e CSV."""
        sorter_dir = Path(r"d:\SIMONE\Sites\InvoiceSorterPDF")
        sorter_script = sorter_dir / "app_gui.py"
        installed_exes = [
            Path(r"C:\Program Files (x86)\InvoiceSorterPDF\InvoiceSorterPDF.exe"),
            Path(r"C:\Program Files\InvoiceSorterPDF\InvoiceSorterPDF.exe"),
        ]

        extra_args = ["--mode", self._current_tipo_fattura, "--source", str(source_dir)]
        if csv_file and os.path.isfile(csv_file):
            extra_args.extend(["--csv", str(csv_file)])

        if not getattr(sys, "frozen", False) and sorter_script.exists():
            cmd = [sys.executable, str(sorter_script)] + extra_args
            cwd = str(sorter_dir)
        else:
            exe_found = next((p for p in installed_exes if p.exists()), None)
            if exe_found:
                cmd = [str(exe_found)] + extra_args
                cwd = str(exe_found.parent)
            elif sorter_script.exists():
                cmd = ["python", str(sorter_script)] + extra_args
                cwd = str(sorter_dir)
            else:
                messagebox.showwarning(
                    "Invoice Sorter PDF non trovato",
                    f"Impossibile trovare {sorter_script} o l'eseguibile installato.",
                    parent=self,
                )
                return

        try:
            subprocess.Popen(cmd, cwd=cwd)
            self._append_log(f"Avviato Invoice Sorter PDF ({self._current_tipo_fattura}) su {source_dir}", "success")
        except Exception as e:
            messagebox.showerror("Errore Avvio Invoice Sorter PDF", str(e), parent=self)

    def _stop_process(self):
        self.cancel_event.set()
        if self.worker and self.worker.session:
            self.worker.session.cancel_active_operations()

    def _on_logout(self):
        if self.worker:
            try:
                self.worker.stop()
            except Exception:
                pass
            self.worker = None
        self._invoices_data = []
        self._filtered_invoices = []
        self._show_screen("login")

    def _on_window_close_request(self):
        is_connected = bool(
            (self.worker and self.worker.session and self.worker.session.is_logged_in)
            or self.current_screen in ("choose_type", "results", "progress")
        )
        if is_connected:
            messagebox.showwarning(
                "Disconnessione necessaria",
                "Impossibile chiudere l'applicazione mentre la sessione con l'Agenzia delle Entrate è attiva.\n\n"
                "Effettua prima la disconnessione cliccando sul pulsante 'Disconnetti' in alto a destra.",
                parent=self,
            )
            return

        if self.worker:
            try:
                self.worker.stop()
            except Exception:
                pass
        self.destroy()


if __name__ == "__main__":
    app = UtilitaFattureApp()
    app.mainloop()
