"""Detección de tipo por CONTENIDO (no por extensión) y carga a una representación común.

Segmento = {"t": texto, "x0","y0","x1","y1": 0..1, "p": página}
"""
import csv
import email
import io
import json
import re
import threading
import zipfile
from email import policy

from PIL import Image, ImageOps, ImageSequence

MAX_FILE_BYTES = 60 * 1024 * 1024
MAX_PAGES = 30
MAX_RENDER_SIDE = 2600          # lado mayor de la página rasterizada
MAX_SOURCE_PIXELS = 80_000_000  # por encima se rechaza (bomba de descompresión)
MAX_ZIP_ENTRIES = 500
MAX_ZIP_TOTAL = 300 * 1024 * 1024
MAX_SHEET_CELLS = 60_000
Image.MAX_IMAGE_PIXELS = MAX_SOURCE_PIXELS
PDF_LOCK = threading.Lock()     # PDFium no es seguro entre hilos

try:  # opcional: fotos de iPhone
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:
    pass


class IngestError(ValueError):
    pass


def detect(name, data):
    head = data[:4096]
    low = name.lower()
    if b"%PDF-" in head[:1024]:
        return "pdf"
    if head.startswith((b"\x89PNG", b"\xff\xd8\xff", b"II*\x00", b"MM\x00*", b"GIF8", b"BM")):
        return "image"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image"
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"heif", b"avif"):
        return "image"
    if head.startswith(b"PK\x03\x04"):
        try:
            names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        except zipfile.BadZipFile:
            raise IngestError("ZIP corrupto")
        if "xl/workbook.xml" in names:
            return "xlsx"
        if "word/document.xml" in names:
            return "docx"
        return "zip"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "xls"
    stripped = head.lstrip(b"\xef\xbb\xbf\xff\xfe \t\r\n\x00")
    if stripped.startswith(b"<?xml") or re.match(rb"<(\w+:)?Invoice[\s>]", stripped):
        return "xml"
    if low.endswith(".eml") or re.search(rb"(?im)^(MIME-Version|Content-Type): ", head):
        return "eml"
    if re.match(rb"(?is)<(!doctype html|html)", stripped):
        return "html"
    if low.endswith((".csv", ".tsv")):
        return "csv"
    if low.endswith(".txt"):
        return "text"
    raise IngestError("Formato no reconocido")


def _check_zip(z):
    infos = z.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        raise IngestError("Contenedor con demasiadas entradas")
    if sum(i.file_size for i in infos) > MAX_ZIP_TOTAL:
        raise IngestError("Contenedor demasiado grande al descomprimir")
    return infos


COLUMNS = {  # encabezados habituales en listados de comprobantes → campo
    "numero": r"(NRO|NUMERO|N[°º.]?)( DE)?( ?(FACTURA|COMPROBANTE|DOCUMENTO))?|SERIE.?(NUMERO|CORRELATIVO)|COMPROBANTE|FACTURA",
    "tipo_documento": r"TIPO( DE)?( COMPROBANTE| DOCUMENTO)?",
    "ruc_emisor": r"RUC( DEL)?( EMISOR| PROVEEDOR)?", "emisor": r"(RAZON SOCIAL( DEL)? )?(EMISOR|PROVEEDOR)|RAZON SOCIAL",
    "direccion_emisor": r"DIRECCION( DEL)?( EMISOR| PROVEEDOR)?",
    "ruc_receptor": r"RUC( DEL)? (CLIENTE|RECEPTOR|ADQUIRIENTE)", "receptor": r"CLIENTE|RECEPTOR|ADQUIRIENTE",
    "fecha_emision": r"FECHA( DE)?( EMISION)?|F\.? ?EMISION", "fecha_vencimiento": r"(FECHA( DE)? |F\.? ?)VENC\w*",
    "moneda": r"(TIPO DE )?MONEDA", "forma_pago": r"FORMA DE PAGO|CONDICION DE PAGO",
    "subtotal": r"SUB ?-?TOTAL|BASE IMPONIBLE|OP\.? GRAVADAS?|VALOR VENTA", "igv": r"I\.?G\.?V\.?",
    "total": r"(IMPORTE |MONTO )?TOTAL", "pendiente": r"(MONTO |IMPORTE )?(NETO )?PENDIENTE( DE PAGO)?",
    "detraccion": r"DETRACCION"}


