"""Del texto posicionado (o XML UBL) a campos normalizados de una factura peruana."""
import datetime as dt
import difflib
import re
import unicodedata
from decimal import Decimal, InvalidOperation

FIELDS = ["numero", "tipo_documento", "emisor", "ruc_emisor", "direccion_emisor", "receptor",
          "ruc_receptor", "fecha_emision", "fecha_vencimiento", "moneda", "forma_pago",
          "subtotal", "igv", "total", "pendiente", "detraccion"]
CRITICAL = ["numero", "ruc_emisor", "ruc_receptor", "fecha_emision", "moneda", "total"]
MONEY = {"subtotal", "igv", "total", "pendiente", "detraccion"}
NAMES = {"emisor", "receptor", "direccion_emisor"}


def empty():
    return {k: None for k in FIELDS}


def fold(s):
    """Mayúsculas sin tildes, conservando la longitud (las posiciones coinciden con el original)."""
    return "".join((unicodedata.normalize("NFD", c)[0].upper()[:1] or c) for c in s)


def parse_amount(s):
    """Acepta 1,180.00 | 1.180,00 | 1180 | S/ 1,180.00. Ambiguo (1,180) => miles."""
    if s is None:
        return None
    s = re.sub(r"(?i)(S\s*/\.?|US\s*\$|USD|PEN|EUR|SOLES|\$|€)", "", str(s))
    s = re.sub(r"\s+", "", s)
    if not re.fullmatch(r"-?\d[\d.,]{0,20}", s):
        return None
    last = max(s.rfind("."), s.rfind(","))
    if last >= 0 and 1 <= len(s) - last - 1 <= 2:
        whole = s[:last]
        # parte entera: dígitos o miles en grupos de 3. El OCR confunde coma y punto (31.982.34),
        # así que el separador de miles puede coincidir con el decimal, pero no mezclarse (1.2.3 se rechaza)
        if not re.fullmatch(r"-?(\d+|\d{1,3}([.,])\d{3}(?:\2\d{3})*)", whole):
            return None
        s = re.sub(r"[.,]", "", whole) + "." + s[last + 1:]
    elif last >= 0:
        if not re.fullmatch(r"-?\d{1,3}([.,]\d{3})+", s):
            return None
        s = re.sub(r"[.,]", "", s)
    try:
        return format(Decimal(s).quantize(Decimal("0.01")), "f")
    except InvalidOperation:
        return None


MONTHS = {m: i + 1 for i, m in enumerate(
    "ENE FEB MAR ABR MAY JUN JUL AGO SEP OCT NOV DIC".split())}
DATE_RE = (r"(\d[\dOQ]{3}-[\dOQ]{1,2}-[\dOQ]{1,2}|\d{1,2}\s*[/\-.]\s*\d{1,2}\s*[/\-.]\s*\d{2,4}"
           r"|\d{1,2}\s*(?:DE\s*)?[A-Z]{3,10}\s*(?:DE|DEL)?\s*\d{4})")


def parse_date(s):
    if s is None:
        return None
    s = fold(str(s).strip())
    if re.match(r"[\dOQ]{4}-[\dOQ]{1,2}-[\dOQ]{1,2}", s):   # confusión OCR O,Q/0 en fechas ISO
        s = re.sub(r"[OQ]", "0", s)
    try:
        m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T].*)?", s)
        if m:
            return dt.date(*map(int, m.groups())).isoformat()
        m = re.fullmatch(r"(\d{1,2})\s*[/\-.]\s*(\d{1,2})\s*[/\-.]\s*(\d{2}|\d{4})", s)
        if m:  # convención peruana: día/mes/año
            d, mo, y = map(int, m.groups())
            return dt.date(y + 2000 if y < 100 else y, mo, d).isoformat()
        m = re.fullmatch(r"(\d{1,2})\s*(?:DE\s*)?([A-Z]{3,10})\s*(?:DE|DEL)?\s*(\d{4})", s)
        if m:
            mo = MONTHS.get(m.group(2)[:3].replace("SET", "SEP"))
            if mo:
                return dt.date(int(m.group(3)), mo, int(m.group(1))).isoformat()
    except ValueError:
        return None
    return None


def valid_ruc(s):
    if not s or not re.fullmatch(r"(10|15|16|17|20)\d{9}", s):
        return False
    r = 11 - sum(int(a) * b for a, b in zip(s, [5, 4, 3, 2, 7, 6, 5, 4, 3, 2])) % 11
    return r % 10 == int(s[-1])


def parse_number_id(s):
    m = re.search(r"\b([EFB][A-Z0-9]{3})\s*[-–—]\s*(\d{1,8})(?!\d)", fold(str(s)))
    if not m:
        return None
    serie = m.group(1)
    if re.fullmatch(r"[EFB][OQ0-9]{3}", serie):   # confusión OCR O,Q/0 en series numéricas
        serie = serie[0] + re.sub(r"[OQ]", "0", serie[1:])
    return f"{serie}-{int(m.group(2))}"


