"""Nivel de confianza por campo y por factura.

Diseño (basado en la práctica de la literatura de Document AI: señales múltiples, validación semántica y
agregación que no deja que un campo clave malo quede escondido en un promedio):

  confianza del campo  p = A · R · V
    A  acuerdo: parte de los motores independientes (familias) que respaldan el valor ganador.
       Una sola familia pesa poco porque los motores de una familia comparten errores. El XML vale 1.
    R  fiabilidad histórica: pesos aprendidos de tus validaciones (0.80 + 0.20 · peso del mejor motor).
    V  validación semántica: dígito verificador del RUC, formato de serie-número, fecha plausible,
       subtotal + IGV = total, palabras posiblemente cortadas, etc. Cada falla multiplica por un factor < 1.

  confianza de la factura = media geométrica ponderada de los campos (castiga cualquier campo bajo)
    y TOPE por el peor campo clave: ninguna factura puede tener más confianza que su campo clave más débil
    (+0.10 en campos críticos, +0.20 en emisor, dirección y descripción). Así no puede darse la contradicción
    de «factura con confianza alta pero total, número o emisor mal leídos».

Honestidad: mientras no haya facturas validadas, los porcentajes son una estimación (sin calibrar). Con
validaciones, `calibracion` compara cada nivel contra los aciertos reales.
"""
import datetime as dt
import difflib
import math
import re
from decimal import Decimal

from .ensemble import engine_weight
from .extract import compare_key, mismo_texto, parece_direccion, parse_amount, valid_ruc

ALTA, MEDIA = 0.85, 0.60
FAM = {1: 0.70, 2: 0.92}
PESOS = {"total": 3, "numero": 3, "ruc_emisor": 3, "emisor": 2, "descripcion": 2, "fecha_emision": 2,
         "ruc_receptor": 2, "direccion_emisor": 1.5, "moneda": 1.5, "receptor": 1, "subtotal": 1, "igv": 1,
         "tipo_documento": 0.5}
CLAVE_CRITICA = ("total", "numero", "ruc_emisor", "ruc_receptor", "fecha_emision", "moneda")
CLAVE_BLANDA = ("emisor", "direccion_emisor", "descripcion")
OPCIONALES = ("fecha_vencimiento", "forma_pago", "pendiente", "detraccion")
CAMPOS = list(PESOS) + [k for k in OPCIONALES]
NUMERO = re.compile(r"^[A-Z0-9]{1,4}-\d{1,10}$")


NOMBRES = {"numero": "Serie-número", "tipo_documento": "Tipo", "emisor": "Emisor", "ruc_emisor": "RUC emisor",
           "direccion_emisor": "Dirección emisor", "receptor": "Receptor", "ruc_receptor": "RUC receptor",
           "fecha_emision": "Fecha emisión", "fecha_vencimiento": "Vencimiento", "moneda": "Moneda",
           "forma_pago": "Forma de pago", "subtotal": "Subtotal", "igv": "IGV", "total": "Total",
           "pendiente": "Neto pendiente", "detraccion": "Detracción", "descripcion": "Descripción"}


def _pct(x):
    return f"{round(100 * x)} %"


def nivel(p):
    return "sin_dato" if p is None else "alta" if p >= ALTA else "media" if p >= MEDIA else "baja"


def _fam(ids, meta):
    return {meta.get(e, {}).get("family", e) for e in ids}


def _acuerdo(share, families):
    return share * (FAM.get(len(families), 1.0))


def _dec(v):
    return Decimal(v) if parse_amount(v) else None


def _cuadra(values):
    s, i, t = (_dec(values.get(k)) for k in ("subtotal", "igv", "total"))
    if None in (s, i, t):
        return None
    return abs(s + i - t) <= Decimal("0.05")


def _norm(text):
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _descripcion(results, items_ocr, meta, issues, avisos):
    """La descripción sale de las líneas de detalle: se compara el texto entre motores (con tolerancia a
    pequeñas diferencias de lectura) para saber cuántos motores independientes coinciden."""
    texts = {}
    for eid, r in results.items():
        t = _norm(" ".join((i.get("descripcion") or "") for i in r.get("items") or []))
        if t:
            texts[eid] = t
    if not texts and not any((i.get("descripcion") or "").strip() for i in items_ocr):
        return None, ["no se encontró descripción"]
    groups = []
    for eid, t in texts.items():
        for g in groups:
            if difflib.SequenceMatcher(None, g["t"], t).ratio() >= 0.92:
                g["e"].append(eid)
                break
        else:
            groups.append({"t": t, "e": [eid]})
    why = []
    if groups:
        groups.sort(key=lambda g: len(_fam(g["e"], meta)), reverse=True)
        top = groups[0]
        fams = _fam(top["e"], meta)
        share = len(fams) / max(1, len(_fam(texts, meta)))
        a = _acuerdo(share, fams)
        r = 0.80 + 0.20 * max(meta.get(e, {}).get("prior", 0.5) for e in top["e"])
        if len(fams) == 1:
            why.append("solo una familia de motores leyó la descripción")
        if len(groups) > 1:
            why.append("los motores leen textos distintos")
    else:
        a, r = 0.5, 0.9
        why.append("descripción sin respaldo de motores")
    v = 1.0
    if avisos:
        v *= 0.8
        why.append("palabras posiblemente cortadas")
    if any("ítems no cuadra" in i for i in issues):
        v *= 0.75
        why.append("las líneas no suman el subtotal")
    return a * r * v, why


