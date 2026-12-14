"""Bitácora, copias de entrada, análisis de causa raíz (RCA) y aprendizaje de reglas con control de regresión.

data/logs/app.log            eventos (sin nombres de archivo ni valores de factura)
data/copias/<sha>/           original, páginas tal como las ve el OCR, última lectura de cada motor
data/runs/<corrida>/         entorno, eventos y resultado completo de cada motor en esa corrida
data/reporte_rca.md          causas de error con las validaciones actuales
data/reglas_aprendidas.json  etiquetas aprendidas (reversibles)
"""
import io
import json
import logging
import os
import platform
import re
import shutil
import sys
import threading
import time
import traceback
import uuid
import zipfile
from collections import Counter, defaultdict
from importlib import metadata
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import __version__, extract
from .extract import FIELDS, compare_key, fold

LEARNABLE = ("fecha_emision", "fecha_vencimiento", "moneda", "forma_pago", "subtotal", "igv", "total",
             "pendiente", "detraccion")
MIN_SUPPORT = 2  # una regla debe corregir al menos 2 documentos distintos
CAUSES = {
    "motor_fallo": "El motor lanzó un error (ver events.jsonl).",
    "no_leido": "El valor correcto no está en el texto leído: calidad de imagen u OCR/modelo.",
    "confusion_caracteres": "El texto leído tiene el valor con 1 o 2 caracteres distintos: confusión de OCR.",
    "regla_no_extrajo": "El texto contiene el valor pero las reglas no lo tomaron.",
    "regla_eligio_mal": "El texto contiene el valor pero las reglas tomaron otro.",
    "inventado": "El campo no existe en el documento y el motor devolvió algo.",
    "modelo_estructuro_mal": "Un modelo de visión devolvió un valor distinto (no hay texto intermedio para separar causas).",
    "comite_eligio_mal": "Algún motor acertó, pero la votación eligió otro valor.",
}