def normalize(field, value):
    if value is None:
        return None
    s = " ".join(str(value).split())
    if not s or fold(s) in ("NULL", "NONE", "N/A", "-", "NO APLICA"):
        return None
    if field in MONEY:
        return parse_amount(s)
    if field.startswith("fecha"):
        return parse_date(s)
    if field.startswith("ruc"):
        d = re.sub(r"\D", "", s)
        return d if len(d) == 11 else None
    if field == "numero":
        return parse_number_id(s)
    f = fold(s)
    if field == "moneda":
        if re.search(r"DOLAR|USD|US ?\$", f):
            return "USD"
        if re.search(r"SOL|PEN|S ?/", f):
            return "PEN"
        return "EUR" if re.search(r"EUR|€", f) else None
    if field == "forma_pago":
        return "Crédito" if "CRED" in f else "Contado" if "CONTADO" in f else None
    if field == "tipo_documento":
        for key, name in (("CREDITO", "Nota de crédito"), ("DEBITO", "Nota de débito"),
                          ("BOLETA", "Boleta"), ("HONORARIO", "Recibo por honorarios"),
                          ("FACTURA", "Factura")):
            if key in f:
                return name
        return {"01": "Factura", "03": "Boleta", "07": "Nota de crédito", "08": "Nota de débito"}.get(s)
    return s.strip(" :;|")[:300] or None


def compare_key(field, value):
    """Clave de igualdad entre motores: tolera espacios, tildes y puntuación en textos."""
    v = normalize(field, value)
    if v is None:
        return None
    if field in NAMES:
        return re.sub(r"[^A-Z0-9]", "", fold(v))
    return v


# ---------------------------------------------------------------- filas
# Códigos de producto que ya confirmaste en revisiones (se cargan al procesar; vacío si no hay aprendizaje)
KNOWN_CODES = set()
_CODE_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-_./]{1,24}$")


def _edit1(a, b):
    """¿Difieren en a lo sumo una sustitución, inserción o borrado?"""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) <= 1
    a, b = (a, b) if len(a) < len(b) else (b, a)
    return any(a == b[:i] + b[i + 1:] for i in range(len(b)))


def split_codigo(text, has_code_col):
    """Separa el código de producto del inicio de «text». Devuelve (codigo|None, resto).
    Solo el código sale de la descripción: lo que queda es lo que dice la columna Descripción.
    Un código se reconoce si es uno ya confirmado (también con 1 carácter mal leído) o, cuando la tabla
    tiene columna «Código», si parece un código (mayúsculas/dígitos sin espacios)."""
    m = re.match(r"\s*(\S+)(?:\s+(.*))?$", text or "", re.S)
    if not m:
        return None, text
    tok, rest = m.group(1), (m.group(2) or "").strip()
    if tok in KNOWN_CODES:
        return tok, rest
    near = [k for k in KNOWN_CODES if len(k) >= 4 and _edit1(tok, k)] if _CODE_TOKEN.match(tok) else []
    if len(near) == 1:  # «5ERV001» → «SERV001» si ya validaste ese código
        return near[0], rest
    if has_code_col and _CODE_TOKEN.match(tok) and tok == tok.upper() and (re.search(r"\d", tok) or len(tok) >= 3):
        return tok, rest
    return None, text


def group_rows(segs):
    """Agrupa segmentos en filas visuales por página."""
    rows = []
    for s in sorted(segs, key=lambda s: (s["p"], (s["y0"] + s["y1"]) / 2, s["x0"])):
        cy, h = (s["y0"] + s["y1"]) / 2, max(s["y1"] - s["y0"], 1e-4)
        r = rows[-1] if rows else None
        if r and r["p"] == s["p"] and abs(cy - r["cy"]) < 0.6 * min(h, r["h"]):
            r["segs"].append(s)
            r["cy"] = (r["cy"] * (len(r["segs"]) - 1) + cy) / len(r["segs"])
        else:
            rows.append({"p": s["p"], "cy": cy, "h": h, "segs": [s]})
    for r in rows:
        r["segs"].sort(key=lambda s: s["x0"])
        r["text"] = "   ".join(s["t"] for s in r["segs"])
        r["f"] = fold(r["text"])
    return rows