def _acuerdo_texto(f, v, results, meta, stats):
    """Nombres y direcciones: dos lecturas casi iguales («SAC» / «S.A.C.») cuentan como acuerdo.
    Devuelve (parte del peso que respalda el valor, familias que lo respaldan)."""
    reps = {}  # una lectura por familia: la del motor con más peso
    for eid, r in results.items():
        t = _norm((r.get("fields") or {}).get(f))
        if not t:
            continue
        fam = meta.get(eid, {}).get("family", eid)
        w = engine_weight(eid, f, meta.get(eid, {}).get("prior", 0.5), stats)
        if fam not in reps or w > reps[fam][1]:
            reps[fam] = (t, w)
    win = _norm(v["value"])
    same = {fam for fam, (t, _) in reps.items() if difflib.SequenceMatcher(None, t, win).ratio() >= 0.90}
    total = sum(w for _, w in reps.values())
    return (sum(reps[x][1] for x in same) / total if total else 0.0), same


def _campo(f, v, meta, stats, values, issues, avisos, cuadra, results=None):
    """Devuelve (p, motivos). v es el resultado de la votación para el campo."""
    if v is None or v.get("value") in (None, ""):
        return None, ["sin dato"], None
    why = []
    if v["level"] == "xml":
        a = 1.0
    else:
        fams = _fam(v.get("support") or [], meta)
        share = v.get("score") or 0
        if results and f in ("emisor", "receptor", "direccion_emisor"):
            share2, fams2 = _acuerdo_texto(f, v, results, meta, stats)
            if share2 > share or len(fams2) > len(fams):
                share, fams = max(share, share2), fams2 if len(fams2) >= len(fams) else fams
        a = _acuerdo(share, fams)
        if len(fams) <= 1 and v["level"] != "memoria":
            why.append("lo leyó una sola familia de motores")
        if v["level"] in ("conflicto", "no_cuadra"):
            why.append("los motores no coinciden")
        if v["level"] in ("aritmetica", "memoria"):
            a = max(a, 0.85)
    best = max([engine_weight(e, f, meta.get(e, {}).get("prior", 0.5), stats) for e in v.get("support") or []] or [0.5])
    r = 0.80 + 0.20 * best
    val = v["value"]
    x = 1.0
    if f.startswith("ruc") and not valid_ruc(compare_key(f, val)):
        x *= 0.3
        why.append("el dígito verificador del RUC no es válido")
    if f == "numero" and not NUMERO.match(str(val).upper()):
        x *= 0.5
        why.append("el formato serie-número no es el esperado")
    if f == "fecha_emision":
        try:
            d = dt.date.fromisoformat(str(val))
            if d > dt.date.today() + dt.timedelta(days=1) or d < dt.date.today() - dt.timedelta(days=3650):
                raise ValueError
        except ValueError:
            x *= 0.4
            why.append("fecha fuera de lo plausible")
    if f == "moneda" and str(val).upper() not in ("PEN", "USD", "EUR"):
        x *= 0.6
        why.append("moneda no reconocida")
    if f in ("subtotal", "igv", "total"):
        if not parse_amount(val) or Decimal(val) <= 0 and f != "igv":
            x *= 0.3
            why.append("monto no válido")
        if cuadra is False:
            x *= 0.55
            why.append("subtotal + IGV no cuadra con el total")
        elif cuadra:
            a = min(1.0, a + 0.10)  # el cuadre aritmético es evidencia independiente
    if f == "emisor" and parece_direccion(val):
        x *= 0.2
        why.append("el emisor tiene estructura de dirección, no de nombre")
    if f in ("emisor", "direccion_emisor") and values.get("emisor") and values.get("direccion_emisor") \
            and mismo_texto(values["emisor"], values["direccion_emisor"]):
        x *= 0.3
        why.append("el emisor y su dirección dicen lo mismo")
    if f in ("emisor", "receptor", "direccion_emisor"):
        letters = sum(c.isalpha() for c in str(val))
        if len(str(val)) < 3 or letters < 0.5 * len(str(val)):
            x *= 0.5
            why.append("el texto no parece un nombre")
        if avisos.get(f):
            x *= 0.8
            why.append("palabras posiblemente cortadas")
    if f in ("ruc_emisor", "ruc_receptor") and any("mismo RUC" in i for i in issues):
        x *= 0.5
        why.append("emisor y receptor tienen el mismo RUC")
    return a * r * x, why, {"a": a, "r": r, "x": x}


