"""Comité de expertos: votación ponderada por campo, aprendizaje desde el feedback y champion."""
import math
import statistics
from decimal import Decimal
from itertools import product

from .extract import CRITICAL, FIELDS, compare_key, mismo_texto, parece_direccion, valid_ruc

MIN_DOCS_CHAMPION = 20


def engine_weight(engine_id, field, prior, stats):
    """Media Beta: el prior vale 4 observaciones; el feedback del usuario lo va reemplazando."""
    s = stats.get(engine_id, {}).get("by_field", {}).get(field, {})
    return (s.get("ok", 0) + 4 * prior) / (s.get("n", 0) + 4)


def vote(results, registry_meta, stats):
    """results: {engine_id: result}. Devuelve {field: {...}}.

    Motores de la misma familia comparten errores, así que una familia aporta un solo voto
    (el de su miembro con más peso) por cada valor.
    """
    out = {}
    for field in FIELDS:
        groups = {}
        for eid, res in results.items():
            raw = res["fields"].get(field)
            key = compare_key(field, raw)
            if key is None:
                continue
            meta = registry_meta.get(eid, {"family": eid, "prior": 0.5})
            w = engine_weight(eid, field, meta["prior"], stats)
            if field.startswith("ruc") and not valid_ruc(key):
                w *= 0.2
            if field in ("emisor", "receptor") and parece_direccion(raw):
                w *= 0.1   # un nombre no puede tener estructura de dirección, diga lo que diga el modelo
            g = groups.setdefault(key, {"value": raw, "families": {}, "engines": [], "best": 0})
            g["engines"].append(eid)
            g["families"][meta["family"]] = max(w, g["families"].get(meta["family"], 0))
            if w > g["best"]:
                g["best"], g["value"] = w, raw
        ranked = sorted(groups.values(), key=lambda g: (sum(g["families"].values()), g["best"]), reverse=True)
        voters = {registry_meta.get(e, {}).get("family", e) for e in results}
        if not ranked:
            out[field] = {"value": None, "level": "sin_dato", "support": [], "score": 0, "alternatives": []}
            continue
        top = ranked[0]
        total = sum(sum(g["families"].values()) for g in ranked)
        score = sum(top["families"].values()) / total
        if "xml" in top["families"]:
            level = "xml"
        elif len(top["families"]) >= 2 and len(ranked) == 1:
            level = "consenso"
        elif len(top["families"]) >= 2 and score >= 0.6:
            level = "mayoria"
        elif len(ranked) > 1:
            level = "conflicto"
        else:
            level = "unico"
        if "xml" in {f for g in ranked for f in g["families"]}:  # el XML es la fuente legal
            top = next(g for g in ranked if "xml" in g["families"])
            level, score = "xml", 1.0
        out[field] = {"value": top["value"], "level": level, "support": top["engines"], "score": round(score, 3),
                      "voters": len(voters),
                      "alternatives": [{"value": g["value"], "engines": g["engines"]}
                                       for g in ranked if g is not top]}
    _reconcile(out)
    _sentido(out)
    return out


def _promover(out, k, alt):
    out[k]["alternatives"] = [a for a in out[k]["alternatives"] if a is not alt] + [{"value": out[k]["value"], "engines": out[k]["support"]}]
    out[k].update(value=alt["value"], support=alt["engines"], level="sentido")


def _sentido(out):
    """El emisor es un nombre y la dirección del emisor es otra cosa: si el valor elegido no tiene sentido, se busca entre las
    lecturas de los motores una que sí lo tenga; si no existe, queda marcado en conflicto para que lo revises."""
    em, dr = out.get("emisor"), out.get("direccion_emisor")
    if not em or em["value"] is None or em["level"] == "xml":
        return
    mal = lambda v: parece_direccion(v) or (dr and dr["value"] and mismo_texto(v, dr["value"]))
    if mal(em["value"]):
        alt = next((a for a in em["alternatives"] if not mal(a["value"])), None)
        if alt:
            _promover(out, "emisor", alt)
        else:
            em["level"] = "conflicto"
            em["sentido"] = "parece una dirección o repite la dirección del emisor"
    if dr and dr["value"] and dr["level"] != "xml" and mismo_texto(em["value"], dr["value"]):
        alt = next((a for a in dr["alternatives"] if not mismo_texto(em["value"], a["value"])), None)
        if alt:
            _promover(out, "direccion_emisor", alt)
        else:
            dr["level"] = "conflicto"
            dr["sentido"] = "repite el nombre del emisor"


def _reconcile(out):
    """Si subtotal+IGV≠total, busca la combinación de candidatos que sí cuadra."""
    keys = ("subtotal", "igv", "total")
    if any(out[k]["value"] is None for k in keys) or any(out[k]["level"] == "xml" for k in keys):
        return
    cands = [[out[k]["value"]] + [a["value"] for a in out[k]["alternatives"]] for k in keys]
    ok = lambda c: abs(Decimal(c[0]) + Decimal(c[1]) - Decimal(c[2])) <= Decimal("0.05")
    if ok([c[0] for c in cands]):
        return
    for combo in product(*cands):
        if ok(combo):
            for k, v in zip(keys, combo):
                if v != out[k]["value"]:
                    alt = next(a for a in out[k]["alternatives"] if a["value"] == v)
                    out[k]["alternatives"] = [a for a in out[k]["alternatives"] if a is not alt] + [
                        {"value": out[k]["value"], "engines": out[k]["support"]}]
                    out[k].update(value=v, support=alt["engines"], level="aritmetica")
            return
    for k in keys:
        if out[k]["level"] in ("consenso", "mayoria", "unico"):
            out[k]["level"] = "no_cuadra"