AMOUNT_TOKEN = r"(?<![\w.,])-?\d{1,3}(?:[., ]\d{3})*[.,]\d{2}(?![\d%])|(?<![\w.,])-?\d+[.,]\d{2}(?![\d%])"
COMPANY = r"(S\.?\s?A\.?\s?C\.?|S\.?\s?A\.?\s?A?\.?|S\.?\s?R\.?\s?L\.?|E\.?\s?I\.?\s?R\.?\s?L\.?)\s*$"
CLIENT_LABEL = r"(SENOR(?:\s*\(?ES\)?)?|CLIENTE|ADQUIRI?ENTE|RECEPTOR|RAZON\s*SOCIAL(?:\s*DEL\s*CLIENTE)?)"
ANY_LABEL = (r"(RUC|R\.U\.C|FECHA|SENOR|CLIENTE|DIRECCION|TIPO\s*DE\s*MONEDA|MONEDA|FORMA\s*DE\s*PAGO"
             r"|OBSERVACION|FACTURA|ADQUIRI?ENTE|RECEPTOR|TELEFONO|EMAIL|CANTIDAD)")


def sectioned(rows):
    """Formato «Reporte de comprobante electrónico»: bloques DATOS DEL EMISOR / DATOS DEL CLIENTE.
    Ambos bloques repiten las etiquetas RUC y RAZÓN SOCIAL, así que hay que leerlas por bloque."""
    def find(pattern, start=0):
        return next((i for i in range(start, len(rows)) if re.search(pattern, rows[i]["f"])), None)

    e = find(r"DATOS\s*DEL\s*EMISOR")
    c = find(r"DATOS\s*DEL\s*CLIENTE")
    if e is None or c is None or c <= e:
        return None
    end = find(r"^\W*DETALLE", c)
    return {"emisor": range(e + 1, c), "cliente": range(c + 1, end if end is not None else min(c + 8, len(rows)))}


def parse_sections(rows, sec, put):
    def value(block, label):
        for i in sec[block]:
            m = re.search(label + r"\s*:?\s*(\S.*)", rows[i]["f"])
            if m:
                return rows[i]["text"][m.start(1):m.end(1)], i
        return None, None

    def document_number(block, label, key):
        raw, i = value(block, label)
        if raw:
            digits = re.sub(r"[OQ]", "0", fold(raw.split()[0]))
            if re.fullmatch(r"\d{11}", digits):
                put(key, digits, rows[i])

    for block, name_key in (("emisor", "emisor"), ("cliente", "receptor")):
        raw, i = value(block, r"RAZON\s*SOCIAL")
        if raw:
            put(name_key, raw, rows[i])
    document_number("emisor", r"^\W*R\.?U\.?C\.?", "ruc_emisor")
    document_number("cliente", r"NUMERO\s*DE\s*DOCUMENTO", "ruc_receptor")
    raw, i = value("emisor", r"DOMICILIO\s*FISCAL")
    if raw:
        for j in range(i + 1, sec["emisor"].stop):  # dirección en varias líneas
            if ":" in rows[j]["text"]:
                break
            raw += " " + rows[j]["text"]
        put("direccion_emisor", re.sub(r"(\s*,)+\s*$", "", raw), rows[i])


ACTIVE_RULES = {}  # etiquetas aprendidas vigentes; las fija el hilo de procesamiento