def split_table(name, kind, data):
    """Un listado (una factura por fila) se separa en un documento por fila. None = no es listado."""
    from .extract import fold
    out, found = [], False
    for sheet in _sheets(kind, data):
        header = None
        for ri, row in enumerate(sheet["rows"]):
            if header is None:
                mapping = {}
                for ci, cell in enumerate(row):
                    text = " ".join(fold(str(cell or "")).replace("_", " ").split()).strip(" :")
                    for field, pattern in COLUMNS.items():
                        if field not in mapping and re.fullmatch(pattern, text):
                            mapping[field] = ci
                            break
                if {"numero", "total"} <= set(mapping) and len(mapping) >= 3:
                    header, found = mapping, True
                elif ri >= 9:
                    break
                continue
            values = {}
            for field, ci in header.items():
                v = row[ci] if ci < len(row) else None
                if hasattr(v, "strftime"):
                    v = v.strftime("%d/%m/%Y")
                elif isinstance(v, float):
                    v = f"{v:.2f}" if field not in ("numero", "ruc_emisor", "ruc_receptor") else f"{v:.0f}"
                if v is not None and str(v).strip():
                    values[field] = str(v).strip()[:500]
            if not values.get("numero"):
                continue
            if len(out) >= MAX_ZIP_ENTRIES:
                raise IngestError(f"Listado con más de {MAX_ZIP_ENTRIES} filas: divídelo")
            blob = json.dumps({"archivo": name, "hoja": sheet["title"], "fila": ri + 1, "valores": values},
                              ensure_ascii=False).encode()
            out.append((f"{name} · fila {ri + 1}", blob, "fila", None))
    return out if found else None


def expand(name, data, depth=0):
    """Devuelve [(nombre, bytes, tipo, error)] desempacando ZIP y correos."""
    base = name.replace("\\", "/").split("/")[-1] or "archivo"
    try:
        if not data:
            raise IngestError("Archivo vacío")
        if len(data) > MAX_FILE_BYTES:
            raise IngestError("Supera 60 MB")
        kind = detect(base, data)
        if kind in ("xlsx", "xls", "csv"):
            rows = split_table(base, kind, data)
            if rows:
                return rows
        if kind not in ("zip", "eml"):
            return [(base, data, kind, None)]
        if depth >= 2:
            raise IngestError("Demasiados contenedores anidados")
        out = []
        if kind == "zip":
            z = zipfile.ZipFile(io.BytesIO(data))
            for info in _check_zip(z):
                inner = info.filename.split("/")[-1]
                if info.is_dir() or not inner or inner.startswith("."):
                    continue
                if re.match(r"(?i)R-\d{11}-", inner):   # CDR de SUNAT: no es la factura
                    continue
                if info.flag_bits & 0x1:
                    out.append((inner, b"", None, "Entrada ZIP cifrada"))
                    continue
                with z.open(info) as fh:
                    out += expand(inner, fh.read(MAX_FILE_BYTES + 1), depth + 1)
        else:
            msg = email.message_from_bytes(data, policy=policy.default)
            for part in msg.iter_attachments():
                payload = part.get_payload(decode=True)
                if payload:
                    out += expand(part.get_filename() or "adjunto", payload, depth + 1)
        if not out:
            raise IngestError("El contenedor no tiene documentos procesables")
        return out
    except IngestError as e:
        return [(base, data[:MAX_FILE_BYTES], None, str(e))]
    except Exception as e:  # un archivo dañado no debe tumbar el lote
        return [(base, data[:MAX_FILE_BYTES], None, f"{type(e).__name__}: {e}")]


def _fit(im):
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, "white")
        bg.paste(im, mask=im.split()[-1])
        im = bg
    else:
        im = im.convert("RGB")
    im.thumbnail((MAX_RENDER_SIDE, MAX_RENDER_SIDE), Image.Resampling.LANCZOS)
    return im


def _pdf(data):
    import pypdfium2 as pdfium
    pages = []
    with PDF_LOCK:
        try:
            doc = pdfium.PdfDocument(data)
        except Exception as e:
            raise IngestError(f"PDF ilegible o protegido ({e})")
        try:
            if not 1 <= len(doc) <= MAX_PAGES:
                raise IngestError(f"PDF vacío o con más de {MAX_PAGES} páginas")
            for n in range(len(doc)):
                page = doc[n]
                w, h = page.get_size()
                if w <= 0 or h <= 0:
                    raise IngestError("Página inválida")
                scale = min(3.0, MAX_RENDER_SIDE / max(w, h))
                image = page.render(scale=scale).to_pil().convert("RGB")
                tp = page.get_textpage()
                segs = []
                rot = page.get_rotation()
                for i in range(tp.count_rects()):
                    left, bottom, right, top = tp.get_rect(i)
                    text = tp.get_text_bounded(left, bottom, right, top).strip()
                    if not text or rot:
                        continue
                    for line in text.splitlines():
                        segs.append({"t": line.strip(), "x0": left / w, "x1": right / w,
                                     "y0": 1 - top / h, "y1": 1 - bottom / h, "p": n + 1})
                pages.append({"image": image, "native": segs})
        finally:
            doc.close()
    return pages


