"""Almacén SQLite, cola de procesamiento (un motor pesado a la vez) y operaciones de negocio."""
import hashlib
import json
import queue
from collections import Counter
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from pathlib import Path

from . import salud, engines as eng
from . import conocimiento, confianza, ensemble, extract, glosa, ingest
from .diagnostics import Diagnostics

SCHEMA = """
CREATE TABLE IF NOT EXISTS docs(sha TEXT PRIMARY KEY, name TEXT, kind TEXT, size INT, added REAL, pages INT, error TEXT);
CREATE TABLE IF NOT EXISTS results(sha TEXT, engine TEXT, ts REAL, data TEXT, error TEXT, PRIMARY KEY(sha, engine));
CREATE TABLE IF NOT EXISTS marks(sha TEXT, engine TEXT, ver TEXT, PRIMARY KEY(sha, engine));
CREATE TABLE IF NOT EXISTS validations(id INTEGER PRIMARY KEY, sha TEXT, ts REAL, reviewer TEXT, data TEXT);
"""


class Core:
    def __init__(self, data_dir, config=None):
        self.dir = Path(data_dir)
        (self.dir / "files").mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.dir / "facturas.db", check_same_thread=False)
        try:  # menos esperas por escritura en disco: cada guardado ya no obliga a un fsync completo
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.DatabaseError:
            pass
        self.db.executescript(SCHEMA)
        self.lock = threading.RLock()
        self.config = config or {}
        self.diag = Diagnostics(self.dir)
        self.registry, self.notes = eng.build_registry(self.config)
        self.avail = {i: e.available() for i, e in self.registry.items()}
        self.queue = queue.Queue()
        self.queued = set()  # (sha, motor) en cola o en curso: no se encola dos veces
        self.code = b"".join((Path(__file__).parent / n).read_bytes().replace(b"\r\n", b"\n")
                             for n in ("extract.py", "engines.py", "ingest.py"))
        self.progress = {"total": 0, "done": 0, "current": "", "errors": 0}
        self.cancel = threading.Event()
        # tiempo estimado de la ejecución actual: lo que falta por motor × lo que tarda cada motor (medido en esta máquina)
        self._t_lock = threading.Lock()
        self._t_eng = {}                 # motor → [segundos acumulados, tareas]
        self._pend_eng = Counter()       # motor → tareas por hacer en la ejecución actual
        self._inicio = None              # instante en que empezó la ejecución actual
        self._ultima = None              # duración de la última ejecución terminada (segundos)
        self._corrida = {"motores": {}, "docs": set(), "tareas": 0, "estimado": None}   # lo que va acumulando la ejecución actual
        self.page_cache = OrderedDict()
        self.rev_user = self.rev_work = 0  # cambios hechos por la persona / por el procesamiento (para no recalcular de más)
        self._sum = None
        self._touch, self._touch_all = set(), True   # documentos cambiados desde el último resumen (y si hay que rehacerlo todo)
        self._rows = {}                               # sha → fila de resumen ya calculada
        self._full = {"t": 0.0, "validadas": 0, "key": None, "ranking": None, "stats": None}
        self._sum_lock = threading.Lock()
        self._rcache = OrderedDict()  # lecturas ya decodificadas: (sha, motor, ts) → resultado
        self.respaldo_dir = None  # carpeta FUERA del proyecto donde se guarda el aprendizaje; la fija el servidor
        self._backfill_copies()
        threading.Thread(target=self._worker, daemon=True).start()

    # ---------- utilidades
    def q(self, sql, args=()):
        with self.lock:
            cur = self.db.execute(sql, args)
            rows = cur.fetchall()
            self.db.commit()
            head = sql.lstrip()[:60].upper()
            if head.startswith(("INSERT", "UPDATE", "DELETE")):
                if re.search(r"\b(RESULTS|MARKS|VALIDATIONS|DOCS)\b", head):  # qué documento cambió: el resumen solo recalcula ese
                    if args and isinstance(args[0], str):
                        self._touch.add(args[0])
                    else:
                        self._touch_all = True
                if re.search(r"\b(RESULTS|MARKS)\b", head):
                    self.rev_work += 1
                else:
                    self.rev_user += 1
            return rows

    def meta(self):
        return {i: {"family": e.family, "prior": e.prior, "label": e.label} for i, e in self.registry.items()}

    def file_bytes(self, sha):
        return (self.dir / "files" / sha).read_bytes()

    def pages(self, sha, kind):
        with self.lock:
            if sha in self.page_cache:
                self.page_cache.move_to_end(sha)
                return self.page_cache[sha]
        pages = ingest.load_pages(kind, self.file_bytes(sha))
        with self.lock:
            self.page_cache[sha] = pages
            while len(self.page_cache) > 4:
                self.page_cache.popitem(last=False)
        return pages

    def _backfill_copies(self):
        """Documentos cargados antes de existir el diagnóstico: genera sus copias una vez."""
        for sha, name, kind, error in self.q("SELECT sha, name, kind, error FROM docs"):
            if (self.dir / "copias" / sha / "info.json").exists() or not (self.dir / "files" / sha).exists():
                continue
            try:
                self.diag.save_input(sha, name, self.file_bytes(sha), [] if error else self.pages(sha, kind))
                self.diag.event("copia_retroactiva", sha=sha, tipo=kind)
            except Exception as e:
                self.diag.event("copia_fallida", sha=sha, error=self.diag.error_info(e))

    # ---------- ingesta
    # ---------- actividad visible (menú izquierdo): solo se agrega; ni «Limpiar» ni «Reiniciar» la borran
    TIPOS_ACTIVIDAD = ("carga", "proceso", "revision", "exportar", "limpieza", "reglas", "aviso")

    def actividad(self, tipo, texto):
        tipo = tipo if tipo in self.TIPOS_ACTIVIDAD else "aviso"
        texto = " ".join(re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", " ", str(texto)).split())[:300]
        if not texto:
            return
        line = json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "tipo": tipo, "texto": texto}, ensure_ascii=False)
        with self.lock:
            with open(self.dir / "actividad.jsonl", "a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def actividad_lista(self, limit=150):
        path = self.dir / "actividad.jsonl"
        if not path.exists():
            return []
        out = []
        for line in path.read_text(encoding="utf-8").splitlines()[-limit:]:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out[::-1]

    def add(self, name, data):
        added = []
        folder = "/".join(name.replace("\\", "/").split("/")[:-1])  # subcarpeta de origen, para distinguir archivos homónimos
        for fname, blob, kind, error in ingest.expand(name, data):
            if folder:
                fname = f"{folder}/{fname}"
            sha = hashlib.sha256(blob or fname.encode()).hexdigest()
            prev = self.q("SELECT name FROM docs WHERE sha=? AND error IS NULL", (sha,))
            if prev:  # mismo contenido exacto: no se vuelve a guardar; se dice cuál es el que ya estaba
                added.append({"sha": sha, "name": fname, "duplicate": True, "existing": prev[0][0]})
                continue
            npages, pages, info = 0, [], None
            if not error:
                (self.dir / "files" / sha).write_bytes(blob)
                try:
                    pages = self.pages(sha, kind)
                    npages = len(pages)
                    if kind == "xml":
                        extract.parse_xml(blob)
                except Exception as e:
                    error = f"{type(e).__name__}: {e}"[:300]
                    info = self.diag.error_info(e)
            try:
                self.diag.save_input(sha, fname, blob, pages)
            except Exception as e:  # el diagnóstico nunca debe frenar la carga
                self.diag.event("copia_fallida", sha=sha, error=self.diag.error_info(e))
            self.diag.event("ingesta", sha=sha, tipo=kind, bytes=len(blob), paginas=npages,
                            error=info or ({"tipo": "IngestError", "mensaje": error, "donde": []} if error else None))
            self.q("INSERT OR REPLACE INTO docs VALUES(?,?,?,?,?,?,?)",
                   (sha, fname[-200:], kind or "?", len(blob), time.time(), npages, error))
            added.append({"sha": sha, "name": fname, "kind": kind, "error": error})
        return added

    # ---------- qué está ya mapeado
    def versions(self):
        """Huella de lo que determina cada lectura: si cambia, la lectura guardada queda desactualizada."""
        # lo aprendido que se aplica al LEER: reglas de etiqueta y códigos de producto confirmados (si cambian, lo pendiente queda «desactualizado»)
        aprendido = json.dumps([self.diag.extra_patterns(), sorted(self.learned_codes())], sort_keys=True, default=list).encode()
        parser = hashlib.sha256(self.code + aprendido).hexdigest()[:16]
        # los modelos de visión devuelven los campos ellos mismos y tardan minutos: solo cambian si cambia el modelo
        return {i: e.label if e.heavy else parser for i, e in self.registry.items()}

    def pending(self, shas=None):
        """{(sha, motor): motivo} de lo que falta procesar. Motivo: nuevo | error | desactualizado."""
        vers = self.versions()
        marks = {(s, e): v for s, e, v in self.q("SELECT sha, engine, ver FROM marks")}
        results = {(s, e): error for s, e, error in self.q("SELECT sha, engine, error FROM results")}
        validated = {r[0] for r in self.q("SELECT DISTINCT sha FROM validations")}
        out = {}
        for sha, kind in self.q("SELECT sha, kind FROM docs WHERE error IS NULL ORDER BY added"):
            if shas and sha not in shas:
                continue
            for eid, engine in self.registry.items():
                if kind not in engine.kinds or not self.avail[eid][0]:
                    continue
                key = (sha, eid)
                if results.get(key):
                    out[key] = "error"
                elif key not in results and key not in marks:
                    out[key] = "nuevo"
                # lo validado por una persona no se vuelve a leer solo
                elif sha not in validated and marks.get(key) != vers[eid]:
                    out[key] = "desactualizado"
        return out

    # ---------- procesamiento
    def enqueue(self, shas=None, engine_ids=None, force=False, include_validated=False):
        """force = volver a leer aunque ya esté leído. Las facturas ya revisadas NO se tocan en un reproceso
        general (sus lecturas son la base del aprendizaje); solo se releen si se pide expresamente una (include_validated)."""
        ids = [i for i in (engine_ids or self.registry) if i in self.registry]
        docs = self.q("SELECT sha, kind FROM docs WHERE error IS NULL ORDER BY added")
        wanted = set(shas) if shas else None
        protegidas = set() if include_validated else {r[0] for r in self.q("SELECT DISTINCT sha FROM validations")}
        todo = self.pending(wanted)
        tasks = []
        # agrupado por motor: cada modelo se carga una vez y recorre todo el lote
        order = sorted(ids, key=lambda i: self.registry[i].heavy)

        def add_task(sha, kind, eid):
            if (wanted and sha not in wanted) or (not force and (sha, eid) not in todo):
                return
            if force and sha in protegidas:
                return
            compatible = kind in self.registry[eid].kinds
            # un XML/hoja no pasa por OCR; el resto se decide al cargar las páginas
            if compatible and self.avail[eid][0] and (sha, eid) not in self.queued:
                tasks.append((sha, kind, eid))
        # motores ligeros: factura por factura (se renderiza una vez y cada factura queda COMPLETA y lista para revisar
        # enseguida); los pesados (modelos de visión) siguen agrupados por motor para cargar cada modelo una sola vez
        ligeros = [i for i in order if not self.registry[i].heavy]
        for sha, kind in docs:
            for eid in ligeros:
                add_task(sha, kind, eid)
        for eid in order:
            if self.registry[eid].heavy:
                for sha, kind in docs:
                    add_task(sha, kind, eid)
        with self.lock:
            if self.progress["done"] >= self.progress["total"]:
                self.progress.update(total=0, done=0, errors=0)
            if tasks and not self.progress["total"]:
                self.diag.start_run({i: self.registry[i].label for i in ids if self.avail[i][0]},
                                    self.config, len(tasks))
            self.progress["total"] += len(tasks)
            self.cancel.clear()
        with self._t_lock:
            if tasks and (self._inicio is None or not self._pend_eng):
                self._inicio = time.time()
                self._corrida = {"motores": {}, "docs": set(), "tareas": 0, "estimado": None}
            for t in tasks:
                self._pend_eng[t[2]] += 1
                self._corrida["docs"].add(t[0])
            self._corrida["tareas"] += len(tasks)
        if tasks and self._corrida["estimado"] is None:
            self._corrida["estimado"] = self.tiempos().get("total_estimado")   # lo que se calculó al arrancar, para compararlo con lo real
        for t in tasks:
            self.queued.add((t[0], t[2]))
            self.queue.put(t)
        return len(tasks)

    def run_one(self, sha, kind, eid):
        start = time.perf_counter()
        try:
            pages = self.pages(sha, kind)
            if not self.registry[eid].supports(kind, pages):
                self.diag.event("motor_omitido", sha=sha, motor=eid)
                self._mark(sha, eid)
                return
            if self._omitir_por_modo_rapido(sha, kind, eid):
                self.diag.event("motor_omitido_rapido", sha=sha, motor=eid)
                self._mark(sha, eid)
                return
            # en documentos ya validados no se aplican reglas aprendidas: se medirían contra sí mismas
            extract.ACTIVE_RULES = {} if self.validation(sha) else self.diag.extra_patterns()
            extract.KNOWN_CODES = set() if self.validation(sha) else set(self.learned_codes())
            try:
                res = eng.execute(self.registry[eid], kind, self.file_bytes(sha), pages)
            finally:
                extract.ACTIVE_RULES = {}
                extract.KNOWN_CODES = set()
            self._record(sha, eid, res)
            res = {k: v for k, v in res.items() if k != "segments"}
            self.q("INSERT OR REPLACE INTO results VALUES(?,?,?,?,NULL)",
                   (sha, eid, time.time(), json.dumps(res, ensure_ascii=False)))
            self._mark(sha, eid)
            self.diag.event("motor_ok", sha=sha, motor=eid, segundos=res["seconds"],
                            campos=sum(v is not None for v in res["fields"].values()),
                            observaciones=len(res["issues"]))
        except Exception as e:  # el fallo de un motor queda registrado y el lote continúa
            self.progress["errors"] += 1
            info = self.diag.error_info(e)
            self._record(sha, eid, None, info)
            self.q("INSERT OR REPLACE INTO results VALUES(?,?,?,NULL,?)",
                   (sha, eid, time.time(), f"{type(e).__name__}: {e}"[:500]))
            self.diag.event("motor_error", sha=sha, motor=eid, segundos=round(time.perf_counter() - start, 3),
                            error=info)

    def _omitir_por_modo_rapido(self, sha, kind, eid):
        """Opción (apagada por defecto): en un PDF digital cuyo texto nativo ya dio los 6 campos clave sin observaciones,
        los motores de imagen (que tardan segundos por página) se omiten. Con `modo_rapido_pdf_digital` en false
        todos los modelos leen todos los documentos, como siempre. Lo validado por una persona nunca se omite."""
        if not self.config.get("modo_rapido_pdf_digital", False) or kind != "pdf":
            return False
        if not isinstance(self.registry[eid], eng.OcrEngine) or self.validation(sha):
            return False
        row = self.q("SELECT data FROM results WHERE sha=? AND engine='texto_nativo' AND error IS NULL", (sha,))
        if not row or not row[0][0]:
            return False
        try:
            nat = json.loads(row[0][0])
        except ValueError:
            return False
        return all(nat["fields"].get(k) is not None for k in extract.CRITICAL) and not nat.get("issues")

    def _mark(self, sha, eid):
        self.q("INSERT OR REPLACE INTO marks VALUES(?,?,?)", (sha, eid, self.versions()[eid]))

    def _record(self, sha, eid, res, error=None):
        try:
            self.diag.save_reading(sha, eid, res, error)
        except Exception as e:
            self.diag.event("copia_fallida", sha=sha, error=self.diag.error_info(e))

    def _worker(self):
        while True:
            sha, kind, eid = self.queue.get()
            t0, ejecutada = time.perf_counter(), False
            try:
                if not self.cancel.is_set() and self.q("SELECT 1 FROM docs WHERE sha=?", (sha,)):
                    row = self.q("SELECT name FROM docs WHERE sha=?", (sha,))
                    self.progress["current"] = f"{self.registry[eid].label} → {row[0][0]}"
                    self.run_one(sha, kind, eid)
                    ejecutada = True
            except Exception as e:
                self.diag.event("error_interno", sha=sha, error=self.diag.error_info(e))
            finally:
                self.queued.discard((sha, eid))
                self._medir(eid, time.perf_counter() - t0, ejecutada)
                self.progress["done"] += 1
                if self.progress["done"] >= self.progress["total"]:
                    self.progress["current"] = ""
                    self.diag.end_run(self.progress["errors"], self.cancel.is_set())
                    self.refresh_report()
                self.queue.task_done()

    # segundos típicos por tarea mientras esta máquina aún no mide nada (se reemplazan por lo medido)
    SEG_INICIALES = {"xml_ubl": 0.1, "tabla": 0.1, "texto_nativo": 0.3, "ppocr_v6": 5.0, "ppocr_v6_realce": 4.0,
                     "easyocr": 8.0, "doctr": 6.0}

    def _medir(self, eid, seg, ejecutada=True):
        with self._t_lock:
            if ejecutada:  # lo cancelado o quitado no cuenta como lo que tarda un motor
                t = self._t_eng.setdefault(eid, [0.0, 0])
                t[0] += seg
                t[1] += 1
                m = self._corrida["motores"].setdefault(eid, [0.0, 0])
                m[0] += seg
                m[1] += 1
            if self._pend_eng[eid] > 0:
                self._pend_eng[eid] -= 1
            if not any(self._pend_eng.values()) and self._inicio:
                self._ultima = time.time() - self._inicio
                self._guardar_corrida(self._inicio, self._ultima)
                self._inicio = None
                self._pend_eng.clear()

    def _guardar_corrida(self, inicio, duracion):
        """Una línea por ejecución en data/ejecuciones.jsonl (no se borra con «Limpiar facturas»): cuánto tardó el lote, por
        motor y qué estimó la app al arrancar. Alimenta la hoja «Ejecuciones» del Excel."""
        c = self._corrida
        fila = {"inicio": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(inicio)), "fin": time.strftime("%Y-%m-%d %H:%M:%S"),
                "duracion_s": round(duracion, 1), "documentos": len(c["docs"]), "tareas": c["tareas"],
                "estimado_inicial_s": c["estimado"], "por_documento_s": round(duracion / len(c["docs"]), 2) if c["docs"] else None,
                "motores": {e: {"tareas": n, "segundos": round(sg, 1), "medio_s": round(sg / n, 2)} for e, (sg, n) in c["motores"].items() if n}}
        try:
            with open(self.dir / "ejecuciones.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(fila, ensure_ascii=False) + "\n")
        except OSError as e:
            self.diag.event("error_interno", donde="ejecuciones", error=self.diag.error_info(e))

    def ejecuciones(self, n=50):
        """Las últimas n ejecuciones terminadas, la más reciente primero."""
        try:
            lines = (self.dir / "ejecuciones.jsonl").read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for l in reversed(lines[-n:]):
            try:
                out.append(json.loads(l))
            except ValueError:
                continue
        return out

    def tiempos(self):
        """Tiempo estimado de la ejecución actual: transcurrido + lo que falta (tareas pendientes por motor × promedio
        medido de ese motor; con un solo procesador de tareas se suman). None si no hay ejecución en curso."""
        with self._t_lock:
            if not self._inicio or not any(self._pend_eng.values()):
                return {"transcurrido": None, "restante": None, "total_estimado": None, "ultima": self._ultima}
            medidos = {e: v[0] / v[1] for e, v in self._t_eng.items() if v[1]}
            for e in self._pend_eng:
                if e not in medidos:
                    medidos[e] = self.SEG_INICIALES.get(e, 60.0 if self.registry.get(e) and self.registry[e].heavy else 3.0)
            falta = sum(n * medidos[e] for e, n in self._pend_eng.items() if n > 0)
            hecho = time.time() - self._inicio
            return {"transcurrido": round(hecho), "restante": round(falta), "total_estimado": round(hecho + falta),
                    "ultima": self._ultima}

    def progreso(self):
        return {**self.progress, **self.tiempos(), "ram_mb": salud.ram_mb()}

    def salud(self):
        """Estado del procesamiento: memoria y CPU, cola de lectura, base de datos y carpetas de datos."""
        def tam(p):
            try:
                return sum(f.stat().st_size for f in Path(p).rglob("*") if f.is_file()) if Path(p).is_dir() else Path(p).stat().st_size
            except OSError:
                return 0
        docs = self.q("SELECT COUNT(*) FROM docs")[0][0]
        res = self.q("SELECT COUNT(*) FROM results")[0][0]
        return salud.snapshot({"cola": self.queue.qsize(), "hecho": self.progress["done"], "total": self.progress["total"],
                               "errores": self.progress["errors"], "documentos": docs, "lecturas": res,
                               "disco_mb": {"datos": round(tam(self.dir) / 1048576, 1), "salidas": round(tam(self.dir.parent / "outputs") / 1048576, 1)},
                               "trabajadores": sum(1 for t in threading.enumerate() if t.name.startswith("worker") or "_worker" in str(getattr(t, "_target", "")))})

    # ---------- diagnóstico
    def analysis(self):
        docs = []
        for (sha,) in self.q("SELECT DISTINCT sha FROM validations"):
            val, (res, errors) = self.validation(sha), self.results_for(sha)
            kind = self.q("SELECT kind FROM docs WHERE sha=?", (sha,))
            docs.append({"sha": sha, "kind": kind[0][0] if kind else val.get("kind", "?"), "truth": val["truth"], "results": res,
                         "errors": errors, "ensemble": val.get("ensemble_at_review")})
        return self.diag.rca(docs)

    def refresh_report(self):
        try:
            self.diag.write_report(self.analysis())
        except Exception as e:
            self.diag.event("error_reporte", error=self.diag.error_info(e))

    def learn(self):
        data = []
        for (sha,) in self.q("SELECT DISTINCT sha FROM validations"):
            v = self.validation(sha)
            data.append((sha, v["truth"], list(self.results_for(sha)[0]), v.get("regions") or {}))
        try:
            added = self.diag.learn(data)
        except Exception as e:
            self.diag.event("error_aprendizaje", error=self.diag.error_info(e))
            added = []
        self.refresh_report()
        self.respaldar()
        return added

    def respaldar(self, etiqueta=None):
        """Guarda el aprendizaje en la carpeta de respaldo (fuera del proyecto) para no perderlo si se borra o actualiza."""
        if not self.respaldo_dir:
            return None
        try:
            blob = conocimiento.build(self, True)
            self.respaldo_dir.mkdir(parents=True, exist_ok=True)
            destinos = [self.respaldo_dir / "conocimiento_actual.zip"]
            if etiqueta:
                destinos.append(self.respaldo_dir / f"conocimiento_{etiqueta}_{time.strftime('%Y-%m-%d_%H-%M-%S')}.zip")
            for d in destinos:
                tmp = d.with_suffix(".tmp")
                tmp.write_bytes(blob)
                tmp.replace(d)
            return destinos[-1]
        except Exception as e:
            self.diag.event("error_respaldo", error=self.diag.error_info(e))
            return None

    def estado_conocimiento(self):
        local = {"validaciones": self.q("SELECT COUNT(DISTINCT sha) FROM validations")[0][0],
                 "reglas": len(self.diag.rules()["reglas"]), "plantillas": len(self.diag.templates())}
        out = {"local": local, "carpeta": str(self.respaldo_dir) if self.respaldo_dir else None, "respaldo": None}
        if self.respaldo_dir and (self.respaldo_dir / "conocimiento_actual.zip").exists():
            man = conocimiento.leer_manifiesto(self.respaldo_dir / "conocimiento_actual.zip")
            if man:
                out["respaldo"] = {"creado": man.get("creado"), **man.get("resumen", {})}
        return out

    # ---------- lectura
    def results_for(self, sha):
        """({motor: resultado}, {motor: error}). Los resultados ya decodificados se guardan en memoria: decodificar
        el texto de cada motor de cada factura en cada consulta era lo que más tardaba con muchas facturas."""
        ok, errors = {}, {}
        for eid, ts, error in self.q("SELECT engine, ts, error FROM results WHERE sha=?", (sha,)):
            if error is not None or ts is None:
                errors[eid] = error
                continue
            key = (sha, eid, ts)
            with self.lock:
                hit = self._rcache.get(key)
                if hit is not None:
                    self._rcache.move_to_end(key)
            if hit is None:
                row = self.q("SELECT data FROM results WHERE sha=? AND engine=?", (sha, eid))
                if not row or not row[0][0]:
                    continue
                hit = json.loads(row[0][0])
                with self.lock:
                    self._rcache[key] = hit
                    while len(self._rcache) > 4000:
                        self._rcache.popitem(last=False)
            ok[eid] = dict(hit)  # copia superficial: quien la recibe no daña la guardada
        return ok, errors

    def learned_corrections(self):
        """(pares, confusiones) que salen de todo lo que corregiste a mano en texto: palabra mal leída → palabra correcta."""
        mark = self.q("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM validations")[0]
        if getattr(self, "_pares", (None,))[0] != mark:
            pares, conf = conocimiento.aprender_pares(json.loads(d) for (d,) in self.q("SELECT data FROM validations"))
            ext = self.diag.vocab_importado()
            for a, b in ext["pares"].items():
                if a not in pares or b[1] > pares[a][1]:
                    pares[a] = b
            for k, n in ext["confusiones"].items():
                conf[k] = max(conf.get(k, 0), n)
            self._pares = (mark, pares, conf)
        return self._pares[1], self._pares[2]

    def learned_codes(self):
        """Códigos de producto que ya confirmaste: sirven para separarlos de la descripción y corregir lecturas parecidas."""
        mark = self.q("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM validations")[0]
        if getattr(self, "_codes", (None,))[0] != mark:
            codes = set()
            for (data,) in self.q("SELECT data FROM validations"):
                codes.update(str(i["codigo"]).strip() for i in json.loads(data).get("items") or [] if i.get("codigo"))
            codes.update(self.diag.vocab_importado()["codigos"])
            self._codes = (mark, codes)
        return self._codes[1]

    def learned_words(self):
        """Palabras que ya confirmaste (descripciones y nombres validados): no se vuelven a sugerir."""
        mark = self.q("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM validations")[0]
        if getattr(self, "_words", (None,))[0] != mark:
            words = set()
            for (data,) in self.q("SELECT data FROM validations"):
                v = json.loads(data)
                texts = [i.get("descripcion") or "" for i in v.get("items") or []]
                texts += [str(v["truth"].get(k) or "") for k in ("emisor", "receptor", "direccion_emisor")]
                words.update(w for t in texts for w in glosa.WORD.findall(t) if len(w) >= 3)
            words.update(self.diag.vocab_importado()["palabras"])
            self._words = (mark, words)
        return self._words[1]

    def validation(self, sha):
        rows = self.q("SELECT ts, reviewer, data FROM validations WHERE sha=? ORDER BY id DESC LIMIT 1", (sha,))
        if not rows:
            return None
        return {"ts": rows[0][0], "reviewer": rows[0][1], **json.loads(rows[0][2])}

    def validated_docs(self):
        out = []
        for (sha,) in self.q("SELECT DISTINCT sha FROM validations"):
            v, (res, errors) = self.validation(sha), self.results_for(sha)
            for eid in errors:  # un motor que falló cuenta como campos omitidos
                res[eid] = {"fields": {}, "seconds": None}
            out.append({"truth": v["truth"], "results": res, "chosen": v.get("chosen", {}),
                        "ensemble_at_review": v.get("ensemble_at_review")})
        return out

    def ranking(self):
        docs = self.validated_docs()
        stats, table = ensemble.leaderboard(docs)
        return stats, {"table": table, "champion": ensemble.champion(table, len(docs)),
                       "by_field": ensemble.best_per_field(stats), "validated_docs": len(docs)}

    def document(self, sha, stats=None, celdas=False):
        rows = self.q("SELECT name, kind, size, pages, error FROM docs WHERE sha=?", (sha,))
        if not rows:
            kept = self.validation(sha)  # factura ya quitada de la lista pero conservada para el aprendizaje
            if not kept:
                return None
            rows = [(kept.get("name") or "(quitada de la lista)", kept.get("kind", "?"), 0, 0, None)]
        name, kind, size, npages, error = rows[0]
        if stats is None:
            stats = self.ranking()[0]
        res, errors = self.results_for(sha)
        voted = ensemble.vote(res, self.meta(), stats) if res else {}
        if voted and not self.validation(sha) and self.config.get("memoria_por_ruc", False):
            self._apply_issuer_memory(voted)  # apagado por defecto: lo leído de ESTA factura no se reemplaza por lo de otra del mismo RUC
        best_items = max(res.items(), key=lambda kv: (
            self.registry.get(kv[0]) is not None and kv[0] == "xml_ubl", kv[0] != "doctr",
            len(kv[1]["items"]), self.registry[kv[0]].prior if kv[0] in self.registry else 0),
            default=(None, {"items": [], "cuotas": []}))
        fields = {k: voted[k]["value"] for k in voted}
        issues = extract.validate(fields, best_items[1]["items"], best_items[1]["cuotas"]) if voted else []
        reviewed = self.validation(sha)
        items = reviewed["items"] if reviewed and reviewed.get("items") is not None else best_items[1]["items"]
        suggestions = []
        if voted and not reviewed:  # lo ya revisado por una persona no se vuelve a cuestionar
            known = self.learned_words()
            pares, conf = self.learned_corrections()
            for n, i in enumerate(items):
                suggestions += [{"campo": "descripcion", "linea": n, **x}
                                for x in glosa.suggest(i.get("descripcion"), known, pares=pares, confusiones=conf)]
            for k in ("emisor", "receptor", "direccion_emisor"):
                suggestions += [{"campo": k, **x} for x in glosa.suggest(fields.get(k), known, nombre=True, pares=pares, confusiones=conf)]
        zonas, plantilla = ({}, None)
        if voted:
            ref = voted if not reviewed else {k: {"value": v} for k, v in reviewed["truth"].items()}   # revisada: se compara con los valores finales
            zonas, plantilla = self._reconocer_plantilla(self._zonas_aprendidas(sha, ref), ref)
            if reviewed:
                zonas = {}
        conf_ocr = confianza.evaluar(voted, res, best_items[1]["items"], issues, suggestions, self.meta(), stats, self.tasas_error(),
                                     zonas if plantilla and plantilla["comparados"] >= 2 else None) if voted else None
        conf = (confianza.verificada(conf_ocr) if reviewed else conf_ocr) if conf_ocr else None
        return {"sha": sha, "name": name, "kind": kind, "confidence": conf, "confidence_ocr": conf_ocr, "size": size, "pages": npages, "error": error,
                "results": res, "errors": errors, "ensemble": voted, "issues": issues,
                "items": items, "suggestions": suggestions, "items_ocr": best_items[1]["items"], "cuotas": best_items[1]["cuotas"],
                "items_engine": "revisor" if items is not best_items[1]["items"] else best_items[0],
                "validation": reviewed, "zonas": zonas, "plantilla": plantilla,
                **({"items_cand": self._candidatos_celdas(items, res)} if celdas else {})}

    COLUMNAS = ("cantidad", "unidad", "codigo", "descripcion", "valor_unitario", "importe")
    # Taxonomía corta y excluyente de errores señalables (basada en las usadas en extracción de documentos y OCR: sustitución/omisión de
    # caracteres, valor tomado de otra etiqueta, dato no respaldado por el documento, dato omitido, mal formato, fragmentado/mezclado)
    TIPOS_ERROR = {"lectura": "Caracteres mal leídos", "campo_equivocado": "Tomó otro dato", "inventado": "No está en la factura",
                   "faltante": "Está en la factura y no lo leyó", "formato": "Mal formato (fecha, monto, moneda)",
                   "fragmentado": "Cortado o mezclado con otro texto", "otro": "Otro"}

    @staticmethod
    def _clave_celda(col, v):
        if col in ("cantidad", "valor_unitario", "importe"):
            n = extract.parse_amount(str(v))
            return n if n is not None else str(v).strip().lower()
        return " ".join(str(v).lower().split())

    @classmethod
    def _clean_errores(cls, errores):
        """Errores del modelo señalados por el revisor: [{campo | (linea, columna), tipo, nota}]."""
        if errores is None:
            return []
        if not isinstance(errores, list) or len(errores) > 400:
            raise ValueError("Errores señalados no válidos")
        out = []
        for e in errores:
            if not isinstance(e, dict) or e.get("tipo") not in cls.TIPOS_ERROR:
                raise ValueError("Tipo de error no válido")
            item = {"tipo": e["tipo"], "nota": str(e.get("nota") or "")[:300]}
            if e.get("columna") is not None:
                if e["columna"] not in cls.COLUMNAS or not isinstance(e.get("linea"), int) or not 0 <= e["linea"] < 500:
                    raise ValueError("Celda señalada no válida")
                item.update(ambito="celda", linea=e["linea"], columna=e["columna"])
            elif e.get("campo") in extract.FIELDS:
                item.update(ambito="campo", campo=e["campo"])
            else:
                raise ValueError("Campo señalado no válido")
            out.append(item)
        return out

    def _enriquecer_errores(self, d, truth, items_final, errores):
        """Agrega a cada marca lo que el comité propuso, lo correcto y qué motores fallaron o acertaron en ese dato."""
        res, out = d["results"], []
        cand = self._candidatos_celdas(items_final, res) if any(e["ambito"] == "celda" for e in errores) and items_final else []
        for e in errores:
            m = dict(e)
            if e["ambito"] == "campo":
                f, final = e["campo"], truth.get(e["campo"])
                m["valor_comite"] = (d["ensemble"].get(f) or {}).get("value")
                m["valor_correcto"] = final
                lectura = {eid: r["fields"].get(f) for eid, r in res.items()}
                m["motores_bien"] = sorted(x for x, v in lectura.items() if v is not None and extract.compare_key(f, v) == extract.compare_key(f, final))
                m["motores_mal"] = sorted(x for x, v in lectura.items() if x not in m["motores_bien"] and (v is not None or final is not None))
            else:
                n, c = e["linea"], e["columna"]
                fila = (items_final or [])[n] if items_final and n < len(items_final) else {}
                final = fila.get(c)
                m["valor_correcto"] = final
                m["valor_comite"] = ((d["items_ocr"] or [])[n].get(c) if n < len(d["items_ocr"] or []) else None)
                bien, mal = set(), set()
                for o in (cand[n][c] if n < len(cand) else []):
                    (bien if final is not None and self._clave_celda(c, o["value"]) == self._clave_celda(c, final) else mal).update(o["engines"])
                m["motores_bien"], m["motores_mal"] = sorted(bien), sorted(mal - bien)
            out.append(m)
        return out

    def errores_marcados(self):
        """Todas las marcas de error de la última revisión de cada factura (conservadas aunque la factura salga de la lista)."""
        last = {}
        for sha, data in self.q("SELECT sha, data FROM validations ORDER BY id"):
            last[sha] = data
        out = []
        for sha, data in last.items():
            v = json.loads(data)
            for m in v.get("errores_marcados") or []:
                out.append({"sha": sha, "archivo": v.get("name"), **m})
        return out

    def errores_resumen(self):
        marcas, validadas = self.errores_marcados(), len(set(r[0] for r in self.q("SELECT sha FROM validations")))
        por_tipo, por_campo, por_motor = Counter(), {}, {}
        for m in marcas:
            por_tipo[m["tipo"]] += 1
            k = m.get("campo") or "linea." + m["columna"]
            por_campo.setdefault(k, Counter())[m["tipo"]] += 1
            for e in m.get("motores_mal") or []:
                por_motor.setdefault(e, Counter())[m["tipo"]] += 1
        return {"validadas": validadas, "total": len(marcas), "tipos": self.TIPOS_ERROR, "por_tipo": dict(por_tipo),
                "por_campo": {k: dict(v) for k, v in por_campo.items()}, "por_motor": {k: dict(v) for k, v in por_motor.items()}}

    def tasas_error(self):
        """Por campo: en cuántas facturas revisadas el revisor señaló un error del modelo. Baja la confianza de ese campo en facturas
        nuevas (la corrección se hereda a lo pendiente). Las celdas de la tabla de líneas cuentan para «descripcion»."""
        key = (self.rev_user,)
        if getattr(self, "_tasas", (None,))[0] == key:
            return self._tasas[1]
        docs, total = {}, len(set(r[0] for r in self.q("SELECT sha FROM validations")))
        for m in self.errores_marcados():
            docs.setdefault("descripcion" if m["ambito"] == "celda" else m["campo"], set()).add(m["sha"])
        out = {f: {"docs": len(v), "de": total} for f, v in docs.items()}
        self._tasas = (key, out)
        return out

    def _candidatos_celdas(self, items, res):
        """Por cada línea mostrada y cada columna: lo que leyó cada motor en esa línea (alineadas por parecido/orden), sin
        repetir valores iguales. Es lo que permite elegir celda por celda cuando ningún motor coincide."""
        clave = self._clave_celda
        out = [{c: {} for c in self.COLUMNAS} for _ in items]
        for eid, r in res.items():
            eit = r.get("items") or []
            if not eit:
                continue
            for i, j in conocimiento._alinear(items, eit):
                if i is None or j is None:
                    continue
                for c in self.COLUMNAS:
                    v = eit[j].get(c)
                    if v is None or not str(v).strip():
                        continue
                    slot = out[i][c].setdefault(clave(c, v), {"value": str(v), "engines": []})
                    slot["engines"].append(eid)
        return [{c: sorted(d.values(), key=lambda x: -len(x["engines"])) for c, d in row.items()} for row in out]

    def zona_celda(self, sha, pagina, box, columna):
        """Texto que cada motor leyó dentro de una zona marcada para UNA celda de la tabla de líneas."""
        from .diagnostics import _inside
        if columna not in self.COLUMNAS:
            raise ValueError("Columna no válida")
        r = self._clean_regions({"numero": {"p": pagina, "box": box}})["numero"]   # misma validación de zona que los campos
        numerica = columna in ("cantidad", "valor_unitario", "importe")
        motores, votos = {}, Counter()
        for eid, segs in self._segments(sha).items():
            found = [x for x in segs if _inside(x, r["p"], r["box"])]
            if not found:
                continue
            text = " ".join(row["text"].replace("   ", " ") for row in extract.group_rows(found))
            val = (extract.parse_amount(text) if numerica else extract.norm_nl(text).strip()) or None
            motores[eid] = {"texto": text, "valor": val}
            if val is not None:
                votos[str(val).lower()] += 1 + 0.1 * (self.registry[eid].prior if eid in self.registry else 0)
        best = None
        if votos:
            top = votos.most_common(1)[0][0]
            best = next(m["valor"] for m in motores.values() if m["valor"] is not None and str(m["valor"]).lower() == top)
        return {"p": r["p"], "box": r["box"], "valor": best, "motores": motores}

    def _zonas_aprendidas(self, sha, voted):
        """Si ya revisaste facturas de este mismo emisor marcando zonas, se vuelve a leer esa zona en esta factura."""
        try:
            ruc = (voted.get("ruc_emisor") or {}).get("value")
            tpl = self.diag.templates().get(ruc) if ruc and extract.valid_ruc(ruc) else None
            if not tpl:
                return {}
            got = self.zona(sha, {k: {"p": t["p"], "box": t["box"]} for k, t in tpl.items()})
            return {k: {**v, "veces": tpl[k]["n"]} for k, v in got.items() if v["valor"] is not None}
        except Exception as e:  # una plantilla dañada no debe impedir abrir la factura
            self.diag.event("error_plantilla", sha=sha, error=self.diag.error_info(e))
            return {}

    def _reconocer_plantilla(self, zonas, voted):
        """¿Esta factura tiene el mismo diseño que las que ya revisaste de ese emisor? Se compara lo que dice cada zona aprendida con lo que
        leyó el comité en toda la página: si coinciden la mayoría de los campos comparables, es la misma plantilla; si no, es otro diseño
        del mismo emisor y las zonas no se usan (así una plantilla vieja no contamina un diseño nuevo).
        Devuelve (zonas a usar, estado)."""
        if not zonas:
            return {}, None
        comp = {k: z for k, z in zonas.items() if k != "ruc_emisor" and (voted.get(k) or {}).get("value") not in (None, "")}
        ok = [k for k, z in comp.items() if extract.compare_key(k, z["valor"]) == extract.compare_key(k, voted[k]["value"])]
        n = max(z["veces"] for z in zonas.values())
        estado = {"ruc": (voted.get("ruc_emisor") or {}).get("value"), "revisiones": n, "comparados": len(comp), "coinciden": len(ok),
                  "reconocida": len(comp) < 2 or len(ok) / len(comp) >= 0.5, "campos": sorted(zonas)}
        estado["acuerdan"] = ok
        estado["discrepan"] = sorted(set(comp) - set(ok))
        return (zonas if estado["reconocida"] else {}), estado

    def _tocar_mismo_emisor(self, ruc):
        """Una plantilla cambió: las facturas pendientes del mismo emisor se recalculan en el siguiente resumen (no solo la revisada)."""
        n = 0
        with self.lock:
            for sha, (why, row) in list(self._rows.items()):
                if row.get("ruc_emisor") == ruc and sha not in self._touch:
                    self._touch.add(sha); n += 1
        return n

    def _apply_issuer_memory(self, voted):
        """(Opcional, `memoria_por_ruc: true`) Emisor ya validado antes con el mismo RUC: pone su nombre y dirección confirmados
        en lugar de lo leído. Apagado por defecto porque oculta lo que de verdad dice la factura nueva."""
        ruc = voted["ruc_emisor"]["value"]
        if not ruc or not extract.valid_ruc(ruc) or voted["ruc_emisor"]["level"] == "conflicto":
            return
        for (data,) in self.q("SELECT data FROM validations ORDER BY id DESC"):
            truth = json.loads(data)["truth"]
            if truth.get("ruc_emisor") != ruc:
                continue
            for k in ("emisor", "direccion_emisor"):
                v = voted[k]
                if truth.get(k) and v["level"] != "xml" and \
                        extract.compare_key(k, truth[k]) != extract.compare_key(k, v["value"]):
                    if v["value"]:
                        v["alternatives"].insert(0, {"value": v["value"], "engines": v["support"]})
                    v.update(value=truth[k], support=[], level="memoria", score=1.0)
            return

    def summary_cached(self):
        """summary() solo cuando algo cambió. El cálculo es incremental (solo se rehacen los documentos tocados), así que
        lo que haces tú o termina el procesamiento se refleja de inmediato; varias consultas a la vez comparten el cálculo."""
        key = (self.rev_user, self.rev_work, self.diag.rules().get("version"), tuple(sorted(self.versions().items())))
        if self._sum and self._sum[0] == key:
            return self._sum[1]
        with self._sum_lock:
            if self._sum and self._sum[0] == key:
                return self._sum[1]
            val = self.summary()
            self._sum = (key, val, time.monotonic())
            return val

    # El peso de cada motor depende de TODAS las revisiones; con muchas facturas, una sola revisión de más lo mueve un
    # pelo. Se rehace todo cada ciertas revisiones o cada minuto; entre medias solo se recalcula la factura tocada.
    MIN_INCREMENTAL = 150   # con menos facturas, rehacer todo es barato y siempre exacto

    def _necesita_total(self, key, validadas, n_docs):
        f = self._full
        if self._touch_all or f["key"] != key or f["ranking"] is None or n_docs <= self.MIN_INCREMENTAL:
            return True
        return validadas - f["validadas"] >= max(10, validadas // 20) or (self._touch and time.monotonic() - f["t"] > 60)

    def summary(self):
        key = (self.diag.rules().get("version"), tuple(sorted(self.versions().items())))
        validadas = self.q("SELECT COUNT(DISTINCT sha) FROM validations")[0][0]
        shas = [r[0] for r in self.q("SELECT sha FROM docs ORDER BY added")]
        total = self._necesita_total(key, validadas, len(shas))
        if total:
            stats, ranking = self.ranking()
            self._full.update(t=time.monotonic(), validadas=validadas, key=key, ranking=ranking, stats=stats)
            self._rows = {}
        else:
            stats, ranking = self._full["stats"], self._full["ranking"]
        with self.lock:
            touched, self._touch, self._touch_all = self._touch, set(), False
        todo = {}
        for (sha, _), why in self.pending().items():
            todo.setdefault(sha, set()).add(why)
        base, keys = [], {}
        for sha in shas:
            why = frozenset(todo.get(sha, ()))
            hit = self._rows.get(sha)
            if hit is None or sha in touched or hit[0] != why:
                hit = (why, self._fila(sha, stats, why))
                self._rows[sha] = hit
            base.append(hit[1])
        for sha in set(self._rows) - set(shas):
            del self._rows[sha]
        docs = [dict(r) for r in base]
        for row in docs:
            if row["ruc_emisor"] and row["numero"]:
                keys.setdefault((row["ruc_emisor"], row["numero"]), []).append(row)
        for group in keys.values():
            if len(group) > 1:
                for row in group:  # la primera cargada es la original; el resto, copias de la misma factura
                    row["repeated_with"] = [o["name"] for o in group if o is not row]
                    row["group"] = [o["sha"] for o in group]  # para compararlas lado a lado en pantalla
                    row["is_copy"] = row is not group[0]
        return docs, ranking

    def _fila(self, sha, stats, why):
        d = self.document(sha, stats)
        val = d["validation"]
        fields = val["truth"] if val else {k: v["value"] for k, v in d["ensemble"].items()}
        conflicts = sum(v["level"] in ("conflicto", "no_cuadra") for v in d["ensemble"].values())
        status = ("error" if d["error"] else "validado" if val else "pendiente" if d["results"]
                  else "fallido" if d["errors"] else "sin_procesar")
        mapping = ("—" if d["error"] else "sin procesar" if not d["results"] and not d["errors"]
                   else "desactualizado" if "desactualizado" in why else "faltan motores" if "nuevo" in why
                   else "reintentar" if why else "al día")
        cg = (d["confidence"] or {}).get("global") or {}
        return {"confianza": cg.get("p"), "nivel_conf": cg.get("nivel"), "conf_debiles": cg.get("campos_a_revisar") or [],
                "conf_motivos": cg.get("motivos") or [], "conf_texto": cg.get("explicacion") or "",
                "sha": sha, "mapping": mapping, "name": d["name"], "kind": d["kind"], "error": d["error"], "status": status,
                "conflicts": 0 if val else conflicts, "issues": len(d["issues"]),
                "engines": len(d["results"]), "failed": len(d["errors"]), "suggestions": len(d["suggestions"]),
                "descripcion": extract.glosa_text(d["items"]), "lineas": len(d["items"]),
                **{k: fields.get(k) for k in ("numero", "ruc_emisor", "emisor", "fecha_emision", "moneda", "total")}}

    def calibration(self):
        """¿Los niveles de confianza se cumplen? Compara, en facturas ya revisadas, el nivel que daba el OCR
        con si sus campos clave salieron sin correcciones."""
        stats = self.ranking()[0]
        casos = []
        for (sha,) in self.q("SELECT DISTINCT sha FROM validations"):
            d = self.document(sha, stats)
            if not d["confidence_ocr"] or not d["results"]:
                continue
            truth, ens = d["validation"]["truth"], {k: v["value"] for k, v in d["ensemble"].items()}
            ok = all(extract.compare_key(f, truth.get(f)) == extract.compare_key(f, ens.get(f))
                     for f in confianza.CLAVE_CRITICA + ("emisor", "direccion_emisor"))
            if d["validation"].get("items") is not None:
                ok = ok and confianza._norm(extract.glosa_text(d["validation"]["items"])) == \
                    confianza._norm(extract.glosa_text(d["items_ocr"]))
            casos.append((d["confidence_ocr"]["global"]["p"], ok))
        return confianza.calibracion(casos)

    def validate(self, sha, truth, chosen, reviewer, note="", background=False, items=None, regions=None, segundos=None, errores=None):
        d = self.document(sha)
        if not d or not d["results"]:
            raise ValueError("El documento no tiene resultados que validar")
        clean = {}
        for k, v in truth.items():
            if k not in extract.FIELDS:
                continue
            if v is None or not str(v).strip():
                clean[k] = None
                continue
            norm = extract.normalize(k, v)
            if norm is None:
                raise ValueError(f"Valor no interpretable en '{k}': {v}")
            clean[k] = norm
        previous = self.validation(sha)
        snapshot = (previous or {}).get("ensemble_at_review") or {k: v["value"] for k, v in d["ensemble"].items()}
        items_final = self._clean_items(items)
        regions_final = self._clean_regions(regions)
        chosen_ok = {k: v for k, v in (chosen or {}).items() if k in extract.FIELDS and v in d["results"]}
        # Registro de corrección: qué propuso el comité y qué hizo la persona (campos, líneas, texto, sugerencias, zonas)
        eventos = conocimiento.correcciones(d, clean, items_final if items_final is not None else d["items_ocr"], chosen_ok,
                                            regions_final, d["suggestions"], segundos)
        marcas = self._enriquecer_errores(d, clean, items_final if items_final is not None else d["items_ocr"], self._clean_errores(errores))
        eventos += [{**m, "tipo": "error_marcado", "tipo_error": m["tipo"]} for m in marcas]
        payload = {"truth": clean, "kind": d["kind"], "name": d["name"], "ensemble_at_review": snapshot, "note": str(note)[:1000],
                   "items": items_final, "regions": regions_final, "correcciones": eventos, "errores_marcados": marcas,
                   "resumen_correcciones": conocimiento.resumen_correcciones(eventos),
                   "chosen": chosen_ok}
        self.q("INSERT INTO validations(sha, ts, reviewer, data) VALUES(?,?,?,?)",
               (sha, time.time(), str(reviewer)[:100], json.dumps(payload, ensure_ascii=False)))
        self.diag.log_correcciones(sha, d["name"], str(reviewer)[:100], eventos)
        if payload["regions"] and clean.get("ruc_emisor") and extract.valid_ruc(clean["ruc_emisor"]):
            self.diag.set_template(clean["ruc_emisor"], payload["regions"])
            n = self._tocar_mismo_emisor(clean["ruc_emisor"])
            if n:
                self.actividad("reglas", f"Plantilla del emisor {clean['ruc_emisor']} actualizada: se recalcularon {n} factura(s) pendiente(s) del mismo emisor")
        self.actividad("revision", f"Factura «{d['name']}» revisada por {str(reviewer)[:40] or 'sin nombre'}")
        self.diag.event("validacion", sha=sha, corregidos=[k for k, v in clean.items()
                        if extract.compare_key(k, v) != extract.compare_key(k, snapshot.get(k))])
        if background:  # la web no espera: aprender crece con el número de validaciones
            threading.Thread(target=self.learn, daemon=True).start()
            return []
        return self.learn()

    @staticmethod
    def _clean_regions(regions):
        """Zonas marcadas por el revisor: {campo: {p: página, box: [x0, y0, x1, y1]}} en fracciones de la página."""
        out = {}
        for k, r in (regions or {}).items():
            try:
                p, box = int(r["p"]), [min(1.0, max(0.0, float(v))) for v in r["box"]]
            except (KeyError, TypeError, ValueError):
                raise ValueError("Zona no válida")
            if k in extract.FIELDS and p >= 1 and len(box) == 4 and box[0] < box[2] and box[1] < box[3]:
                out[k] = {"p": p, "box": [round(v, 4) for v in box]}
        return out

    def _segments(self, sha):
        out = {}
        for eid in self.results_for(sha)[0]:
            segs = (((self.diag.reading(sha, eid) or {}).get("resultado")) or {}).get("segments")
            if segs:
                out[eid] = segs
        return out

    def zona(self, sha, pedidos, segments=None):
        """Lee lo que hay dentro de zonas de la página. pedidos: {campo: {p, box}}. Devuelve, por campo,
        el texto que leyó cada motor dentro de la zona y el valor más votado (ya normalizado)."""
        from .diagnostics import _inside
        segments = segments if segments is not None else self._segments(sha)
        out = {}
        for field, r in self._clean_regions(pedidos).items():
            motores = {}
            for eid, segs in segments.items():
                found = [s for s in segs if _inside(s, r["p"], r["box"])]
                if found:
                    text = " ".join(row["text"].replace("   ", " ") for row in extract.group_rows(found))
                    motores[eid] = {"texto": text, "valor": extract.normalize(field, text)}
            votes = Counter()
            for eid, m in motores.items():
                if m["valor"] is not None:
                    votes[extract.compare_key(field, m["valor"])] += 1 + 0.1 * (self.registry[eid].prior if eid in self.registry else 0)
            best = None
            if votes:
                top = votes.most_common(1)[0][0]
                best = next(m["valor"] for m in motores.values() if m["valor"] is not None and extract.compare_key(field, m["valor"]) == top)
            out[field] = {"p": r["p"], "box": r["box"], "valor": best, "motores": motores}
        return out

    @staticmethod
    def _clean_items(items):
        """Líneas de detalle confirmadas por el revisor; la descripción se guarda tal cual la escribió."""
        if items is None:
            return None
        if not isinstance(items, list) or len(items) > 500:
            raise ValueError("Ítems no válidos")
        out = []
        for i in items:
            if not isinstance(i, dict):
                raise ValueError("Ítems no válidos")
            row = {k: (None if i.get(k) is None else extract.norm_nl(str(i[k]))) for k in ("cantidad", "unidad", "codigo", "descripcion", "valor_unitario", "importe")}
            if any(v is not None and len(v) > 5000 for v in row.values()):
                raise ValueError("Una descripción supera 5000 caracteres; no se recorta en silencio")
            if any((v or "").strip() for v in row.values()):  # una línea vacía no es una transacción
                out.append(row)
        return out

    def delete(self, sha=None, learning=False):
        """Quita facturas de la lista de trabajo. Lo aprendido se conserva: las facturas ya validadas dejan de
        verse y se borra su archivo original, pero se guardan su validación, las lecturas de cada motor y las
        reglas. Con learning=True se borra además todo el aprendizaje (reinicio completo)."""
        if learning:
            self.actividad("limpieza", "Aprendizaje reiniciado: se borró todo, incluidas validaciones y reglas (el historial de reglas se conserva)")
        elif sha:
            self.actividad("limpieza", "Una factura se quitó de la lista (su validación y lo aprendido se conservan)")
        else:
            self.actividad("limpieza", "Lista de facturas limpiada (lo aprendido se conserva)")
        kept = set() if learning else {r[0] for r in self.q("SELECT DISTINCT sha FROM validations")}
        if sha:
            shas = [sha]
        else:
            shas = {r[0] for r in self.q("SELECT sha FROM docs")}
            if learning:  # incluye lo que quedó guardado solo por haber sido validado
                for table in ("results", "marks", "validations"):
                    shas |= {r[0] for r in self.q(f"SELECT DISTINCT sha FROM {table}")}
        for s in shas:
            if s in kept:
                self.q("DELETE FROM docs WHERE sha=?", (s,))
            else:
                for table in ("docs", "results", "marks", "validations"):
                    self.q(f"DELETE FROM {table} WHERE sha=?", (s,))
                self.diag.forget(s)
            (self.dir / "files" / s).unlink(missing_ok=True)
            self.page_cache.pop(s, None)
        if sha is None:
            self.diag.forget(keep=kept, rules=learning)
        else:
            self.refresh_report()

    def learning_summary(self):
        n = self.q("SELECT COUNT(DISTINCT sha) FROM validations")[0][0]
        pares, _ = self.learned_corrections()
        return {"facturas_validadas": n, "reglas": len(self.diag.rules()["reglas"]), "plantillas": len(self.diag.templates()),
                "palabras_corregidas": len(pares), "codigos": len(self.learned_codes())}

    def wait(self):
        self.queue.join()