def parse_fields(segs, extra=None, tabla=False):
    """Devuelve (fields, evidence, items, cuotas)."""
    extra = ACTIVE_RULES if extra is None else extra
    rows = group_rows(segs)
    out, ev = empty(), {}

    def put(k, raw, row, seg=None):
        v = normalize(k, raw)
        if v is None or out[k] is not None:
            return False
        out[k] = v
        box = seg or _union(row["segs"])
        ev[k] = {"page": row["p"], "text": row["text"][:240],
                 "box": [round(box[c], 4) for c in ("x0", "y0", "x1", "y1")]}
        return True

    def after(row_i, pattern, value_re, below=True):
        """Valor a la derecha de la etiqueta; si no, en la fila inmediata inferior."""
        row = rows[row_i]
        m = re.search(pattern, row["f"])
        if not m:
            return None
        tail = row["f"][m.end():]
        vm = re.search(value_re, tail)
        if vm:
            a = m.end() + vm.start(1)
            return row["text"][a:a + len(vm.group(1))], row
        if below and row_i + 1 < len(rows) and not tail.strip(" :.-"):
            nxt = rows[row_i + 1]
            vm = re.search(value_re, nxt["f"])
            # la fila inferior solo sirve si es un valor suelto, no si trae su propia etiqueta
            if vm and nxt["p"] == row["p"] and not re.search(r"[A-Z]{3,}", nxt["f"][:vm.start(1)]):
                return nxt["text"][vm.start(1):vm.end(1)], nxt
        return None

    def labelled(k, patterns, value_re, last=False):
        order = range(len(rows) - 1, -1, -1) if last else range(len(rows))
        for pat in extra.get(k, []) + patterns:
            for i in order:
                hit = after(i, pat, value_re)
                if hit and put(k, hit[0], hit[1]):
                    return

    # número y tipo
    for row in rows:
        if parse_number_id(row["text"]) and not re.search(r"GUIA|REFERENCIA|ORDEN|DOC\.? ?RELAC|MODIFICA", row["f"]):
            put("numero", row["text"], row)
        if re.search(r"(FACTURA|BOLETA\s*DE\s*VENTA|NOTA\s*DE\s*(CREDITO|DEBITO)|RECIBO\s*POR\s*HONORARIOS)\s*(DE\s*VENTA\s*)?ELECTRONIC", row["f"]) \
                and "REPRESENTACION" not in row["f"]:
            m = re.search(r"NOTA\s*DE\s*(CREDITO|DEBITO)|FACTURA|BOLETA|HONORARIOS", row["f"])
            put("tipo_documento", m.group(0), row)

    for row in rows:
        m = re.search(r"TIPO\s*DE\s*COMPROBANTE\s*:?\s*(NOTA\s*DE\s*(?:CREDITO|DEBITO)|BOLETA|FA[A-Z]{2,4}A)", row["f"])
        if m:  # el OCR suele leer FACURA o FADURA
            put("tipo_documento", "FACTURA" if m.group(1).startswith("FA") else m.group(1), row)

    sec = sectioned(rows)
    if sec:
        parse_sections(rows, sec, put)

    # cliente y RUC
    client_i = next((i for i, r in enumerate(rows)
                     if re.search(r"^\W*" + CLIENT_LABEL + r"|\s{2}" + CLIENT_LABEL, r["f"])), None)
    rucs = []
    for i, row in enumerate(rows):
        for m in re.finditer(r"(?<!\d)((?:10|15|16|17|20)\d{9})(?!\d)", row["f"]):
            rucs.append((i, m.group(1), row, bool(re.search(r"CLIENTE|ADQUIR|RECEPTOR", row["f"]))))
    receptor = next((x for x in rucs if x[3]), None)
    if receptor is None and client_i is not None:
        receptor = next((x for x in rucs if client_i - 1 <= x[0] <= client_i + 4
                         and valid_ruc(x[1])), None)
    # sin etiqueta de cliente legible, un RUC bajo la fecha de emisión no se asume del emisor
    date_i = next((i for i, r in enumerate(rows) if re.search(r"FECHA\s*(?:DE\s*)?EMISION", r["f"])), None)
    below = {x[1] for x in rucs if client_i is None and date_i is not None and x[0] > date_i}
    in_client = {x[1] for x in rucs if client_i is not None and client_i <= x[0] <= client_i + 2}
    emisor = next((x for x in rucs if (not receptor or x[1] != receptor[1]) and not x[3]
                   and x[1] not in in_client and x[1] not in below
                   and "PROVEEDOR" not in x[2]["f"].split("RUC")[0][-3:]), None)
    if receptor is None:
        receptor = next((x for x in rucs if emisor and x[1] != emisor[1]), None)
    if sec:  # con bloques explícitos no se adivina: un hueco es mejor que cruzar emisor y cliente
        emisor = receptor = client_i = None
    if emisor:
        put("ruc_emisor", emisor[1], emisor[2])
    if receptor:
        put("ruc_receptor", receptor[1], receptor[2])

    # nombres y dirección
    if client_i is not None:
        hit = after(client_i, CLIENT_LABEL, r"^[\s:.\-]*([^\s:.\-].{2,}?)(?=\s{3}|$)")
        if hit:
            put("receptor", hit[0], hit[1])
    for row in [] if sec else rows:
        m = re.search(r"(?:EMISOR|PROVEEDOR)\s*:\s*(.{3,}?)(?=\s{3}|$)", row["f"])
        if m:
            put("emisor", row["text"][m.start(1):m.end(1)], row)
    head = []  # bloque superior izquierdo de la primera página
    for i, row in enumerate([] if sec else rows[:14]):
        if row["p"] != 1 or (client_i is not None and i >= client_i):
            break
        for s in row["segs"]:
            f = fold(s["t"])
            if s["x0"] < 0.5 and not re.match(r"\W*" + ANY_LABEL, f) and re.search(r"[A-Z]{3}", f) \
                    and not parse_number_id(f) and not re.search(r"ELECTRONIC|REPRESENTACION|EMISOR|PROVEEDOR", f):
                head.append((row, s))
    if head and (emisor or out["numero"]):
        named = next((h for h in head[:5] if re.search(COMPANY, fold(h[1]["t"]))), head[0])
        put("emisor", named[1]["t"], named[0], named[1])
        j = head.index(named)
        addr = [h for h in head[j + 1:j + 4]
                if re.search(r"\b(AV|JR|CAL|CALLE|MZA?|LOTE|URB|PSJE|CAR|NRO|INT)\b|\d"
                             r"|^[A-Z .]+-[A-Z .]+-[A-Z .]+$", fold(h[1]["t"]))][:2]
        if addr:
            put("direccion_emisor", " ".join(a[1]["t"] for a in addr), addr[0][0], addr[0][1])
    for row in rows:
        m = re.search(r"DIRECCION\s*(?:DEL\s*)?EMISOR\s*:\s*(.{4,}?)(?=\s{3}|$)", row["f"])
        if m:
            out["direccion_emisor"] = None
            put("direccion_emisor", row["text"][m.start(1):m.end(1)], row)

    sep = r"^[^0-9]{0,25}?"
    labelled("fecha_emision", [r"FECHA\s*(?:DE\s*)?EMISION", r"F\.\s*EMISION", r"^\W*FECHA(?!\s*(?:DE\s*)?VENC)"],
             sep + DATE_RE)
    labelled("fecha_vencimiento", [r"FECHA\s*(?:DE\s*)?VENCIMIENTO", r"F\.\s*VENC\w*"], sep + DATE_RE)
    labelled("moneda", [r"TIPO\s*DE\s*MONEDA", r"MONEDA"],
             r"^[\s:.\-]*((?:SOLES|SOL\b|DOLAR\w*(?:\s*AMERICANOS)?|PEN|USD|US\s*\$|S/|EUR\w*))")
    labelled("forma_pago", [r"FORMA\s*DE\s*PAGO", r"CONDICION(?:ES)?\s*DE\s*PAGO"],
             r"^[\s:.\-]*((?:AL\s*)?(?:CREDITO|CONTADO))")

    amount = r"(?:^[^0-9\-]{0,30}?(?:\(?\d{1,2}(?:\.\d+)?\s*%\)?)?[^0-9\-]{0,12}?)(" + AMOUNT_TOKEN + ")"
    labelled("total", [r"IMPORTE\s*TOTAL(?:\s*DE\s*LA\s*VENTA)?", r"TOTAL\s*A\s*PAGAR", r"MONTO\s*TOTAL",
                       r"(?<![A-Z])(?<!SUB )(?<!SUB-)TOTAL(?!\s*(?:VALOR|OP|DESC|ANTIC|IGV|DE\s*DESC))"], amount, last=True)
    # suma de valor de venta gravado + exonerado + inafecto + exportación (las gratuitas no se cobran)
    parts = []
    for i, row in enumerate(rows):
        hit = after(i, r"TOTAL\s*VALOR\s*(?:DE\s*)?VENTA\s*(?:GRAVAD|EXONERAD|INAFECT|EXPORTACI)\w*",
                    r"^[^0-9\-]{0,15}?(" + AMOUNT_TOKEN + ")", below=False)
        if hit and parse_amount(hit[0]) is not None:
            parts.append((Decimal(parse_amount(hit[0])), row))
    if parts:
        charged = [p for p in parts if p[0] != 0] or parts
        put("subtotal", format(sum(p[0] for p in charged), "f"), charged[0][1])
    labelled("subtotal", [r"OP(?:ERACION(?:ES)?)?\.?\s*GRAVADAS?", r"SUB\s*-?\s*TOTAL(?:\s*VENTAS?)?",
                          r"(?:TOTAL\s*)?VALOR\s*(?:DE\s*)?VENTA(?!\s*(?:UNIT|POR|(?:DE\s*)?(?:LAS\s*)?OP))"], amount, last=True)
    labelled("igv", [r"I\.?\s?G\.?\s?V\.?"], amount, last=True)
    labelled("pendiente", [r"(?:MONTO|IMPORTE)\s*(?:NETO\s*)?PENDIENTE(?:\s*DE\s*PAGO)?"], amount)
    labelled("detraccion", [r"(?:MONTO|IMPORTE)\s*(?:DE\s*(?:LA\s*)?)?DETRACCION",
                            r"(?<!PORCENTAJE DE )(?<!PORCENTAJE DE LA )DETRACCION(?!\s*:?\s*\d{1,2}(?:[.,]\d+)?\s*%)"], amount)

    if out["moneda"] is None:
        for row in reversed(rows):
            if "total" in ev and re.search(r"IMPORTE|TOTAL", row["f"]) and re.search(r"S\s*/|US\s*\$", row["f"]):
                put("moneda", re.search(r"S\s*/|US\s*\$", row["f"]).group(0), row)

    # ítems y cuotas
    items, cuotas, in_table, last_is_tax, has_line_total, has_unit_col = [], [], bool(tabla), False, False, False
    has_code_col = False
    def linea(cant, middle, um, vu, imp):
        """Una línea de detalle: unidad | código | descripción. A «descripcion» solo llega su propia columna."""
        unidad = middle[:um.end()].strip() if um else None
        codigo, desc = split_codigo((middle[um.end():] if um else middle).strip(), has_code_col)
        return {"cantidad": cant, "unidad": unidad, "codigo": codigo, "descripcion": desc.strip(),
                "valor_unitario": vu, "importe": imp}
    table_rows = []  # renglones de la tabla de detalle, por si no se pueden leer importes (respaldo de la glosa)
    for row in rows:
        f = row["f"]
        # «Cant», «Cant.» y «Cantidad» valen como encabezado
        if re.search(r"CANT(?:IDAD)?\b", f) and re.search(r"DESCRIPCION|CONCEPTO|DETALLE|GLOSA", f):
            in_table = True
            table_rows = []
            last_is_tax = bool(re.search(r"ICBPER\W*$", f))
            has_line_total = bool(re.search(r"PRECIO.*VALOR", f))
            has_unit_col = bool(re.search(r"UNIDAD|U\.?\s?M\.?\b|MEDIDA", f))
            has_code_col = bool(re.search(r"\bCOD(?:IGO)?\b", f))
            continue
        q = re.search(r"(?:CUOTA\s*)?(\d{1,3})\s+" + DATE_RE + r"\s+(?:S/\s*|US\$\s*)?(" + AMOUNT_TOKEN + ")", f)
        if q and not in_table:
            cuotas.append({"numero": q.group(1), "fecha": parse_date(q.group(2)),
                           "importe": parse_amount(q.group(3))})
            continue
        if not in_table:
            continue
        if re.search(r"OP\.|GRAVAD|SUB\s*-?TOTAL|IGV|IMPORTE\s*TOTAL|^\W*SON\b|VALOR\s*DE\s*VENTA|FORMA\s*DE\s*PAGO|INFORMACION|DESCUENTO\s*GLOBAL|TOTAL\s*VALOR\s*VENTA", f):
            in_table = False
            continue
        table_rows.append(row["text"])
        nums = list(re.finditer(AMOUNT_TOKEN, row["text"]))
        qty = re.match(r"\s*(\d+(?:[.,]\d+)?)(?=\s)", row["text"])
        if nums and qty:
            first = next((n for n in nums if n.start() >= qty.end()), None)
            if first is None:
                continue
            middle = row["text"][qty.end():first.start()].strip()
            # la unidad solo se separa si la tabla tiene columna de unidad: así «SERVICIO DE …»
            # no pierde su primera palabra y la descripción queda tal cual está en la factura
            codes = r"UNIDAD(?:ES)?|UND|NIU|ZZ|KG" + (r"|SERVICIO(?!\s+(?:DE|DEL|PARA|EN|POR)\b)|HORAS?(?!\s+(?:DE|DEL)\b)|MES(?:ES)?(?!\s+(?:DE|DEL)\b)" if has_unit_col else "")
            um = re.match(r"(" + codes + r")\b\s*", fold(middle))
            values = [parse_amount(n.group(0)) for n in nums if n.start() >= first.start()]
            if has_line_total and len(values) >= 3:  # valor unit., precio unit., valor venta [, ICBPER]
                if last_is_tax and len(values) >= 4:
                    values = values[:-1]
                items.append(linea(qty.group(1), middle, um, values[0], values[-1]))
                continue
            if last_is_tax and len(values) > 1:  # formato del portal SUNAT: no trae importe por línea
                values = values[:-1]
                items.append(linea(qty.group(1), middle, um, values[0], values[1] if len(values) > 1 else None))
                continue
            items.append(linea(qty.group(1), middle, um, values[0] if len(values) > 1 else None, values[-1]))
        elif items and not nums and len(row["text"].strip()) > 2:
            items[-1]["descripcion"] += "\n" + row["text"].strip()  # la glosa multilínea se conserva
    if not items:
        # Hay tabla pero no se pudo armar ninguna línea con cantidad e importes (otro diseño o lectura
        # parcial): se rescata al menos la glosa, el texto antes del primer número de cada renglón.
        for text in table_rows:
            glosa = re.split(r"\s\d[\d.,]*(?:\s|$)", " " + text, maxsplit=1)[0].strip()
            if len(re.findall(r"[^\W\d_]", glosa)) >= 4 and not re.match(r"(?:SUB\s*-?)?TOTAL|SON\b|IMPORTE", fold(glosa)):
                items.append({"cantidad": None, "unidad": None, "codigo": None, "descripcion": glosa,
                              "valor_unitario": None, "importe": None})
    return out, ev, items, cuotas