def _image(data):
    try:
        src = Image.open(io.BytesIO(data))
        pages = []
        frames = ImageSequence.Iterator(src) if src.format == "TIFF" else [src]
        for i, frame in enumerate(frames):
            if i >= MAX_PAGES:
                raise IngestError("Demasiadas páginas en la imagen")
            if frame.width * frame.height > MAX_SOURCE_PIXELS:
                raise IngestError("Imagen demasiado grande")
            pages.append({"image": _fit(frame.copy()), "native": []})
        return pages
    except IngestError:
        raise
    except Exception as e:
        raise IngestError(f"Imagen ilegible ({type(e).__name__}); para HEIC instala pillow-heif")


def _grid_segments(rows, page):
    """Celdas de una hoja como segmentos posicionados (fila→y, columna→x)."""
    nrows = max(len(rows), 1)
    ncols = max((len(r) for r in rows), default=1) or 1
    segs = []
    for ri, row in enumerate(rows):
        for ci, val in enumerate(row):
            if val is None or str(val).strip() == "":
                continue
            if hasattr(val, "strftime"):
                val = val.strftime("%d/%m/%Y")
            elif isinstance(val, float):
                val = f"{val:.2f}" if abs(val - round(val, 2)) < 1e-9 else str(val)
            segs.append({"t": str(val).strip()[:2000], "x0": ci / ncols, "x1": (ci + .9) / ncols,
                         "y0": ri / nrows, "y1": (ri + .8) / nrows, "p": page, "cell": (ri, ci)})
    return segs


def _sheets(kind, data):
    sheets = []
    if kind == "xlsx":
        from openpyxl import load_workbook
        _check_zip(zipfile.ZipFile(io.BytesIO(data)))
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        total = 0
        for ws in wb.worksheets[:MAX_PAGES]:
            rows = []
            for row in ws.iter_rows(values_only=True):
                total += len(row)
                if total > MAX_SHEET_CELLS:
                    raise IngestError("Hoja de cálculo demasiado grande")
                rows.append(list(row))
            sheets.append((ws.title, rows))
        wb.close()
    elif kind == "xls":
        try:
            import xlrd
        except ImportError:
            raise IngestError("Para .xls antiguo instala xlrd o guarda como .xlsx")
        wb = xlrd.open_workbook(file_contents=data)
        for ws in wb.sheets()[:MAX_PAGES]:
            if ws.nrows * ws.ncols > MAX_SHEET_CELLS:
                raise IngestError("Hoja de cálculo demasiado grande")
            sheets.append((ws.name, [ws.row_values(i) for i in range(ws.nrows)]))
    else:
        text = decode_text(data)
        try:
            dialect = csv.Sniffer().sniff(text[:4000], delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        rows = list(csv.reader(io.StringIO(text), dialect))
        if sum(map(len, rows)) > MAX_SHEET_CELLS:
            raise IngestError("CSV demasiado grande")
        sheets.append(("csv", rows))
    return [{"image": None, "native": _grid_segments(rows, i + 1), "rows": rows, "title": t}
            for i, (t, rows) in enumerate(sheets)]


def decode_text(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def _lines_page(lines):
    return [{"image": None, "native": _grid_segments([[ln] for ln in lines[:5000]], 1)}]


def load_pages(kind, data):
    if kind == "pdf":
        return _pdf(data)
    if kind == "image":
        return _image(data)
    if kind in ("xlsx", "xls", "csv"):
        return _sheets(kind, data)
    if kind == "docx":
        from defusedxml import ElementTree as ET
        z = zipfile.ZipFile(io.BytesIO(data))
        _check_zip(z)
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        root = ET.fromstring(z.read("word/document.xml"))
        return _lines_page(["".join(t.text or "" for t in p.iter(ns + "t")) for p in root.iter(ns + "p")])
    if kind in ("text", "html"):
        text = decode_text(data)
        if kind == "html":
            text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
            text = re.sub(r"(?i)</(p|div|tr|h\d|li)>|<br\s*/?>", "\n", text)
            text = re.sub(r"<[^>]+>", " ", text)
        return _lines_page([ln for ln in text.splitlines() if ln.strip()])
    if kind == "fila":
        rows = [[k, v] for k, v in json.loads(data)["valores"].items()]
        return [{"image": None, "native": [], "rows": rows}]
    if kind == "xml":
        return []
    raise IngestError("Tipo no soportado")
