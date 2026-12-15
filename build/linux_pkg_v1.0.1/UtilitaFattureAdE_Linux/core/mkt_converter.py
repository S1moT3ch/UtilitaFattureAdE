import os
import time
from pathlib import Path
from typing import Optional, Callable
import requests


def extract_p7m_content(p7m_bytes: bytes) -> bytes:
    """
    Estrae il contenuto XML originale da una busta crittografica CAdES / PKCS#7 (.p7m).
    Supporta sia OCTET STRING primitive che constructed (chunked BER ad indefinite length).
    """
    data_oid = b"\x06\x09\x2a\x86\x48\x86\xf7\r\x01\x07\x01"
    idx = p7m_bytes.find(data_oid)
    if idx == -1:
        xml_start = p7m_bytes.find(b"<?xml")
        if xml_start == -1:
            xml_start = p7m_bytes.find(b"<p:FatturaElettronica")
        if xml_start == -1:
            xml_start = p7m_bytes.find(b"<FatturaElettronica")
        if xml_start != -1:
            xml_end = p7m_bytes.rfind(b"</p:FatturaElettronica>")
            if xml_end != -1:
                xml_end += len(b"</p:FatturaElettronica>")
            else:
                xml_end = p7m_bytes.rfind(b"</FatturaElettronica>")
                if xml_end != -1:
                    xml_end += len(b"</FatturaElettronica>")
            if xml_end != -1:
                return p7m_bytes[xml_start:xml_end]
        raise ValueError("Impossibile individuare il contenuto firmato nella busta .p7m")

    pos = idx + len(data_oid)
    if pos < len(p7m_bytes) and p7m_bytes[pos] == 0xA0:
        pos += 1
        if p7m_bytes[pos] == 0x80:
            pos += 1
        elif p7m_bytes[pos] & 0x80:
            num_len = p7m_bytes[pos] & 0x7F
            pos += 1 + num_len
        else:
            pos += 1

    if pos >= len(p7m_bytes):
        raise ValueError("Busta .p7m non valida o troncata")

    tag = p7m_bytes[pos]
    if tag == 0x04:
        pos += 1
        lb = p7m_bytes[pos]
        pos += 1
        if lb & 0x80:
            nl = lb & 0x7F
            length = int.from_bytes(p7m_bytes[pos:pos + nl], "big")
            pos += nl
        else:
            length = lb
        content = p7m_bytes[pos:pos + length]
    elif tag == 0x24:
        pos += 1
        if p7m_bytes[pos] == 0x80:
            pos += 1
        elif p7m_bytes[pos] & 0x80:
            num_len = p7m_bytes[pos] & 0x7F
            pos += 1 + num_len
        else:
            pos += 1

        chunks = []
        while pos < len(p7m_bytes):
            if p7m_bytes[pos] == 0x00 and p7m_bytes[pos + 1] == 0x00:
                break
            if p7m_bytes[pos] == 0x04:
                pos += 1
                lb = p7m_bytes[pos]
                pos += 1
                if lb & 0x80:
                    nl = lb & 0x7F
                    length = int.from_bytes(p7m_bytes[pos:pos + nl], "big")
                    pos += nl
                else:
                    length = lb
                chunks.append(p7m_bytes[pos:pos + length])
                pos += length
            else:
                break
        content = b"".join(chunks)
    else:
        xml_start = p7m_bytes.find(b"<?xml")
        if xml_start != -1:
            xml_end = p7m_bytes.rfind(b">")
            return p7m_bytes[xml_start:xml_end + 1]
        raise ValueError(f"Tag ASN.1 inatteso per payload .p7m: 0x{tag:02x}")

    if content.startswith(b"\xef\xbb\xbf"):
        content = content[3:]
    return content


def get_invoice_xml_bytes(file_path: Path) -> bytes:
    """Restituisce il contenuto XML in byte da un file .xml o da una busta .p7m."""
    with open(file_path, "rb") as f:
        raw_data = f.read()

    if str(file_path).lower().endswith(".p7m"):
        return extract_p7m_content(raw_data)

    if raw_data.startswith(b"0\x80\x06\t*\x86H\x86\xf7\r\x01\x07") or (
        raw_data.startswith(b"0\x82") and b"<?xml" not in raw_data[:50]
    ):
        try:
            return extract_p7m_content(raw_data)
        except Exception:
            pass

    if raw_data.startswith(b"\xef\xbb\xbf"):
        raw_data = raw_data[3:]
    return raw_data


