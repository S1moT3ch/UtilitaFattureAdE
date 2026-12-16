import os
import re
from pathlib import Path
from typing import List, Dict, Any, Optional

def load_users_from_excel(filepath: str) -> List[Dict[str, Any]]:
    """
    Legge un file Excel (.xls o .xlsx) contenente credenziali utenti
    ed estrae: Nominativo, Codice Fiscale, PIN e Password.
    Supporta intestazioni flessibili e normalizza i codici fiscali e PIN.
    """
    if not filepath or not os.path.exists(filepath):
        return []

    path_obj = Path(filepath)
    ext = path_obj.suffix.lower()

    users = []

    if ext == ".xls":
        try:
            import xlrd
            wb = xlrd.open_workbook(filepath)
            sheet = wb.sheet_by_index(0)
            if sheet.nrows < 2:
                return []

            headers = [str(sheet.cell_value(0, c)).strip().lower() for c in range(sheet.ncols)]

            idx_cognome = next((i for i, h in enumerate(headers) if "cognome" in h), 0)
            idx_nome = next((i for i, h in enumerate(headers) if "nome" in h and "cognome" not in h and "domanda" not in h), 1)
            idx_cf = next((i for i, h in enumerate(headers) if "fiscale" in h or "cf" in h or "c.f." in h), 2)
            idx_pin = next((i for i, h in enumerate(headers) if "pin" in h), 3)
            idx_pwd = next((i for i, h in enumerate(headers) if "password" in h and "iniziale" not in h), 4)
            idx_pwd_init = next((i for i, h in enumerate(headers) if "iniziale" in h), -1)

            for r in range(1, sheet.nrows):
                cognome = str(sheet.cell_value(r, idx_cognome)).strip()
                nome = str(sheet.cell_value(r, idx_nome)).strip()
                raw_cf = sheet.cell_value(r, idx_cf)

                # Gestione CF numerico (es. Partita IVA pura) o stringa alfanumerica
                if isinstance(raw_cf, float):
                    cf = str(int(raw_cf)).strip().upper()
                else:
                    cf = str(raw_cf).strip().upper()

                if not cf or cf in ("CODICE FISCALE", "CF") or len(cf) < 8:
                    continue

                raw_pin = sheet.cell_value(r, idx_pin)
                if isinstance(raw_pin, float):
                    pin = str(int(raw_pin)).zfill(10)
                else:
                    pin = str(raw_pin).strip()
                    if pin.isdigit() and len(pin) < 10:
                        pin = pin.zfill(10)

                raw_pwd = sheet.cell_value(r, idx_pwd)
                pwd = str(raw_pwd).strip() if raw_pwd is not None else ""
                if not pwd and idx_pwd_init >= 0:
                    raw_init = sheet.cell_value(r, idx_pwd_init)
                    pwd = str(raw_init).strip() if raw_init is not None else ""

                # Nominativo completo
                nominativo = f"{cognome} {nome}".strip()
                if not nominativo:
                    nominativo = cf

                users.append({
                    "nominativo": nominativo,
                    "cognome": cognome,
                    "nome": nome,
                    "cf": cf,
                    "pin": pin,
                    "password": pwd,
                    "has_pwd": bool(pwd),
                    "has_pin": bool(pin)
                })
        except Exception as e:
            print(f"[ERROR] Errore lettura file .xls con xlrd: {e}")
            return []

    elif ext == ".xlsx":
        try:
            import openpyxl
            wb = openpyxl.load_workbook(filepath, data_only=True, read_only=True)
            sheet = wb.active
            rows_iter = sheet.iter_rows(values_only=True)
            try:
                first_row = next(rows_iter)
            except StopIteration:
                return []

            headers = [str(c).strip().lower() if c is not None else "" for c in first_row]

            idx_cognome = next((i for i, h in enumerate(headers) if "cognome" in h), 0)
            idx_nome = next((i for i, h in enumerate(headers) if "nome" in h and "cognome" not in h and "domanda" not in h), 1)
            idx_cf = next((i for i, h in enumerate(headers) if "fiscale" in h or "cf" in h or "c.f." in h), 2)
            idx_pin = next((i for i, h in enumerate(headers) if "pin" in h), 3)
            idx_pwd = next((i for i, h in enumerate(headers) if "password" in h and "iniziale" not in h), 4)
            idx_pwd_init = next((i for i, h in enumerate(headers) if "iniziale" in h), -1)

            for row in rows_iter:
                if not row or len(row) <= max(idx_cognome, idx_cf):
                    continue
                cognome = str(row[idx_cognome]).strip() if row[idx_cognome] is not None else ""
                nome = str(row[idx_nome]).strip() if len(row) > idx_nome and row[idx_nome] is not None else ""
                raw_cf = row[idx_cf] if len(row) > idx_cf else ""

                if isinstance(raw_cf, float):
                    cf = str(int(raw_cf)).strip().upper()
                else:
                    cf = str(raw_cf).strip().upper()

                if not cf or cf in ("CODICE FISCALE", "CF") or len(cf) < 8:
                    continue

                raw_pin = row[idx_pin] if len(row) > idx_pin else ""
                if isinstance(raw_pin, float):
                    pin = str(int(raw_pin)).zfill(10)
                else:
                    pin = str(raw_pin).strip()
                    if pin.isdigit() and len(pin) < 10:
                        pin = pin.zfill(10)

                raw_pwd = row[idx_pwd] if len(row) > idx_pwd else ""
                pwd = str(raw_pwd).strip() if raw_pwd is not None else ""
                if not pwd and idx_pwd_init >= 0 and len(row) > idx_pwd_init:
                    raw_init = row[idx_pwd_init]
                    pwd = str(raw_init).strip() if raw_init is not None else ""

                nominativo = f"{cognome} {nome}".strip()
                if not nominativo:
                    nominativo = cf

                users.append({
                    "nominativo": nominativo,
                    "cognome": cognome,
                    "nome": nome,
                    "cf": cf,
                    "pin": pin,
                    "password": pwd,
                    "has_pwd": bool(pwd),
                    "has_pin": bool(pin)
                })
        except Exception as e:
            print(f"[ERROR] Errore lettura file .xlsx con openpyxl: {e}")
            return []

    # Ordina alfabeticamente per nominativo
    users.sort(key=lambda u: u["nominativo"].upper())
    return users