def _read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path, obj, compact=False):
    """compact=True para archivos grandes que solo lee el programa (lecturas con miles de segmentos): sin sangrías."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, **({"separators": (",", ":")} if compact else {"indent": 1})), encoding="utf-8")
    tmp.replace(path)  # nunca se lee un archivo a medio escribir


def quality(image):
    """Métricas simples de la imagen para relacionarlas con los errores."""
    import numpy as np
    gray = image.convert("L")
    gray.thumbnail((1200, 1200))
    a = np.asarray(gray, "float32")
    lap = (a[1:-1, :-2] + a[1:-1, 2:] + a[:-2, 1:-1] + a[2:, 1:-1] - 4 * a[1:-1, 1:-1]) if min(a.shape) > 2 else a
    return {"ancho": image.width, "alto": image.height, "nitidez": round(float(lap.var()), 1),
            "brillo": round(float(a.mean()), 1), "contraste": round(float(a.std()), 1)}


class Diagnostics:
    def __init__(self, data_dir):
        self.dir = Path(data_dir)
        self.lock = threading.RLock()
        self.learn_lock = threading.RLock()  # aparte: aprender no debe frenar el registro de eventos
        self._causes = {}
        self.run_id = None
        self.log = logging.getLogger(f"factura_ocr.{uuid.uuid4().hex}")
        self.log.setLevel(logging.INFO)
        self.log.propagate = False
        self._handler = None

    # ---------- bitácora
    def event(self, kind, **data):
        line = json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "evento": kind, **data}, ensure_ascii=False)
        with self.lock:
            if self._handler is None:
                (self.dir / "logs").mkdir(parents=True, exist_ok=True)
                self._handler = RotatingFileHandler(self.dir / "logs" / "app.log", maxBytes=5_000_000,
                                                    backupCount=5, encoding="utf-8")
                self.log.addHandler(self._handler)
            self.log.info(line)
            if self.run_id:
                with open(self.dir / "runs" / self.run_id / "events.jsonl", "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")

    def close(self):
        with self.lock:
            if self._handler:
                self.log.removeHandler(self._handler)
                self._handler.close()
                self._handler = None

    @staticmethod
    def error_info(exc):
        """Tipo, mensaje y traza. 'donde' no contiene datos del documento."""
        frames = traceback.extract_tb(exc.__traceback__)
        return {"tipo": type(exc).__name__, "mensaje": str(exc)[:500],
                "donde": [f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in frames[-6:]]}

    def start_run(self, engines, config, tasks):
        with self.lock:
            self.run_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
            versions = {}
            for pkg in ("rapidocr", "onnxruntime", "pypdfium2", "easyocr", "onnxtr", "torch", "pillow", "numpy", "openpyxl"):
                try:
                    versions[pkg] = metadata.version(pkg)
                except metadata.PackageNotFoundError:
                    versions[pkg] = None
            _write_json(self.dir / "runs" / self.run_id / "run.json", {
                "corrida": self.run_id, "app": __version__, "python": sys.version, "sistema": platform.platform(),
                "paquetes": versions, "config": config, "motores": engines, "tareas": tasks,
                "reglas": self.rules()["version"]})
            self.event("corrida_inicio", corrida=self.run_id, tareas=tasks)

    def end_run(self, errors, cancelled):
        with self.lock:
            if self.run_id:
                self.event("corrida_fin", corrida=self.run_id, errores=errors, cancelada=cancelled)
                self.run_id = None

    # ---------- copias y lecturas
    def save_input(self, sha, name, data, pages=()):
        folder = self.dir / "copias" / sha
        folder.mkdir(parents=True, exist_ok=True)
        ext = re.sub(r"[^a-z0-9.]", "", Path(name).suffix.lower())[:8]
        if " · fila " in name:
            ext = ".json"
        (folder / ("original" + ext)).write_bytes(data)
        info = []
        for n, page in enumerate(pages, 1):
            if page.get("image") is not None:
                page["image"].save(folder / f"pagina_{n}.png", compress_level=1)  # rápido; el tamaño en disco importa menos
                info.append(quality(page["image"]))
        _write_json(folder / "info.json", {"nombre": name, "calidad": info})

    def save_reading(self, sha, engine, result, error=None):
        record = {"motor": engine, "resultado": result, "error": error, "corrida": self.run_id}
        main = self.dir / "copias" / sha / f"lectura_{engine}.json"
        _write_json(main, record, compact=True)
        if self.run_id:
            copy = self.dir / "runs" / self.run_id / f"{sha[:16]}_{engine}.json"
            copy.parent.mkdir(parents=True, exist_ok=True)
            try:  # la copia de la corrida es el mismo contenido: un enlace en vez de escribirlo otra vez
                copy.unlink(missing_ok=True)
                os.link(main, copy)
            except OSError:
                _write_json(copy, record, compact=True)

    def reading(self, sha, engine):
        return _read_json(self.dir / "copias" / sha / f"lectura_{engine}.json", None)

    def forget(self, sha=None, keep=(), rules=True):
        """keep: facturas validadas cuyas lecturas se conservan porque alimentan el aprendizaje."""
        with self.learn_lock, self.lock:
            if sha:
                shutil.rmtree(self.dir / "copias" / sha, ignore_errors=True)
                for p in (self.dir / "runs").glob(f"*/{sha[:16]}_*.json"):
                    p.unlink(missing_ok=True)
                return
            self.close()
            self.run_id = None
            for name in ("runs", "logs"):
                shutil.rmtree(self.dir / name, ignore_errors=True)
            for d in (self.dir / "copias").glob("*"):
                if d.name not in keep:
                    shutil.rmtree(d, ignore_errors=True)
            try:
                (self.dir / "copias").rmdir()  # solo si quedó vacía
            except OSError:
                pass
            if rules:
                (self.dir / "plantillas.json").unlink(missing_ok=True)
                (self.dir / "vocabulario_importado.json").unlink(missing_ok=True)
                for r in self.rules()["reglas"]:
                    self.rule_log("eliminada", r, motivo="reinicio del aprendizaje")
            for name in ("reporte_rca.md",) + (("reglas_aprendidas.json",) if rules else ()):
                (self.dir / name).unlink(missing_ok=True)

    # ---------- reglas aprendidas
    def rules(self):
        return _read_json(self.dir / "reglas_aprendidas.json", {"version": 0, "reglas": [], "descartadas": []})

    # ---------- plantillas por emisor: dónde está cada campo en la factura de ese RUC (según las zonas que marcaste)
    def templates(self):
        return _read_json(self.dir / "plantillas.json", {})

    def set_template(self, ruc, regions):
        if not ruc or not regions:
            return
        with self.lock:
            tpl = self.templates()
            mine = tpl.setdefault(ruc, {})
            for field, r in regions.items():
                n = mine.get(field, {}).get("n", 0) + 1
                mine[field] = {"p": r["p"], "box": r["box"], "n": n, "fecha": time.strftime("%Y-%m-%d %H:%M")}
            _write_json(self.dir / "plantillas.json", tpl)
        self.event("plantilla_actualizada", ruc=ruc, campos=sorted(regions))

    def merge_templates(self, otras):
        """Suma plantillas de otro paquete: por emisor y campo gana la que se confirmó más veces."""
        n = 0
        with self.lock:
            tpl = self.templates()
            for ruc, campos in (otras or {}).items():
                if not (isinstance(ruc, str) and re.fullmatch(r"\d{11}", ruc) and isinstance(campos, dict)):
                    continue
                for field, t in campos.items():
                    try:
                        new = {"p": int(t["p"]), "box": [round(min(1.0, max(0.0, float(v))), 4) for v in t["box"]],
                               "n": max(1, int(t.get("n", 1))), "fecha": str(t.get("fecha", ""))[:20]}
                    except (KeyError, TypeError, ValueError):
                        continue
                    if (field in extract.FIELDS or field == "detalle") and new["p"] >= 1 and len(new["box"]) == 4 and new["box"][0] < new["box"][2] and new["box"][1] < new["box"][3]:
                        mine = tpl.setdefault(ruc, {})
                        if field not in mine or new["n"] > mine[field]["n"]:
                            mine[field] = new
                            n += 1
            _write_json(self.dir / "plantillas.json", tpl)
        return n

    # ---------- vocabulario que viene de un paquete (palabras, códigos y correcciones de texto sin las facturas)
    def vocab_importado(self):
        return _read_json(self.dir / "vocabulario_importado.json", {"palabras": [], "codigos": [], "pares": {}, "confusiones": {}})

    def merge_vocab(self, v):
        if not isinstance(v, dict):
            return 0
        with self.lock:
            cur = self.vocab_importado()
            pal = set(cur["palabras"]) | {str(w)[:60] for w in (v.get("palabras") or [])[:200000] if isinstance(w, str)}
            cod = set(cur["codigos"]) | {str(c)[:40] for c in (v.get("codigos") or [])[:50000] if isinstance(c, str)}
            pares = dict(cur["pares"])
            for a, b in list((v.get("pares") or {}).items())[:100000]:
                if isinstance(b, list) and len(b) == 2 and isinstance(b[0], str) and isinstance(b[1], int) and (a not in pares or b[1] > pares[a][1]):
                    pares[str(a)[:60]] = [b[0][:60], b[1]]
            conf = dict(cur["confusiones"])
            for k, n in (v.get("confusiones") or {}).items():
                if isinstance(n, int) and re.fullmatch(r".>.", str(k)):
                    conf[k] = max(conf.get(k, 0), n)
            _write_json(self.dir / "vocabulario_importado.json", {"palabras": sorted(pal), "codigos": sorted(cod), "pares": pares, "confusiones": conf})
        return len(pal) - len(cur["palabras"])

    def log_correcciones(self, sha, name, reviewer, eventos):
        """Bitácora permanente (solo se agrega): cada revisión con lo que dijo el OCR y lo que corrigió la persona."""
        line = json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "sha": sha, "archivo": name, "revisor": reviewer, "eventos": eventos}, ensure_ascii=False)
        with self.lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            with open(self.dir / "correcciones.jsonl", "a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def _corpus(self, validated):
        corpus = []
        for sha, truth, engine_ids, *resto in validated:
            for eid in engine_ids:
                segs = (((self.reading(sha, eid) or {}).get("resultado")) or {}).get("segments")
                if segs:
                    corpus.append((sha, eid, truth, segs, (resto[0] if resto else {}) or {}))
        return corpus

    def import_rules(self, candidatas, validated):
        """Reglas de otro paquete: entran solo si ninguna factura ya validada aquí empeora. Sin facturas con las que
        probarlas (instalación nueva) entran marcadas «sin_probar». Devuelve (aceptadas, rechazadas, repetidas)."""
        with self.learn_lock:
            rules = self.rules()
            known = {(r["campo"], r["patron"]) for r in rules["reglas"]} | {tuple(x) for x in rules["descartadas"]}
            corpus = self._corpus(validated)
            parse = lambda segs, extra: extract.parse_fields(segs, extra)[0]
            hits = lambda out, truth: {k for k in truth if compare_key(k, out.get(k)) == compare_key(k, truth[k])}
            extra = self.extra_patterns(rules)
            base = [hits(parse(c[3], extra), c[2]) for c in corpus]
            ok, malas, repetidas = [], [], 0
            for r in candidatas:
                campo, patron = str(r.get("campo", "")), str(r.get("patron", ""))
                if campo not in LEARNABLE or not patron or len(patron) > 200:
                    malas.append(r); continue
                try:
                    re.compile(patron)
                except re.error:
                    malas.append(r); continue
                if (campo, patron) in known:
                    repetidas += 1; continue
                trial = {**extra, campo: extra.get(campo, []) + [patron]}
                after = [hits(parse(c[3], trial), c[2]) for c in corpus]
                if any(b - a for b, a in zip(base, after)):
                    malas.append(r); self.rule_log("rechazada", r, motivo="importada: empeora facturas ya validadas"); continue
                nueva = {"campo": campo, "patron": patron, "etiqueta": str(r.get("etiqueta", ""))[:80],
                         "documentos_corregidos": int(r.get("documentos_corregidos") or 0), "activa": r.get("activa", True) is not False,
                         "fecha": time.strftime("%Y-%m-%d %H:%M"), "origen": "importada", **({} if corpus else {"sin_probar": True})}
                rules["reglas"].append(nueva); ok.append(nueva); known.add((campo, patron))
                self.rule_log("importada", nueva)
                extra, base = trial, after
            if ok:
                rules["version"] += 1
                _write_json(self.dir / "reglas_aprendidas.json", rules)
            return ok, malas, repetidas

    def extra_patterns(self, rules=None):
        out = defaultdict(list)
        for r in (rules or self.rules())["reglas"]:
            if r.get("activa", True):  # una regla desactivada se conserva pero no se aplica
                out[r["campo"]].append(r["patron"])
        return dict(out)

    # ---------- historial de reglas: solo se agrega, nunca se borra (ni al limpiar ni al reiniciar)
    def rule_log(self, action, rule, **extra):
        line = json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "accion": action, "campo": rule.get("campo"),
                           "patron": rule.get("patron"), "etiqueta": rule.get("etiqueta"),
                           "documentos_corregidos": rule.get("documentos_corregidos"), **extra}, ensure_ascii=False)
        with self.lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            with open(self.dir / "reglas_historial.jsonl", "a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def rule_history(self, limit=300):
        path = self.dir / "reglas_historial.jsonl"
        if not path.exists():
            return []
        out = []
        for line in path.read_text(encoding="utf-8").splitlines()[-limit:]:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out[::-1]

    def set_rule_active(self, pattern, field, active, reason=""):
        with self.learn_lock:
            rules = self.rules()
            for r in rules["reglas"]:
                if (r["patron"], r["campo"]) == (pattern, field) and r.get("activa", True) != bool(active):
                    r["activa"] = bool(active)
                    rules["version"] += 1
                    _write_json(self.dir / "reglas_aprendidas.json", rules)
                    self.rule_log("activada" if active else "desactivada", r, motivo=reason[:300])
                    self.event("regla_activada" if active else "regla_desactivada", campo=field)
                    return True
        return False

    def forget_rule(self, pattern, field, reason=""):
        with self.learn_lock:
            rules = self.rules()
            keep = [r for r in rules["reglas"] if (r["patron"], r["campo"]) != (pattern, field)]
            if len(keep) == len(rules["reglas"]):
                return
            gone = next(r for r in rules["reglas"] if (r["patron"], r["campo"]) == (pattern, field))
            rules.update(reglas=keep, version=rules["version"] + 1)
            rules["descartadas"].append([field, pattern])
            _write_json(self.dir / "reglas_aprendidas.json", rules)
            self.rule_log("eliminada", gone, motivo=reason[:300])
            self.event("regla_descartada", campo=field)

    def learn(self, validated):
        """validated: [(sha, truth, [motores])]. Propone etiquetas y acepta solo sin regresiones."""
        with self.learn_lock:
            corpus = []
            for sha, truth, engine_ids, *resto in validated:
                regions = resto[0] if resto else {}
                for eid in engine_ids:
                    rec = self.reading(sha, eid)
                    segs = ((rec or {}).get("resultado") or {}).get("segments")
                    if segs:
                        corpus.append((sha, eid, truth, segs, regions or {}))
            rules = self.rules()
            known = {(r["campo"], r["patron"]) for r in rules["reglas"]} | {tuple(x) for x in rules["descartadas"]}
            parse = lambda segs, extra: extract.parse_fields(segs, extra)[0]
            hits = lambda out, truth: {k for k in truth if compare_key(k, out.get(k)) == compare_key(k, truth[k])}
            added = []
            extra = self.extra_patterns(rules)
            base = [hits(parse(c[3], extra), c[2]) for c in corpus]
            candidates = Counter()
            for i, (sha, eid, truth, segs, regions) in enumerate(corpus):
                wrong = [k for k in LEARNABLE if truth.get(k) and k not in base[i]]
                if not wrong:
                    continue
                for field in wrong:  # la zona que marcaste dice dónde estaba la respuesta: su etiqueta es la mejor pista
                    if regions.get(field):
                        label = _label_near(segs, regions[field])
                        if label:
                            candidates[(field, label)] += 2
                for row in extract.group_rows(segs):
                    for field in wrong:
                        label = _label_before(row, field, truth[field])
                        if label:
                            candidates[(field, label)] += 1
            for (field, label), _ in candidates.most_common(40):
                pattern = r"\s*".join(re.escape(w) for w in label.split())
                if (field, pattern) in known:
                    continue
                trial = {**extra, field: extra.get(field, []) + [pattern]}
                after = [hits(parse(c[3], trial), c[2]) for c in corpus]
                lost = any(b - a for b, a in zip(base, after))
                gained = {c[0] for c, b, a in zip(corpus, base, after) if a - b}
                if lost or len(gained) < MIN_SUPPORT:
                    continue
                rule = {"campo": field, "patron": pattern, "etiqueta": label, "documentos_corregidos": len(gained),
                        "fecha": time.strftime("%Y-%m-%d %H:%M")}
                rules["reglas"].append(rule)
                added.append(rule)
                extra, base = trial, after
            if added:
                for r in added:
                    self.rule_log("aprendida", r)
                rules["version"] += 1
                _write_json(self.dir / "reglas_aprendidas.json", rules)
                self.event("reglas_aprendidas", cantidad=len(added), version=rules["version"],
                           campos=[r["campo"] for r in added])
            return added

    # ---------- causa raíz
    def rca(self, validated):
        """validated: [{sha, truth, results, errors, ensemble, kind}]"""
        cases, totals = [], Counter()
        for doc in validated:
            q = _read_json(self.dir / "copias" / doc["sha"] / "info.json", {}).get("calidad", [])
            for field, raw_truth in doc["truth"].items():
                truth = compare_key(field, raw_truth)
                right = False
                for eid in list(doc["results"]) + list(doc["errors"]):
                    res = doc["results"].get(eid)
                    pred = compare_key(field, res["fields"].get(field)) if res else None
                    if res and truth is None and pred is None:
                        continue
                    totals[(eid, field)] += 1
                    if res and pred == truth:
                        right = True
                        continue
                    rec = self.reading(doc["sha"], eid) or {}
                    stored = rec.get("resultado") or {}
                    key = (doc["sha"], eid, field, truth, pred, rec.get("corrida"))
                    if key not in self._causes:  # el cálculo de distancia es lo más lento del reporte
                        self._causes[key] = "motor_fallo" if not res else _cause(
                            field, truth, pred, stored.get("text", ""), bool(stored.get("segments")))
                    cause = self._causes[key]
                    cases.append({"sha": doc["sha"], "motor": eid, "campo": field, "causa": cause,
                                  "tipo_archivo": doc["kind"], "calidad": q[0] if q else None,
                                  "esperado": raw_truth, "obtenido": res["fields"].get(field) if res else None})
                voted = (doc.get("ensemble") or {}).get(field)
                if doc.get("ensemble") and compare_key(field, voted) != truth and right:
                    cases.append({"sha": doc["sha"], "motor": "comite", "campo": field, "causa": "comite_eligio_mal",
                                  "tipo_archivo": doc["kind"], "calidad": q[0] if q else None,
                                  "esperado": raw_truth, "obtenido": voted})
        grouped = Counter((c["motor"], c["campo"], c["causa"]) for c in cases)
        summary = [{"motor": m, "campo": f, "causa": c, "errores": n, "de": totals.get((m, f))}
                   for (m, f, c), n in grouped.most_common()]
        images = {}
        for label, bad in (("con_error", True), ("sin_error", False)):
            failed = {c["sha"] for c in cases if c["causa"] in ("no_leido", "confusion_caracteres")}
            vals = [i["calidad"][0] for d in validated if (d["sha"] in failed) == bad
                    for i in [_read_json(self.dir / "copias" / d["sha"] / "info.json", {})] if i.get("calidad")]
            if vals:
                images[label] = {k: round(sum(v[k] for v in vals) / len(vals), 1) for k in vals[0]} | {"docs": len(vals)}
        return {"documentos_validados": len(validated), "casos": cases, "resumen": summary, "imagenes": images,
                "causas": CAUSES, "reglas": self.rules(), "historial_reglas": self.rule_history()}

    def write_report(self, analysis):
        lines = ["# Análisis de causa raíz", "", f"Documentos validados: {analysis['documentos_validados']}",
                 f"Errores registrados: {len(analysis['casos'])}", "", "## Causas más frecuentes", "",
                 "| Motor | Campo | Causa | Errores | De |", "|---|---|---|---|---|"]
        lines += [f"| {r['motor']} | {r['campo']} | {r['causa']} | {r['errores']} | {r['de'] or '-'} |"
                  for r in analysis["resumen"][:60]]
        lines += ["", "## Qué significa cada causa", ""] + [f"- **{k}**: {v}" for k, v in CAUSES.items()]
        if analysis["imagenes"]:
            lines += ["", "## Calidad de imagen (promedio)", "", "```", json.dumps(analysis["imagenes"], indent=1), "```"]
        lines += ["", "## Reglas aprendidas", ""] + (
            [f"- {r['campo']}: «{r['etiqueta']}» ({r['documentos_corregidos']} documentos, {r['fecha']})"
             + ("" if r.get("activa", True) else " — DESACTIVADA")
             for r in analysis["reglas"]["reglas"]] or ["Ninguna todavía."])
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "reporte_rca.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # ---------- paquete para revisión
    def bundle(self, analysis, full=False):
        """full=False: sin archivos, nombres, valores ni textos de factura (apto para compartir tras revisarlo)."""
        out = io.BytesIO()
        alias = {}
        anon = lambda sha: alias.setdefault(sha, f"doc{len(alias) + 1:04d}")
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            if full:
                for folder in ("copias", "runs", "logs"):
                    for p in (self.dir / folder).rglob("*"):
                        if p.is_file():
                            z.write(p, p.relative_to(self.dir).as_posix())
                for name in ("reporte_rca.md", "reglas_aprendidas.json", "reglas_historial.jsonl"):
                    if (self.dir / name).exists():
                        z.write(self.dir / name, name)
                z.writestr("rca.json", json.dumps(analysis, ensure_ascii=False, indent=1))
            else:
                self._write_anonymous(z, analysis, anon)
        return out.getvalue()

    def _write_anonymous(self, z, analysis, anon):
        cases = [{"doc": anon(c["sha"]), "motor": c["motor"], "campo": c["campo"], "causa": c["causa"],
                  "tipo_archivo": c["tipo_archivo"], "calidad": c["calidad"],
                  "forma_esperada": _shape(c["esperado"]), "forma_obtenida": _shape(c["obtenido"])}
                 for c in analysis["casos"]]
        z.writestr("rca_anonimo.json", json.dumps({
            "documentos_validados": analysis["documentos_validados"], "resumen": analysis["resumen"],
            "imagenes": analysis["imagenes"], "casos": cases,
            "reglas_aprendidas_por_campo": Counter(r["campo"] for r in analysis["reglas"]["reglas"])},
            ensure_ascii=False, indent=1))
        events = []
        for p in sorted((self.dir / "logs").glob("app.log*")):
            for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if "sha" in e:
                    e["doc"] = anon(e.pop("sha"))
                if isinstance(e.get("error"), dict):
                    e["error"] = {k: e["error"][k] for k in ("tipo", "donde")}
                events.append(json.dumps(e, ensure_ascii=False))
        z.writestr("eventos_anonimos.jsonl", "\n".join(events))
        for p in (self.dir / "runs").glob("*/run.json"):
            info = _read_json(p, {})
            info.pop("config", None)
            z.writestr(f"corridas/{p.parent.name}.json", json.dumps(info, ensure_ascii=False, indent=1))
        # lectura enmascarada de cada documento: sirve aunque todavía no haya validaciones
        for folder in sorted((self.dir / "copias").glob("*")):
            doc = {"calidad": _read_json(folder / "info.json", {}).get("calidad"), "motores": {}}
            for p in sorted(folder.glob("lectura_*.json")):
                rec = _read_json(p, {})
                res = rec.get("resultado") or {}
                err = rec.get("error")
                doc["motores"][rec.get("motor", p.stem)] = {
                    "error": {k: err[k] for k in ("tipo", "donde")} if err else None,
                    "segundos": res.get("seconds"),
                    "campos": {k: _shape(v) for k, v in (res.get("fields") or {}).items()},
                    "items": len(res.get("items") or []),
                    "observaciones": res.get("issues"),
                    "esqueleto": [skeleton(r["text"]) for r in extract.group_rows(res.get("segments") or [])][:250]}
            z.writestr(f"documentos/{anon(folder.name)}.json", json.dumps(doc, ensure_ascii=False, indent=1))


def _shape(value):
    """Forma del valor sin su contenido: letras→A, dígitos→9."""
    if value is None:
        return None
    return re.sub(r"\d", "9", re.sub(r"[^\W\d_]", "A", str(value)))[:60]


VOCABULARY = set("""FACTURA BOLETA NOTA CREDITO DEBITO ELECTRONICA RUC FECHA EMISION VENCIMIENTO SENOR SENORES ES CLIENTE
ADQUIRIENTE RECEPTOR EMISOR PROVEEDOR RAZON SOCIAL DIRECCION TIPO MONEDA SOLES DOLARES AMERICANOS FORMA CONDICION PAGO
CONTADO OBSERVACION CANTIDAD CANT UNIDAD MEDIDA DESCRIPCION CONCEPTO DETALLE GLOSA CODIGO VALOR UNITARIO PRECIO IMPORTE
TOTAL SUB SUBTOTAL OP OPERACION OPERACIONES GRAVADA GRAVADAS EXONERADA INAFECTA GRATUITA DESCUENTO DESCUENTOS ANTICIPOS
ISC IGV ICBPER OTROS CARGOS TRIBUTOS REDONDEO MONTO NETO PENDIENTE CUOTA CUOTAS DETRACCION VENTA VENTAS PAGAR DEL DE LA
EL EN A CON SON NRO NUMERO SERIE GUIA REMISION ORDEN COMPRA REPRESENTACION IMPRESA INFORMACION""".split())


def skeleton(text):
    """Disposición de una fila sin su contenido: solo quedan palabras genéricas de comprobante."""
    return re.sub(r"[^\W_]+", lambda m: m.group(0) if fold(m.group(0)) in VOCABULARY
                  else re.sub(r"\d", "9", re.sub(r"[^\W\d_]", "A", m.group(0))), text)[:200]


def _inside(s, p, box):
    cx, cy = (s["x0"] + s["x1"]) / 2, (s["y0"] + s["y1"]) / 2
    return s.get("p") == p and box[0] <= cx <= box[2] and box[1] <= cy <= box[3]


def _label_near(segs, region):
    """Etiqueta de un campo según la zona marcada: el texto a su izquierda en la misma fila o, si no hay, el de arriba."""
    p, box = region["p"], region["box"]
    inside = [s for s in segs if _inside(s, p, box)]
    if not inside:
        return None
    cy = sum((s["y0"] + s["y1"]) / 2 for s in inside) / len(inside)
    h = max(max(s["y1"] - s["y0"] for s in inside), 1e-3)

    def words(found):
        text = extract.fold(" ".join(s["t"] for s in sorted(found, key=lambda s: s["x0"])).rstrip(" :.-"))
        label = " ".join(w.strip(".") for w in re.findall(r"[A-Z][A-Z.]*", text)[-4:]).strip()
        return label if 4 <= len(label.replace(" ", "")) <= 40 else None
    left = [s for s in segs if s.get("p") == p and s["x1"] <= box[0] + 0.01 and abs((s["y0"] + s["y1"]) / 2 - cy) < 0.6 * h]
    left = [s for s in left if box[0] - s["x1"] < 0.35]  # cerca: una etiqueta lejana no es de este valor
    above = [s for s in segs if s.get("p") == p and s["y1"] <= box[1] + 0.01 and 0 < cy - (s["y0"] + s["y1"]) / 2 < 4 * h
             and s["x0"] < box[2] and s["x1"] > box[0]]
    return words(left) or words(above)


def _label_before(row, field, truth):
    """Texto que precede en la fila al valor correcto: candidato a nueva etiqueta."""
    text = row["f"]
    for m in re.finditer(r"(?:S\s*/\s*|US\s*\$\s*)?[\w][\w.,/\-]*", text):
        token = row["text"][m.start():m.end()]
        if compare_key(field, token) != compare_key(field, truth):
            continue
        before = re.split(r"\s{3,}(?=\S+\s*[A-Z])", text[:m.start()].rstrip(" :.-$/"))[-1]
        words = re.findall(r"[A-Z][A-Z.]*", before)[-4:]
        label = " ".join(w.strip(".") for w in words).strip()
        if 4 <= len(label.replace(" ", "")) <= 40:
            return label
    return None


def _distance_at_most(needle, hay, limit=2):
    """¿Existe una subcadena de 'hay' a distancia de edición <= limit de 'needle'?"""
    prev = [0] * (len(hay) + 1)
    for i, c in enumerate(needle, 1):
        cur = [i] + [0] * len(hay)
        for j, h in enumerate(hay, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (c != h))
        if min(cur) > limit:
            return False
        prev = cur
    return min(prev) <= limit


def _cause(field, truth, pred, text, has_segments):
    if truth is None:
        return "inventado"
    if not has_segments:
        return "modelo_estructuro_mal"
    flat = re.sub(r"[^A-Z0-9]", "", fold(text))[:8000]
    present = any(compare_key(field, t) == truth for t in re.findall(r"[\w$/][\w.,/\-$]*", text)[:4000])
    needle = re.sub(r"[^A-Z0-9]", "", fold(truth))
    if field.startswith("fecha"):
        y, m, d = truth.split("-")
        present = present or any(x in flat for x in (d + m + y, y + m + d))
    elif field == "moneda":
        present = bool(re.search({"PEN": r"SOL|S/", "USD": r"DOLAR|US ?\$|USD"}.get(truth, truth), fold(text)))
    elif field in extract.NAMES or field in ("forma_pago", "tipo_documento"):
        present = present or needle in flat
    if present:
        return "regla_no_extrajo" if pred is None else "regla_eligio_mal"
    if len(needle) >= 5 and _distance_at_most(needle[:60], flat):
        return "confusion_caracteres"
    return "no_leido"
