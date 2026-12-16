#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_intermediario.py — Script di test end-to-end per l'accesso Intermediario non delegato su AdE.
Legge le credenziali da Intermediario.txt (senza stamparle a video), seleziona
'Intermediario non delegato' allo Step 1 del Wizard, inserisce il Codice Fiscale del soggetto
allo Step 2, completa la connessione a cons-web/home e carica le fatture ricevute.
"""

import argparse
from pathlib import Path
from core.ade_bot import AdeFattureSession


def load_intermediario_credentials(txt_path: Path):
    raw = txt_path.read_text(encoding="utf-8", errors="ignore")
    lines = [l.strip() for l in raw.splitlines() if l.strip()]
    vals = {}
    for l in lines:
        if ":" in l:
            k, v = l.split(":", 1)
            vals[k.strip().lower()] = v.strip()

    cf = next((v for k, v in vals.items() if any(w in k for w in ("utente", "cf", "codice", "user"))), lines[0].split()[-1] if lines else "")
    pwd = next((v for k, v in vals.items() if "pass" in k or "pwd" in k), lines[1].split()[-1] if len(lines) > 1 else "")
    pin = next((v for k, v in vals.items() if "pin" in k), lines[2].split()[-1] if len(lines) > 2 else "")
    return cf, pwd, pin


def main():
    parser = argparse.ArgumentParser(description="Test flow Intermediario non delegato su AdE.")
    parser.add_argument("--creds", default=str(Path(__file__).resolve().parent / "Intermediario.txt"))
    parser.add_argument("--mode", default="intermediarioNonDelegato", choices=["intermediarioNonDelegato", "delegaDiretta", "meStesso"])
    parser.add_argument("--target-cf", default="BRCMRA75R07A662L", help="Codice Fiscale del soggetto per cui operare")
    parser.add_argument("--tipo", default="ricevute", choices=["emesse", "ricevute"])
    parser.add_argument("--dal", default="01/12/2026")
    parser.add_argument("--al", default="16/12/2026")
    parser.add_argument("--visible", action="store_true", help="Mostra il browser durante il test")
    args = parser.parse_args()

    cf, pwd, pin = load_intermediario_credentials(Path(args.creds))
    if not (cf and pwd and pin):
        raise RuntimeError(f"Credenziali incomplete in {args.creds}")

    def on_select_utenza(options):
        print(f"[TEST] Opzioni wizard ricevute ({len(options)}): {[o.get('text') for o in options]}")
        match = next((o for o in options if o.get("value") == args.mode), options[0])
        print(f"[TEST] Scelta utenza: {match.get('value')}")
        return match["value"]

    def on_target_cf(prompt_msg):
        print(f"[TEST] Richiesta CF soggetto ('{prompt_msg}') -> {args.target_cf}")
        return args.target_cf

    sess = AdeFattureSession(
        log_callback=lambda msg, lvl="info": print(f"[{lvl.upper()}] {msg}"),
        company_select_callback=on_select_utenza,
        target_cf_callback=on_target_cf,
    )
    try:
        try:
            info = sess.connetti_ad_ade(
                cf=cf,
                password=pwd,
                pin=pin,
                piva="",
                headless=not args.visible,
            )
            print("[TEST] Connessione completata:", info)
            rows = sess.carica_elenco_fatture(args.tipo, args.dal, args.al)
            print(f"[TEST] Fatture {args.tipo} caricate ({args.dal} - {args.al}): {len(rows)}")
            if rows:
                print("[TEST] Prima riga:", {k: rows[0].get(k) for k in ("tipo_documento", "numero", "data_emissione", "imponibile", "id_sdi")})
        except RuntimeError as re_err:
            if args.mode == "intermediarioNonDelegato" and "Fatture elettroniche e altri dati IVA" in str(re_err):
                print(f"[TEST OK - COMPORTAMENTO ATTESO ADE] {re_err}")
                print(f"[TEST] Soggetto impostato su IvaServizi: active_piva={sess.active_piva}, company_name={sess.company_name}")
            else:
                raise
    finally:
        sess.close()


if __name__ == "__main__":
    main()
