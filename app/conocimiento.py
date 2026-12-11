"""Conocimiento portátil y registro de correcciones.

Lo que el revisor enseña vive en tres lugares: sus validaciones (con TODAS sus correcciones), las reglas y
plantillas que de ahí salen, y el vocabulario confirmado. Este módulo:
  · convierte cada revisión en eventos de corrección estructurados (qué dijo el OCR, qué lo corrigió, cómo);
  · empaqueta todo en un .zip portátil (exportar) y lo reincorpora en otra carpeta o instalación (importar),
    probando que las reglas importadas no empeoren lo que ya se validó aquí.
Un paquete no contiene imágenes ni archivos originales: solo valores, textos y reglas."""
import difflib
import hashlib
import io
import json
import re
import time
import zipfile

from . import extract

FORMATO = 1
ARCHIVOS = {"manifiesto.json", "reglas.json", "reglas_historial.jsonl", "plantillas.json",
            "validaciones.jsonl", "vocabulario.json", "correcciones.jsonl"}
MAX_ARCHIVO = 120 * 1024 * 1024
MAX_TOTAL = 300 * 1024 * 1024
CAMPOS_TEXTO = ("emisor", "receptor", "direccion_emisor")


# ---------------------------------------------------------------- correcciones de una revisión
def _palabras(texto):
    return re.findall(r"\S+", texto or "")


def pares_de_palabras(antes, despues):
    """Palabras que el revisor cambió por otra parecida: [(antes, despues)]. Solo cambios 1 a 1."""
    a, b = _palabras(antes), _palabras(despues)
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "replace" and i2 - i1 == j2 - j1:
            for x, y in zip(a[i1:i2], b[j1:j2]):
                x, y = x.strip(".,;:()"), y.strip(".,;:()")
                if x and y and x != y and difflib.SequenceMatcher(None, x.lower(), y.lower()).ratio() >= 0.5:
                    out.append((x, y))
    return out


def _alinear(ocr, final):
    """Empareja líneas del OCR con las del revisor: por parecido de descripción, luego por mismo importe o valor
    unitario y, si sobran igual cantidad de cada lado, por orden. Devuelve [(i_ocr|None, j_final|None)]."""
    if len(ocr) == len(final):
        return [(i, i) for i in range(len(ocr))]
    par, usadas, j0 = {}, set(), 0
    for i, o in enumerate(ocr):
        mejor = None
        for j in range(j0, len(final)):
            r = difflib.SequenceMatcher(None, (o.get("descripcion") or "").lower(), (final[j].get("descripcion") or "").lower()).ratio()
            if r >= 0.6 and (mejor is None or r > mejor[0]):
                mejor = (r, j)
        if mejor:
            par[i] = mejor[1]; usadas.add(mejor[1]); j0 = mejor[1] + 1
    for i, o in enumerate(ocr):
        if i in par:
            continue
        for j, f in enumerate(final):
            if j not in usadas and any(o.get(c) and o.get(c) == f.get(c) for c in ("importe", "valor_unitario")):
                par[i] = j; usadas.add(j); break
    libres_o = [i for i in range(len(ocr)) if i not in par]
    libres_f = [j for j in range(len(final)) if j not in usadas]
    if libres_o and len(libres_o) == len(libres_f):
        par.update(zip(libres_o, libres_f)); usadas.update(libres_f)
    out = [(i, par.get(i)) for i in range(len(ocr))] + [(None, j) for j in range(len(final)) if j not in usadas]
    return out