def _etiqueta(meta, e):
    return meta.get(e, {}).get("label", e)


def _explica_campo(f, v, p, why, partes, meta):
    """Texto específico de este campo en esta factura (lo que se ve al pasar el mouse)."""
    nombre = NOMBRES.get(f, f)
    if p is None or not partes and not v:
        return f"{nombre}: ningún motor encontró este campo." if p is None or p == 0 else f"{nombre}: sin información."
    lineas = [f"{nombre}: {_pct(p)} ({nivel(p).capitalize()})"]
    if v and v.get("support"):
        lineas.append("Lo leyeron: " + ", ".join(_etiqueta(meta, e) for e in v["support"]) + ".")
    for alt in (v or {}).get("alternatives", [])[:3]:
        lineas.append(f"Distinto: {', '.join(_etiqueta(meta, e) for e in alt['engines'])} leyó «{alt['value']}».")
    if partes:
        lineas.append(f"Acuerdo entre motores independientes {_pct(partes['a'])} · historial de aciertos "
                      f"{_pct(partes['r'])} · validaciones {_pct(partes['x'])}.")
    lineas += ["• " + w[0].upper() + w[1:] for w in why]
    if not why and p < ALTA:
        lineas.append("• " + _razon_generica(v, meta))
    return "\n".join(lineas)


def _razon_generica(v, meta):
    alts = (v or {}).get("alternatives") or []
    if alts:
        quien = ", ".join(_etiqueta(meta, e) for a in alts[:2] for e in a["engines"])
        return f"Otro motor leyó un valor distinto ({quien}), lo que resta confianza."
    return "Pocos motores independientes respaldan este valor."


def evaluar(voted, results, items_ocr, issues, suggestions, meta, stats, tasas=None, zonas=None):
    """Confianza del OCR (sin tener en cuenta revisiones humanas)."""
    values = {k: v["value"] for k, v in voted.items()}
    cuadra = _cuadra(values)
    avisos = {}
    for s in suggestions:
        avisos[s["campo"]] = avisos.get(s["campo"], 0) + 1
    campos = {}
    for f in CAMPOS:
        partes = None
        if f == "descripcion":
            p, why = _descripcion(results, items_ocr, meta, issues, avisos.get("descripcion"))
            partes = {"a": p, "r": 1.0, "x": 1.0} if p is not None else None
        else:
            p, why, partes = _campo(f, voted.get(f), meta, stats, values, issues, avisos, cuadra, results)
        z = (zonas or {}).get(f)
        if p and z and f != "ruc_emisor" and f in voted and voted[f].get("value") not in (None, ""):
            if compare_key(f, z["valor"]) == compare_key(f, voted[f]["value"]):
                p = min(1.0, p + 0.05)       # la zona que enseñaste para este emisor dice lo mismo
            else:
                p *= 0.75
                why = list(why or []) + [f"la zona aprendida de este emisor dice «{str(z['valor'])[:40]}»"]
        t = (tasas or {}).get(f)
        if p and t and t["docs"] >= 3 and t["docs"] / t["de"] >= 0.10:
            # el revisor ya señaló que el modelo se equivoca en este campo: se hereda a las facturas que aún no revisó
            p *= 1 - 0.5 * min(t["docs"] / t["de"], 0.6)
            why = list(why or []) + [f"señalaste errores del modelo en este campo en {t['docs']} de {t['de']} facturas revisadas"]
        if p is None and (f in CLAVE_CRITICA or f in CLAVE_BLANDA):
            p = 0.0  # un campo clave que falta es el peor caso, no un dato omitido
            why = why or ["falta"]
        campos[f] = {"p": None if p is None else round(min(p, 1.0), 3), "nivel": nivel(p), "motivos": why,
                     "razon": (_razon_generica(voted.get(f), meta)[0].lower() + _razon_generica(voted.get(f), meta)[1:]).rstrip(".")
                     if f != "descripcion" else "",
                     "explicacion": _explica_campo(f, voted.get(f), p, why, partes, meta) if f != "descripcion"
                     else _explica_desc(p, why)}
    return {"campos": campos, "global": _global(campos, issues, verificada=False)}