def _union(segs):
    return {"x0": min(s["x0"] for s in segs), "y0": min(s["y0"] for s in segs),
            "x1": max(s["x1"] for s in segs), "y1": max(s["y1"] for s in segs)}


def transcript(segs):
    return "\n".join(r["text"] for r in group_rows(segs))


# ---------------------------------------------------------------- XML UBL 2.1
def parse_xml(data):
    """UBL 2.1 SUNAT. defusedxml respeta la codificación declarada (p. ej. ISO-8859-1)."""
    from defusedxml import ElementTree as ET
    root = ET.fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    kind = root.tag.split("}")[-1]
    if kind not in ("Invoice", "CreditNote", "DebitNote"):
        raise ValueError(f"XML {kind}: no es un comprobante UBL (¿es un CDR?)")
    for el in root.iter():
        el.tag = el.tag.split("}")[-1]

    def get(*paths, node=root):
        for p in paths:
            el = node.find(p)
            if el is not None and el.text and el.text.strip():
                return el.text.strip()
        return None

    def party(tag, k):
        base = f"{tag}/Party/"
        return {"name": get(base + "PartyLegalEntity/RegistrationName", base + "PartyName/Name"),
                "ruc": get(base + "PartyIdentification/ID", f"{tag}/CustomerAssignedAccountID"),
                "address": get(base + "PartyLegalEntity/RegistrationAddress/AddressLine/Line")}[k]

    code = get("InvoiceTypeCode") or {"CreditNote": "07", "DebitNote": "08"}.get(kind, "01")
    total_node = "RequestedMonetaryTotal" if kind == "DebitNote" else "LegalMonetaryTotal"
    igv = None
    for sub in root.findall("TaxTotal/TaxSubtotal"):
        if get("TaxCategory/TaxScheme/ID", node=sub) == "1000":
            igv = get("TaxAmount", node=sub)
    raw = {"numero": get("ID"), "tipo_documento": code,
           "emisor": party("AccountingSupplierParty", "name"),
           "ruc_emisor": party("AccountingSupplierParty", "ruc"),
           "direccion_emisor": party("AccountingSupplierParty", "address"),
           "receptor": party("AccountingCustomerParty", "name"),
           "ruc_receptor": party("AccountingCustomerParty", "ruc"),
           "fecha_emision": get("IssueDate"), "fecha_vencimiento": get("DueDate"),
           "moneda": get("DocumentCurrencyCode"),
           "subtotal": get(f"{total_node}/LineExtensionAmount", f"{total_node}/TaxExclusiveAmount"),
           "igv": igv or get("TaxTotal/TaxAmount"), "total": get(f"{total_node}/PayableAmount")}
    cuotas = []
    for term in root.findall("PaymentTerms"):
        ident, means = get("ID", node=term), get("PaymentMeansID", node=term)
        if ident == "Detraccion":
            raw["detraccion"] = get("Amount", node=term)
        if ident != "FormaPago" or not means:
            continue
        if means.startswith("Cuota"):
            cuotas.append({"numero": means[5:], "fecha": get("PaymentDueDate", node=term),
                           "importe": parse_amount(get("Amount", node=term))})
        else:
            raw["forma_pago"] = means
            raw["pendiente"] = get("Amount", node=term)
    items = []
    for line in root.findall(kind + "Line" if kind != "Invoice" else "InvoiceLine"):
        q = next((line.find(t) for t in ("InvoicedQuantity", "CreditedQuantity", "DebitedQuantity")
                  if line.find(t) is not None), None)
        items.append({"cantidad": q.text if q is not None else None,
                      "unidad": q.get("unitCode") if q is not None else None,
                      "codigo": (get("Item/SellersItemIdentification/ID", node=line) or None),
                      "descripcion": " ".join((d.text or "").strip() for d in line.findall("Item/Description")),
                      "valor_unitario": parse_amount(get("Price/PriceAmount", node=line)),
                      "importe": parse_amount(get("LineExtensionAmount", node=line))})
    out, ev = empty(), {}
    for k in FIELDS:
        out[k] = normalize(k, raw.get(k))
        if out[k] is None and k == "numero" and raw.get(k):
            out[k] = raw[k].strip()
        if out[k] is not None:
            ev[k] = {"page": None, "text": f"XML: {raw.get(k)}", "box": None}
    return out, ev, items, cuotas