def correcciones(doc, truth, items, chosen, regions, sugerencias, segundos=None):
    """Registro estructurado de lo que hizo el revisor frente a lo que propuso el OCR / el comité.
    Cada evento: {tipo, campo|linea, accion, antes, despues, ...}. Es la «verdad de campo» para reentrenar."""
    ev = []
    ens = doc.get("ensemble") or {}
    resultados = doc.get("results") or {}
    for k, final in truth.items():
        info = ens.get(k) or {}
        propuesto = info.get("value")
        motores = {e: r["fields"].get(k) for e, r in resultados.items() if r["fields"].get(k) is not None}
        igual = extract.compare_key(k, final) == extract.compare_key(k, propuesto)
        if k in (regions or {}):
            origen = "zona"
        elif chosen.get(k):
            origen = "motor:" + chosen[k]
        else:
            origen = "aceptado" if igual else "escrito"
        if final is None and propuesto is not None:
            accion = "vaciado"
        elif propuesto is None and final is not None:
            accion = "completado"
        elif igual:
            accion = "confirmado"
        else:
            accion = "corregido"
        e = {"tipo": "campo", "campo": k, "accion": accion, "origen": origen, "antes": propuesto, "despues": final,
             "nivel_comite": info.get("level"), "motores": motores}
        if accion != "confirmado" or origen != "aceptado":
            ev.append(e)
        else:
            ev.append({"tipo": "campo", "campo": k, "accion": "confirmado", "origen": "aceptado", "despues": final,
                       "nivel_comite": info.get("level")})
        if k in CAMPOS_TEXTO and accion == "corregido":
            for x, y in pares_de_palabras(propuesto, final):
                ev.append({"tipo": "palabra", "campo": k, "antes": x, "despues": y})
    # líneas de detalle
    ocr_items = doc.get("items_ocr") or []
    for i, j in _alinear(ocr_items, items or []):
        if j is None:
            ev.append({"tipo": "linea", "linea": i + 1, "accion": "quitada", "antes": ocr_items[i]})
        elif i is None:
            ev.append({"tipo": "linea", "linea": j + 1, "accion": "agregada", "despues": items[j]})
        else:
            for c in ("cantidad", "unidad", "codigo", "descripcion", "valor_unitario", "importe"):
                a, b = ocr_items[i].get(c), items[j].get(c)
                if (a or None) != (b or None):
                    ev.append({"tipo": "linea", "linea": j + 1, "accion": "editada", "campo": c, "antes": a, "despues": b})
                    if c in ("descripcion", "codigo") and a and b:
                        for x, y in pares_de_palabras(a, b):
                            ev.append({"tipo": "palabra", "campo": c, "antes": x, "despues": y})
    # sugerencias de texto: ¿las aplicó o las ignoró?
    for s in sugerencias or []:
        if s["campo"] == "descripcion" and s.get("linea") is not None:
            texto = next((it.get("descripcion") or "" for (i, j) in _alinear(ocr_items, items or []) if i == s["linea"]
                          for it in [items[j]] if j is not None), None)
        else:
            texto = truth.get(s["campo"])
        if texto is None:
            continue
        aplicada = bool(s.get("sugerencia")) and s["sugerencia"] in texto and s["texto"] not in texto
        ev.append({"tipo": "sugerencia", "campo": s["campo"], "accion": "aplicada" if aplicada else "ignorada",
                   "texto": s["texto"], "sugerencia": s.get("sugerencia"), "motivo": s.get("motivo")})
    if segundos:
        ev.append({"tipo": "tiempo", "segundos": max(0, min(int(segundos), 36000))})
    return ev[:2000]


def resumen_correcciones(ev):
    n = {}
    for e in ev:
        clave = f"{e['tipo']}:{e.get('accion', '')}"
        n[clave] = n.get(clave, 0) + 1
    return n


# ---------------------------------------------------------------- vocabulario aprendido de las correcciones
def aprender_pares(validaciones):
    """validaciones: iterable de payloads. Devuelve ({mala: [buena, veces]}, {"a>b": veces}) con lo que ya corregiste."""
    cuenta, conf = {}, {}
    for v in validaciones:
        for e in v.get("correcciones") or []:
            if e.get("tipo") != "palabra":
                continue
            a, b = e["antes"], e["despues"]
            cuenta.setdefault(a, {})
            cuenta[a][b] = cuenta[a].get(b, 0) + 1
            if len(a) == len(b):
                dif = [(x, y) for x, y in zip(a, b) if x != y]
                if len(dif) == 1:
                    k = f"{dif[0][0]}>{dif[0][1]}"
                    conf[k] = conf.get(k, 0) + 1
    pares = {a: max(d.items(), key=lambda kv: kv[1]) for a, d in cuenta.items()}
    return {a: [b, n] for a, (b, n) in pares.items()}, conf