def _explica_desc(p, why):
    if p is None:
        return "Descripción: no se encontró ninguna línea de detalle."
    lineas = [f"Descripción: {_pct(p)} ({nivel(p).capitalize()})"] + ["• " + w[0].upper() + w[1:] for w in why]
    if not why and p < ALTA:
        lineas.append("• Pocos motores independientes respaldan el texto.")
    return "\n".join(lineas)


def _global(campos, issues, verificada):
    if verificada:
        return {"p": 1.0, "nivel": "verificada", "motivos": ["revisada por una persona"], "campo_mas_debil": None,
                "explicacion": "Revisada por una persona: esta versión es la final."}
    num = den = 0.0
    for f, c in campos.items():
        if c["p"] is None:
            continue
        w = PESOS.get(f, 0.5)
        num += w * math.log(max(c["p"], 0.02))
        den += w
    g = math.exp(num / den) if den else 0.0
    cap, weakest = 1.0, None
    for f in CLAVE_CRITICA + CLAVE_BLANDA:
        p = campos[f]["p"] if campos[f]["p"] is not None else 0.0
        margen = 0.10 if f in CLAVE_CRITICA else 0.20
        if p + margen < cap:
            cap, weakest = p + margen, f
    p = min(g, cap)
    motivos = []
    if weakest and cap < g:
        motivos.append(f"limitada por el campo clave más débil: {weakest}")
    cuadre = [i for i in issues if "no cuadra" in i or "dígito verificador" in i]
    if cuadre:
        p *= 0.9
        motivos += cuadre
    p = round(max(0.0, min(p, 1.0)), 3)
    lvl = nivel(p)
    if lvl == "alta" and (any(campos[f]["p"] is None or campos[f]["p"] < 0.75 for f in CLAVE_CRITICA)
                          or any((campos[f]["p"] or 0) < 0.60 for f in CLAVE_BLANDA) or cuadre):
        lvl = "media"  # alta exige todos los campos clave sólidos y sin alertas de cuadre
    debiles = sorted((f for f in CLAVE_CRITICA + CLAVE_BLANDA if (campos[f]["p"] or 0) < 0.75),
                     key=lambda f: campos[f]["p"] or 0)
    txt = [f"Confianza de la factura: {_pct(p)} ({lvl.capitalize()})."]
    if weakest and cap < g:
        txt.append(f"Está limitada por {NOMBRES[weakest]} ({_pct(campos[weakest]['p'] or 0)}): una factura no puede "
                   f"tener más confianza que su campo clave más débil.")
    for f in debiles[:6]:
        c = campos[f]
        motivo = "; ".join(c["motivos"]) or c.get("razon") or "pocos motores independientes lo respaldan"
        txt.append(f"• {NOMBRES[f]} {_pct(c['p'] or 0)}: {motivo}.")
    txt += [f"• {i}" for i in cuadre]
    return {"p": p, "nivel": lvl, "motivos": motivos, "campo_mas_debil": weakest, "campos_a_revisar": debiles,
            "explicacion": "\n".join(txt)}


def verificada(ocr):
    """Si una persona revisó la factura, esa versión es la final: confianza 100 % en cada campo presente."""
    campos = {f: {"p": 1.0 if c["p"] is not None else None, "nivel": "verificada" if c["p"] is not None else "sin_dato",
                  "motivos": ["revisada por una persona"] if c["p"] is not None else [],
                  "explicacion": "Confirmado en la revisión." if c["p"] is not None else ""}
              for f, c in ocr["campos"].items()}
    return {"campos": campos, "global": _global(campos, [], True)}


def calibracion(casos):
    """casos: [(p_global, acertó_todo_lo_clave)] de facturas ya revisadas.
    Muestra, por nivel, cuántas salieron sin correcciones en campos clave."""
    out = {"facturas": len(casos), "niveles": []}
    for n in ("alta", "media", "baja"):
        sel = [(p, ok) for p, ok in casos if nivel(p) == n]
        if sel:
            out["niveles"].append({"nivel": n, "facturas": len(sel),
                                   "confianza_media": round(sum(p for p, _ in sel) / len(sel), 3),
                                   "sin_correcciones": round(sum(ok for _, ok in sel) / len(sel), 3)})
    out["error_calibracion"] = round(sum(abs(x["confianza_media"] - x["sin_correcciones"]) * x["facturas"]
                                         for x in out["niveles"]) / len(casos), 3) if casos else None
    out["orientativo"] = len(casos) < 20
    return out