# ---------------------------------------------------------------- controles de negocio
# Marcadores de dirección física peruana: vía (AV., JR., CALLE…), número (NRO, Nº, S/N), lote/manzana, urbanización, km, piso/oficina…
_VIA = r"(?:AV|AVDA|AVENIDA|JR|JIRON|CALLE|CA|PSJE?|PASAJE|ALAMEDA|MALECON|CARRETERA|CARR|PROLONG(?:ACION)?|OVALO|PLAZA)"
_DIR_INICIO = re.compile(rf"^\s*{_VIA}\b\.?\s", re.I)
_DIR_MARCAS = [re.compile(p, re.I) for p in (
    rf"\b{_VIA}\b\.?\s+\S", r"\b(?:NRO|NUM|NUMERO|N[°º])\.?\s*\d", r"\bS/N\b", r"\b(?:MZ|MZA|MANZANA|LT|LOTE)\.?\s*[A-Z0-9]{1,4}\b",
    r"\b(?:URB|URBANIZACION|AA\.?HH|ASOC|COOP|RESIDENCIAL|CONDOMINIO)\b\.?", r"\bKM\.?\s*\d", r"\b(?:DPTO|DEPARTAMENTO|OFC?|OFICINA|INT|PISO)\.?\s*\d",
    r"\b(?:LIMA|CALLAO|AREQUIPA|CUSCO|TRUJILLO|PIURA)\b.*\b(?:LIMA|CALLAO|AREQUIPA|CUSCO|LA LIBERTAD|PIURA)\b", r"\b[A-Z]{3,}\s*-\s*[A-Z]{3,}\s*-\s*[A-Z]{3,}\b",
    r"\b\d{2,5}\b.*\b(?:SAN|SANTA|SANTIAGO|MIRAFLORES|SURCO|ATE|LINCE|BARRANCO|CHORRILLOS|COMAS|CERCADO)\b")]