# ---------------------------------------------------------------- exportar
def _jsonl(rows):
    return ("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else "")).encode()


def build(core, con_datos=True):
    """Paquete .zip con el aprendizaje. con_datos=False: solo reglas, plantillas y vocabulario (sin valores de facturas)."""
    files = {}
    files["reglas.json"] = json.dumps(core.diag.rules(), ensure_ascii=False, indent=1).encode()
    hist = core.diag.dir / "reglas_historial.jsonl"
    files["reglas_historial.jsonl"] = hist.read_bytes() if hist.exists() else b""
    files["plantillas.json"] = json.dumps(core.diag.templates(), ensure_ascii=False, indent=1).encode()
    pares, conf = core.learned_corrections()
    files["vocabulario.json"] = json.dumps({"palabras": sorted(core.learned_words()), "codigos": sorted(core.learned_codes()),
                                            "pares": pares, "confusiones": conf}, ensure_ascii=False).encode()
    n_val = 0
    if con_datos:
        rows = []
        for (sha,) in core.q("SELECT DISTINCT sha FROM validations"):
            v = core.validation(sha)
            res = core.results_for(sha)[0]
            name = (core.q("SELECT name FROM docs WHERE sha=?", (sha,)) or [[v.get("name") or "(sin nombre)"]])[0][0]
            data = {k: x for k, x in v.items() if k not in ("ts", "reviewer")}
            rows.append({"sha": sha, "name": name, "ts": v["ts"], "reviewer": v.get("reviewer", ""), "data": data,
                         "lecturas": {e: {"fields": r.get("fields") or {}, "seconds": r.get("seconds")} for e, r in res.items()}})
        n_val = len(rows)
        files["validaciones.jsonl"] = _jsonl(rows)
        log = core.diag.dir / "correcciones.jsonl"
        files["correcciones.jsonl"] = log.read_bytes() if log.exists() else b""
    reglas = json.loads(files["reglas.json"])
    manifiesto = {"formato": FORMATO, "creado": time.strftime("%Y-%m-%d %H:%M:%S"), "con_datos": con_datos,
                  "resumen": {"validaciones": n_val, "reglas": len(reglas.get("reglas", [])),
                              "plantillas": len(json.loads(files["plantillas.json"])),
                              "palabras": len(json.loads(files["vocabulario.json"])["palabras"])},
                  "sha256": {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifiesto.json", json.dumps(manifiesto, ensure_ascii=False, indent=1))
        for k, v in files.items():
            z.writestr(k, v)
    return buf.getvalue()


def leer_manifiesto(origen):
    """origen: bytes del paquete o ruta del archivo (solo se lee el manifiesto)."""
    try:
        with zipfile.ZipFile(io.BytesIO(origen) if isinstance(origen, bytes) else origen) as z:
            return json.loads(z.read("manifiesto.json"))
    except Exception:
        return None


# ---------------------------------------------------------------- importar
def _abrir(blob):
    """Lee y VERIFICA el paquete entero antes de tocar nada. Cualquier problema = se rechaza completo."""
    try:
        z = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile:
        raise ValueError("El archivo no es un paquete de aprendizaje (.zip válido)")
    infos = z.infolist()
    if sum(i.file_size for i in infos) > MAX_TOTAL or any(i.file_size > MAX_ARCHIVO for i in infos):
        raise ValueError("El paquete es demasiado grande")
    nombres = {i.filename for i in infos}
    if not nombres <= ARCHIVOS or "manifiesto.json" not in nombres:  # nada de rutas ni archivos desconocidos
        raise ValueError("El paquete trae archivos que no corresponden")
    man = json.loads(z.read("manifiesto.json"))
    if man.get("formato") != FORMATO:
        raise ValueError(f"Formato de paquete no compatible ({man.get('formato')})")
    datos = {}
    for n in nombres - {"manifiesto.json"}:
        raw = z.read(n)
        if hashlib.sha256(raw).hexdigest() != (man.get("sha256") or {}).get(n):
            raise ValueError(f"«{n}» no coincide con su huella: el paquete está dañado o fue modificado")
        datos[n] = raw
    return man, datos


def importar(core, blob):
    """Suma el aprendizaje de un paquete al de esta carpeta. No borra nada; no pisa lo que ya validaste aquí."""
    man, d = _abrir(blob)
    rep = {"validaciones": 0, "validaciones_existentes": 0, "reglas": 0, "reglas_rechazadas": 0, "reglas_repetidas": 0,
           "plantillas": 0, "palabras": 0, "con_datos": bool(man.get("con_datos")), "creado": man.get("creado")}
    campos = set(extract.FIELDS)
    # --- validaciones (y lo que cada motor leyó, solo valores): alimentan pesos, vocabulario y calibración
    nuevas = []
    for linea in d.get("validaciones.jsonl", b"").decode("utf-8").splitlines():
        if not linea.strip():
            continue
        r = json.loads(linea)
        sha, data = str(r["sha"]), r["data"]
        if not re.fullmatch(r"[0-9a-f]{64}", sha) or not isinstance(data.get("truth"), dict):
            raise ValueError("Una validación del paquete no es válida")
        nuevas.append((sha, r))
    for sha, r in nuevas:
        if core.q("SELECT 1 FROM validations WHERE sha=?", (sha,)):
            rep["validaciones_existentes"] += 1  # lo validado aquí manda
            continue
        data = r["data"]
        payload = {"truth": {k: (None if v is None else str(v)[:500]) for k, v in data["truth"].items() if k in campos},
                   "kind": str(data.get("kind", "?"))[:20], "name": str(r.get("name", ""))[:200],
                   "ensemble_at_review": {k: v for k, v in (data.get("ensemble_at_review") or {}).items() if k in campos},
                   "note": str(data.get("note", ""))[:1000], "items": core._clean_items(data.get("items")),
                   "regions": core._clean_regions(data.get("regions")), "chosen": {k: v for k, v in (data.get("chosen") or {}).items() if k in campos},
                   "correcciones": [e for e in (data.get("correcciones") or []) if isinstance(e, dict)][:2000], "importada": True}
        core.q("INSERT INTO validations(sha, ts, reviewer, data) VALUES(?,?,?,?)",
               (sha, float(r.get("ts") or time.time()), str(r.get("reviewer", ""))[:100], json.dumps(payload, ensure_ascii=False)))
        for e, lec in (r.get("lecturas") or {}).items():
            if re.fullmatch(r"[\w\-.]{1,40}", str(e)) and isinstance(lec.get("fields"), dict):
                res = {"fields": {k: v for k, v in lec["fields"].items() if k in campos}, "seconds": lec.get("seconds"),
                       "issues": [], "items": [], "cuotas": [], "evidence": {}, "text": "", "notes": ["importado de un paquete"]}
                core.q("INSERT OR IGNORE INTO results VALUES(?,?,?,?,NULL)", (sha, e, time.time(), json.dumps(res, ensure_ascii=False)))
        rep["validaciones"] += 1
    # --- reglas: solo entran si no empeoran lo ya validado aquí
    reglas_in = json.loads(d.get("reglas.json", b"{}") or b"{}")
    validated = [(sha, v["truth"], list(core.results_for(sha)[0]), v.get("regions") or {})
                 for (sha,) in core.q("SELECT DISTINCT sha FROM validations") if (v := core.validation(sha))]
    ok, malas, repetidas = core.diag.import_rules([r for r in reglas_in.get("reglas", []) if isinstance(r, dict)], validated)
    rep["reglas"], rep["reglas_rechazadas"], rep["reglas_repetidas"] = len(ok), len(malas), repetidas
    # --- plantillas y vocabulario
    rep["plantillas"] = core.diag.merge_templates(json.loads(d.get("plantillas.json", b"{}") or b"{}"))
    rep["palabras"] = core.diag.merge_vocab(json.loads(d.get("vocabulario.json", b"{}") or b"{}"))
    # --- bitácora de correcciones: se suma sin repetir
    extra = d.get("correcciones.jsonl", b"").decode("utf-8").splitlines()
    log = core.diag.dir / "correcciones.jsonl"
    vistas = set(log.read_text(encoding="utf-8").splitlines()) if log.exists() else set()
    with core.diag.lock:
        with open(log, "a", encoding="utf-8") as fh:
            for ln in extra:
                if ln.strip() and ln not in vistas:
                    json.loads(ln)
                    fh.write(ln + "\n")
    core._words = core._codes = core._pares = (None,)
    core.diag.event("conocimiento_importado", **{k: v for k, v in rep.items() if isinstance(v, int)})
    core.refresh_report()
    return rep