def wilson_low(ok, n, z=1.96):
    if not n:
        return 0.0
    p = ok / n
    return (p + z * z / (2 * n) - z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / (1 + z * z / n)


def _blank():
    return {"docs": 0, "n": 0, "ok": 0, "wrong": 0, "missed": 0, "crit_n": 0, "crit_ok": 0,
            "doc_exact": 0, "seconds": [], "by_field": {}, "picked": 0}


def _add(s, field, truth, pred):
    """truth/pred son claves normalizadas; None = no existe / no emitido."""
    if truth is None and pred is None:
        return True            # ausencia correcta: no suma para no inflar la exactitud
    ok = truth == pred
    bf = s["by_field"].setdefault(field, {"n": 0, "ok": 0})
    s["n"] += 1
    bf["n"] += 1
    s["ok"] += ok
    bf["ok"] += ok
    if not ok:
        s["missed" if pred is None else "wrong"] += 1
    if field in CRITICAL:
        s["crit_n"] += 1
        s["crit_ok"] += ok
    return ok


def leaderboard(validated):
    """validated: [{truth, results:{eid:result}, ensemble_at_review, chosen}]"""
    stats = {}
    for doc in validated:
        rows = {eid: (r["fields"], r.get("seconds")) for eid, r in doc["results"].items()}
        if doc.get("ensemble_at_review"):  # predicción del comité ANTES de conocer la corrección
            rows["comite"] = (doc["ensemble_at_review"], None)
        for eid, (fields, secs) in rows.items():
            s = stats.setdefault(eid, _blank())
            s["docs"] += 1
            if secs is not None:
                s["seconds"].append(secs)
            exact = True
            for field, truth in doc["truth"].items():
                exact &= bool(_add(s, field, compare_key(field, truth), compare_key(field, fields.get(field))))
            s["doc_exact"] += exact
        for eid in doc.get("chosen", {}).values():
            if eid in stats:
                stats[eid]["picked"] += 1
    table = []
    for eid, s in stats.items():
        secs = s.pop("seconds")
        table.append({"engine": eid, **{k: v for k, v in s.items() if k != "by_field"},
                      "accuracy": s["ok"] / s["n"] if s["n"] else None,
                      "accuracy_low": wilson_low(s["ok"], s["n"]),
                      "critical_accuracy": s["crit_ok"] / s["crit_n"] if s["crit_n"] else None,
                      "critical_low": wilson_low(s["crit_ok"], s["crit_n"]),
                      "median_seconds": round(statistics.median(secs), 2) if secs else None})
    table.sort(key=lambda r: (r["critical_low"], r["accuracy_low"], -(r["median_seconds"] or 0)), reverse=True)
    return stats, table


def champion(table, total_docs):
    """Champion: mejor límite inferior en campos críticos entre motores con cobertura comparable."""
    # XML solo ve XML; no compite contra OCR
    pool = [r for r in table if r["engine"] not in ("comite", "xml_ubl", "tabla")]
    if not pool:
        return {"engine": None, "status": "sin_datos", "message": "Valida facturas para elegir un modelo."}
    most = max(r["docs"] for r in pool)
    eligible = [r for r in pool if r["docs"] >= 0.8 * most]
    best = eligible[0]
    rivals = [r for r in eligible[1:] if r["critical_accuracy"] is not None
              and r["critical_accuracy"] >= best["critical_low"]]
    if best["docs"] < MIN_DOCS_CHAMPION:
        status, msg = "provisional", (f"Provisional: {best['docs']} documentos validados; "
                                      f"se necesitan al menos {MIN_DOCS_CHAMPION}.")
    elif len(eligible) < 2:
        status, msg = "sin_comparacion", "Solo un motor tiene cobertura suficiente: activa un challenger y reprocesa."
    elif rivals:
        status, msg = "empate", "Sin diferencia concluyente: los intervalos se solapan; valida más documentos."
    else:
        status, msg = "champion", "Ventaja consistente en campos críticos sobre los documentos validados."
    return {"engine": best["engine"], "status": status, "message": msg, "validated_docs": total_docs}


def best_per_field(stats):
    out = {}
    for field in FIELDS:
        scored = [(wilson_low(s["by_field"][field]["ok"], s["by_field"][field]["n"]), eid,
                   s["by_field"][field]) for eid, s in stats.items()
                  if eid not in ("comite", "xml_ubl", "tabla") and field in s["by_field"]]
        if scored:
            top = max(t[0] for t in scored)
            tied = [t for t in scored if t[0] == top]
            out[field] = {"engine": tied[0][1], "tied": [t[1] for t in tied], "ok": tied[0][2]["ok"], "n": tied[0][2]["n"]}
    return out
