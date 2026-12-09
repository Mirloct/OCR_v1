"""Genera facturas SINTÉTICAS (empresas ficticias) con su verdad conocida."""
import io
import json
import random
import sys
import zipfile
from pathlib import Path

from openpyxl import Workbook
from PIL import Image, ImageDraw, ImageFilter, ImageFont


def ruc(base):
    r = 11 - sum(int(a) * b for a, b in zip(base, [5, 4, 3, 2, 7, 6, 5, 4, 3, 2])) % 11
    return base + str(r % 10)


FONTS = ["DejaVuSans{}.ttf", "arial{}.ttf"]


def font(size, bold=False):
    for name, suffix in (("/usr/share/fonts/truetype/dejavu/DejaVuSans{}.ttf", "-Bold" if bold else ""),
                         ("C:/Windows/Fonts/arial{}.ttf", "bd" if bold else "")):
        try:
            return ImageFont.truetype(name.format(suffix), size)
        except OSError:
            pass
    return ImageFont.load_default(size)


def invoice(i):
    rnd = random.Random(i)
    sub = rnd.randrange(50000, 2000000) / 100
    igv = round(sub * 0.18, 2)
    return {"numero": f"E001-{100 + i}", "tipo_documento": "Factura",
            "emisor": ["CONSULTORES ANDINOS S.A.C.", "SERVICIOS DEL PACIFICO S.R.L.", "INVERSIONES LAS PALMAS E.I.R.L."][i % 3],
            "ruc_emisor": ruc(f"20{123456780 + i * 7:08d}"[:10]), "direccion_emisor": "AV. LOS EJEMPLOS 123 - MIRAFLORES - LIMA",
            "receptor": "BANCO FICTICIO DEL SUR S.A.", "ruc_receptor": ruc("2055555555"),
            "fecha_emision": f"2026-{1 + i % 11:02d}-{1 + i * 3 % 27:02d}", "moneda": "PEN", "forma_pago": "Crédito",
            "subtotal": f"{sub:.2f}", "igv": f"{igv:.2f}", "total": f"{sub + igv:.2f}"}


def money(v):
    return f"{float(v):,.2f}"


def fecha(iso):
    y, m, d = iso.split("-")
    return f"{d}/{m}/{y}"


def render(t):
    im = Image.new("RGB", (1240, 1500), "white")
    d = ImageDraw.Draw(im)

    def w(x, y, s, size=24, bold=False):
        d.text((x, y), s, font=font(size, bold), fill="black")

    w(60, 50, t["emisor"], 28, True)
    w(60, 100, t["direccion_emisor"], 20)
    d.rectangle((780, 40, 1190, 215), outline="black", width=3)
    w(840, 60, "FACTURA ELECTRÓNICA", 24, True)
    w(870, 110, "RUC: " + t["ruc_emisor"])
    w(915, 160, t["numero"], 26, True)
    y = 280
    for a, b in [("Fecha de Emisión", fecha(t["fecha_emision"])), ("Señor(es)", t["receptor"]), ("RUC", t["ruc_receptor"]),
                 ("Tipo de Moneda", "SOLES"), ("Forma de pago", "Crédito")]:
        w(60, y, a)
        w(330, y, ": " + b)
        y += 42
    d.line((50, 520, 1190, 520), fill="black", width=2)
    for x, s in [(60, "Cantidad"), (200, "Unidad"), (340, "Descripción"), (880, "Valor Unitario"), (1090, "Importe")]:
        w(x, 530, s, 20, True)
    for x, s in [(60, "1.00"), (200, "UNIDAD"), (340, "SERVICIO DE ASESORIA MENSUAL"), (900, money(t["subtotal"])), (1070, money(t["subtotal"]))]:
        w(x, 575, s, 20)
    for k, (a, key) in enumerate([("Op. Gravada", "subtotal"), ("IGV 18%", "igv"), ("Importe Total", "total")]):
        w(700, 760 + k * 45, a)
        w(930, 760 + k * 45, ": S/ " + money(t[key]))
    w(60, 960, "Representación impresa de la factura electrónica - DOCUMENTO SINTÉTICO DE PRUEBA", 18)
    return im