def parece_direccion(texto):
    """¿Esto tiene estructura de dirección física y no de nombre de empresa? Empieza con una vía (AV., JR., CALLE…) o junta dos o más marcas
    de dirección (número, lote/manzana, urbanización, km, distrito-provincia-departamento)."""
    t = " ".join(str(texto or "").upper().replace("Ñ", "N").split())
    if len(t) < 6:
        return False
    return bool(_DIR_INICIO.match(t)) or sum(bool(m.search(t)) for m in _DIR_MARCAS) >= 2


def mismo_texto(a, b, umbral=0.88):
    """Dos textos casi iguales (ignora mayúsculas, signos y espacios)."""
    na, nb = (re.sub(r"[^A-Z0-9]", "", str(x or "").upper()) for x in (a, b))
    return bool(na and nb) and (na == nb or difflib.SequenceMatcher(None, na, nb).ratio() >= umbral)


def validate(f, items=(), cuotas=()):
    issues = [f"Falta campo crítico: {k}" for k in CRITICAL if not f.get(k)]
    if f.get("emisor") and parece_direccion(f["emisor"]):
        issues.append("El emisor tiene estructura de dirección, no de nombre de empresa")
    if f.get("emisor") and f.get("direccion_emisor") and mismo_texto(f["emisor"], f["direccion_emisor"]):
        issues.append("El emisor y la dirección del emisor dicen lo mismo")
    for k in ("ruc_emisor", "ruc_receptor"):
        if f.get(k) and not valid_ruc(f[k]):
            issues.append(f"Dígito verificador inválido: {k}")
    if f.get("ruc_emisor") and f.get("ruc_emisor") == f.get("ruc_receptor"):
        issues.append("Emisor y receptor tienen el mismo RUC")
    num = lambda k: Decimal(f[k]) if parse_amount(f.get(k)) else None
    s, i, t = num("subtotal"), num("igv"), num("total")
    if None not in (s, i, t) and abs(s + i - t) > Decimal("0.05"):
        issues.append("Subtotal + IGV no cuadra con el total (revisar cargos, descuentos u operaciones no gravadas)")
    if s is not None and i is not None and i != 0 and abs(i - s * Decimal("0.18")) > Decimal("0.10") \
            and abs(i - s * Decimal("0.105")) > Decimal("0.10"):
        issues.append("IGV no corresponde a 18 % ni 10.5 % del subtotal")
    amounts = [parse_amount(x.get("importe")) for x in items]
    if items and all(amounts) and s is not None and abs(sum(map(Decimal, amounts)) - s) > Decimal("0.05"):
        issues.append("La suma de ítems no cuadra con el subtotal")
    due = [parse_amount(c.get("importe")) for c in cuotas]
    if cuotas and all(due) and num("pendiente") is not None and abs(sum(map(Decimal, due)) - num("pendiente")) > Decimal("0.05"):
        issues.append("La suma de cuotas no cuadra con el monto pendiente")
    if f.get("fecha_emision") and f["fecha_emision"] > (dt.date.today() + dt.timedelta(days=1)).isoformat():
        issues.append("Fecha de emisión futura")
    return issues


def norm_nl(text):
    """Un solo tipo de salto de línea («\\n»): \\r\\n, \\r, NEL y los separadores Unicode se unifican."""
    return re.sub(r"\r\n|\r|\x85|\u2028|\u2029", "\n", text) if isinstance(text, str) else text


def glosa_text(items):
    """Descripciones de todas las líneas de una factura en un solo texto. Cada línea de detalle es una
    transacción: con más de una se numeran («1) …», «2) …») para no confundirlas con una descripción de
    varios renglones. Con una sola, queda tal cual."""
    textos = [norm_nl(i.get("descripcion") or "").strip() for i in items]
    if len(items) <= 1:
        return next((t for t in textos if t), "")
    return "\n".join(f"{n}) {t}" for n, t in enumerate(textos, 1))
