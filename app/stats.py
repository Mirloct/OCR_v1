"""Estadísticas del lote para la hoja «Resumen» del Excel y la pestaña «Resumen» de la web.

Reglas que evitan números engañosos:
- Una factura repetida en dos archivos (mismo RUC emisor + serie-número) cuenta una sola vez.
- Soles y dólares nunca se suman entre sí: cada moneda va en su propia columna.
- Solo se suma lo que se pudo leer; las facturas sin total o sin fecha se informan aparte.
"""
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation

ESTADOS = ("Revisada", "Por revisar", "No se pudo leer", "Sin leer")
NIVELES = {"xml": "XML (exacto)", "consenso": "Motores de acuerdo", "mayoria": "Mayoría de motores",
           "aritmetica": "Elegido por cuadre", "memoria": "Validado antes (mismo RUC)", "unico": "Un solo motor",
           "conflicto": "Conflicto: revisar", "no_cuadra": "No cuadra: revisar", "sin_dato": "Sin dato"}
CRITICOS = ("numero", "ruc_emisor", "ruc_receptor", "fecha_emision", "moneda", "total")


def estado(doc):
    if doc["error"]:
        return "No se pudo leer"
    if doc["validation"]:
        return "Revisada"
    if doc["results"]:
        return "Por revisar"
    return "No se pudo leer" if doc["errors"] else "Sin leer"


def final(doc):
    if doc["validation"]:
        return doc["validation"]["truth"]
    return {k: v["value"] for k, v in doc["ensemble"].items()}


def money(v):
    try:
        d = Decimal(str(v)) if v not in (None, "") else None
        return d if d is not None and d.is_finite() else None
    except InvalidOperation:
        return None


def repetidas(docs):
    """{sha: [archivos con la misma factura]} y conjunto de shas que son copias (no la primera)."""
    groups = defaultdict(list)
    for d in docs:
        f = final(d)
        if f.get("ruc_emisor") and f.get("numero"):
            groups[(f["ruc_emisor"], f["numero"])].append(d)
    with_, copies = {}, set()
    for g in groups.values():
        if len(g) > 1:
            for d in g:
                with_[d["sha"]] = [o["name"] for o in g if o is not d]
            copies.update(d["sha"] for d in g[1:])
    return with_, copies


def compute(docs, top=10):
    with_, copies = repetidas(docs)
    unicas = [d for d in docs if d["sha"] not in copies]
    out = {"documentos": len(docs), "facturas_unicas": len(unicas), "copias_excluidas": len(copies),
           "estado": {e: 0 for e in ESTADOS}}
    for d in unicas:
        out["estado"][estado(d)] += 1

    cur = defaultdict(lambda: {"facturas": 0, "subtotal": Decimal(0), "igv": Decimal(0), "total": Decimal(0)})
    months = defaultdict(lambda: defaultdict(Decimal))
    emisores = defaultdict(lambda: {"emisor": None, "facturas": 0, "totales": defaultdict(Decimal)})
    sin_total = sin_fecha = 0
    for d in unicas:
        if d["error"] or not d["results"]:
            continue
        f = final(d)
        m, total = f.get("moneda") or "SIN MONEDA", money(f.get("total"))
        if total is None:
            sin_total += 1
            continue
        c = cur[m]
        c["facturas"] += 1
        c["total"] += total
        c["subtotal"] += money(f.get("subtotal")) or 0
        c["igv"] += money(f.get("igv")) or 0
        if f.get("fecha_emision"):
            months[f["fecha_emision"][:7]][m] += total
        else:
            sin_fecha += 1
        e = emisores[f.get("ruc_emisor") or f.get("emisor") or "SIN EMISOR"]
        e["emisor"] = e["emisor"] or f.get("emisor")
        e["facturas"] += 1
        e["totales"][m] += total
    out["sin_total"], out["sin_fecha"] = sin_total, sin_fecha
    out["monedas"] = [{"moneda": m, **{k: (str(v) if isinstance(v, Decimal) else v) for k, v in c.items()}}
                      for m, c in sorted(cur.items(), key=lambda kv: -kv[1]["facturas"])]
    monedas = [x["moneda"] for x in out["monedas"]][:3]
    out["monedas_graf"] = monedas
    meses = sorted(months)
    out["por_mes"] = {"meses": meses, "valores": {m: [float(months[x].get(m, 0)) for x in meses] for m in monedas}}
    principal = monedas[0] if monedas else None
    ranking = sorted(emisores.items(), key=lambda kv: -kv[1]["totales"].get(principal, Decimal(0)))[:top]
    out["top_emisores"] = [{"ruc": k, "emisor": v["emisor"], "facturas": v["facturas"],
                            "totales": {m: float(v["totales"].get(m, 0)) for m in monedas}} for k, v in ranking]
    levels = Counter()
    for d in unicas:
        for k in CRITICOS:
            if k in d["ensemble"]:
                levels[d["ensemble"][k]["level"]] += 1
    niveles = Counter()
    for d in unicas:
        g = (d.get("confidence") or {}).get("global")
        if g:
            niveles[g["nivel"]] += 1
    leidas = sum(niveles.values())
    # «alta» incluye las verificadas por una persona; se informan aparte para no confundir OCR con revisión
    out["confianza"] = {"leidas": leidas, "alta": niveles["alta"], "media": niveles["media"], "baja": niveles["baja"],
                        "verificada": niveles["verificada"],
                        "alta_pct": round(100 * niveles["alta"] / leidas, 1) if leidas else 0.0}
    out["lectura"] = [{"nivel": NIVELES.get(k, k), "campos": levels[k]} for k in NIVELES if levels[k]]
    return out