def xml(t):
    party = lambda tag, name, num: (f"<cac:{tag}><cac:Party><cac:PartyIdentification><cbc:ID>{num}</cbc:ID></cac:PartyIdentification>"
                                    f"<cac:PartyLegalEntity><cbc:RegistrationName>{name}</cbc:RegistrationName></cac:PartyLegalEntity></cac:Party></cac:{tag}>")
    return ('<?xml version="1.0" encoding="ISO-8859-1"?><Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2" '
            'xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2" '
            'xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">'
            f'<cbc:ID>{t["numero"]}</cbc:ID><cbc:IssueDate>{t["fecha_emision"]}</cbc:IssueDate><cbc:InvoiceTypeCode>01</cbc:InvoiceTypeCode>'
            f'<cbc:DocumentCurrencyCode>PEN</cbc:DocumentCurrencyCode>{party("AccountingSupplierParty", t["emisor"], t["ruc_emisor"])}'
            f'{party("AccountingCustomerParty", t["receptor"], t["ruc_receptor"])}'
            f'<cac:PaymentTerms><cbc:ID>FormaPago</cbc:ID><cbc:PaymentMeansID>Credito</cbc:PaymentMeansID><cbc:Amount>{t["total"]}</cbc:Amount></cac:PaymentTerms>'
            f'<cac:TaxTotal><cbc:TaxAmount>{t["igv"]}</cbc:TaxAmount></cac:TaxTotal><cac:LegalMonetaryTotal>'
            f'<cbc:LineExtensionAmount>{t["subtotal"]}</cbc:LineExtensionAmount><cbc:PayableAmount>{t["total"]}</cbc:PayableAmount></cac:LegalMonetaryTotal>'
            '<cac:InvoiceLine><cbc:ID>1</cbc:ID><cbc:InvoicedQuantity unitCode="ZZ">1</cbc:InvoicedQuantity>'
            f'<cbc:LineExtensionAmount>{t["subtotal"]}</cbc:LineExtensionAmount><cac:Item><cbc:Description>ASESORÍA MENSUAL</cbc:Description></cac:Item>'
            f'<cac:Price><cbc:PriceAmount>{t["subtotal"]}</cbc:PriceAmount></cac:Price></cac:InvoiceLine></Invoice>').encode("latin-1")


def excel(t):
    wb = Workbook()
    ws = wb.active
    rows = [[t["emisor"]], [t["direccion_emisor"]], ["FACTURA ELECTRÓNICA"], ["RUC: " + t["ruc_emisor"]], [t["numero"]],
            ["Fecha de Emisión:", fecha(t["fecha_emision"])], ["Señor(es):", t["receptor"]], ["RUC:", t["ruc_receptor"]],
            ["Tipo de Moneda:", "SOLES"], ["Forma de pago:", "Crédito"], ["Op. Gravada:", float(t["subtotal"])],
            ["IGV:", float(t["igv"])], ["Importe Total:", float(t["total"])]]
    for r in rows:
        ws.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def png(im):
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


def build():
    """[(nombre, bytes, verdad)]"""
    out = []
    t = invoice(0)
    out.append(("limpia.png", png(render(t)), t))
    t = invoice(1)
    buf = io.BytesIO()
    render(t).rotate(1.5, expand=True, fillcolor="white").filter(ImageFilter.GaussianBlur(0.8)).save(buf, "JPEG", quality=55)
    out.append(("foto_inclinada.jpg", buf.getvalue(), t))
    t = invoice(2)
    out.append(("rotada90.png", png(render(t).rotate(90, expand=True)), t))
    t = invoice(3)
    buf = io.BytesIO()
    render(t).save(buf, "PDF", resolution=150)
    out.append(("escaneada.pdf", buf.getvalue(), t))
    try:  # PDF con capa de texto, si reportlab está disponible
        from reportlab.pdfgen import canvas
        t = invoice(4)
        buf = io.BytesIO()
        c = canvas.Canvas(buf, pagesize=(620, 750))
        put = lambda x, y, s, size=11: (c.setFont("Helvetica", size), c.drawString(x / 2, 750 - y / 2 - size, s))
        put(60, 50, t["emisor"], 13); put(60, 100, t["direccion_emisor"]); put(840, 60, "FACTURA ELECTRÓNICA")
        put(870, 110, "RUC: " + t["ruc_emisor"]); put(915, 160, t["numero"])
        for k, (a, b) in enumerate([("Fecha de Emisión", fecha(t["fecha_emision"])), ("Señor(es)", t["receptor"]),
                                    ("RUC", t["ruc_receptor"]), ("Tipo de Moneda", "SOLES"), ("Forma de pago", "Crédito")]):
            put(60, 280 + k * 42, a); put(330, 280 + k * 42, ": " + b)
        for k, (a, key) in enumerate([("Op. Gravada", "subtotal"), ("IGV", "igv"), ("Importe Total", "total")]):
            put(700, 760 + k * 45, a); put(930, 760 + k * 45, ": S/ " + money(t[key]))
        c.save()
        out.append(("digital.pdf", buf.getvalue(), t))
    except ImportError:
        pass
    t = invoice(5)
    out.append((f"{t['ruc_emisor']}-01-{t['numero']}.xml", xml(t), t))
    t = invoice(6)
    out.append(("factura.xlsx", excel(t), t))
    t = invoice(7)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(f"{t['ruc_emisor']}-01-{t['numero']}.xml", xml(t))
        z.writestr(f"R-{t['ruc_emisor']}-01-{t['numero']}.xml", b"<?xml version='1.0'?><ApplicationResponse/>")
    out.append(("envio_sunat.zip", buf.getvalue(), t))
    return out


if __name__ == "__main__":
    dest = Path(sys.argv[1] if len(sys.argv) > 1 else "samples")
    dest.mkdir(parents=True, exist_ok=True)
    truth = {}
    for name, data, t in build():
        (dest / name).write_bytes(data)
        truth[name] = t
    (dest.parent / (dest.name + "_verdad.json")).write_text(json.dumps(truth, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{len(truth)} muestras sintéticas en {dest}")