class MktPdfConverter:
    """
    Client HTTP puro (senza browser Chromium) per la conversione XML -> PDF
    tramite il servizio online MKT:
    1. GET  https://www.mkt.it/visualizzare-fattura-elettronica-pdf/
    2. POST multipart VISFAT_FILEXML
    3. POST form VISFAT_CSS (comp | mini)
    4. GET  https://www.mkt.it/webapp/pub/message/visualizza-fattura-elettronica-upload.php -> doc_id
    5. GET  https://www.mkt.it/webapp/fileserver.php?serv=visfat&t=pdf&f=<doc_id> -> %PDF
    """

    MKT_BASE_URL = "https://www.mkt.it/visualizzare-fattura-elettronica-pdf/"
    MKT_CONVERT_WORKER = "https://www.mkt.it/webapp/pub/message/visualizza-fattura-elettronica-upload.php"
    MKT_FILESERVER_URL = "https://www.mkt.it/webapp/fileserver.php"
    USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )

    def __init__(self, log_callback: Optional[Callable[[str, str], None]] = None):
        self.log = log_callback or (lambda msg, lvl="info": None)

    def convert_xml_to_pdf(
        self,
        xml_path: Path,
        dest_pdf: Path,
        modello_pdf: str = "comp",
        max_retries: int = 3,
        timeout: int = 40,
    ) -> Path:
        """Converte un file .xml o .xml.p7m in PDF via HTTP requests senza usare Chromium."""
        if not xml_path.exists():
            raise FileNotFoundError(f"File XML non trovato: {xml_path}")

        filename = os.path.basename(str(xml_path))
        if filename.lower().endswith(".p7m"):
            filename = filename[:-4]
        if not filename.lower().endswith(".xml"):
            filename += ".xml"

        xml_content = get_invoice_xml_bytes(xml_path)
        css_format = "mini" if (modello_pdf or "").lower().startswith("mini") else "comp"

        last_err: Optional[Exception] = None
        for attempt in range(1, max_retries + 1):
            try:
                session = requests.Session()
                session.headers.update({
                    "User-Agent": self.USER_AGENT,
                    "Referer": self.MKT_BASE_URL,
                })

                r0 = session.get(self.MKT_BASE_URL, timeout=timeout)
                r0.raise_for_status()

                r1 = session.post(
                    self.MKT_BASE_URL,
                    files={"VISFAT_FILEXML": (filename, xml_content, "application/xml")},
                    timeout=timeout,
                )
                r1.raise_for_status()

                r2 = session.post(
                    self.MKT_BASE_URL,
                    data={"VISFAT_CSS": css_format},
                    timeout=timeout,
                )
                r2.raise_for_status()

                r3 = session.get(self.MKT_CONVERT_WORKER, timeout=timeout)
                r3.raise_for_status()
                doc_id = r3.text.strip()

                if not doc_id or "ERR" in doc_id:
                    raise RuntimeError(f"Errore da MKT: '{doc_id}'")

                pdf_url = f"{self.MKT_FILESERVER_URL}?serv=visfat&t=pdf&f={doc_id}"
                r_pdf = session.get(pdf_url, timeout=timeout, allow_redirects=False)

                if r_pdf.status_code == 200 and r_pdf.content.startswith(b"%PDF"):
                    dest_pdf.parent.mkdir(parents=True, exist_ok=True)
                    with open(dest_pdf, "wb") as f_out:
                        f_out.write(r_pdf.content)
                    return dest_pdf

                raise RuntimeError(f"Risposta non valida dal fileserver MKT (HTTP {r_pdf.status_code})")
            except Exception as e:
                last_err = e
                if attempt < max_retries:
                    time.sleep(1.5 * attempt)

        raise RuntimeError(f"Conversione MKT fallita per {filename}: {last_err}")

    def close(self):
        pass
