"""Servidor local (solo 127.0.0.1) que sirve la web y la API. Sin dependencias web externas."""
import argparse
import io
import json
import os
import secrets
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import conocimiento, export, stats
from .core import Core
from .extract import CRITICAL, FIELDS
from .ingest import MAX_FILE_BYTES

ROOT = Path(__file__).resolve().parent.parent
OUTPUTS = ROOT / "outputs"


def save_output(blob, ext, tag=""):
    """Guarda la exportación en outputs/ con nombre de bitácora: procesamiento_AAAA-MM-DD_HH-MM-SS[_etiqueta].ext"""
    OUTPUTS.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
    path = OUTPUTS / f"procesamiento_{stamp}{'_' + tag if tag else ''}.{ext}"
    n = 1
    while path.exists():  # dos exportaciones en el mismo segundo no se pisan
        n += 1
        path = OUTPUTS / f"procesamiento_{stamp}{'_' + tag if tag else ''}_{n}.{ext}"
    path.write_bytes(blob)
    return path


def attachment(blob, ext, tag="", core=None):
    path = save_output(blob, ext, tag)
    if core:
        core.actividad("exportar", f"Exportado «{path.name}» (también guardado en la carpeta outputs)")
    return [("Content-Disposition", f"attachment; filename={path.name}")]
STATIC = {"/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css"), "/vigia.js": ("vigia.js", "text/javascript")}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self'; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


TRABAJOS = {}   # id → estado de una exportación en curso (barra de avance con tiempos)
_TRABAJOS_LOCK = threading.Lock()
FORMATOS = {"xlsx": ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ""),
            "csv": ("csv", "text/csv", ""), "json": ("json", "application/json", "feedback_modelos")}


def iniciar_exportacion(core, fmt):
    if fmt not in FORMATOS:
        raise ValueError("Formato de exportación no válido")
    job = {"id": uuid.uuid4().hex[:12], "fmt": fmt, "t0": time.time(), "fase": "Preparando", "hecho": 0, "total": 1, "estado": "en_curso",
           "fases": [], "blob": None, "nombre": None}
    with _TRABAJOS_LOCK:
        for k in [k for k, v in TRABAJOS.items() if time.time() - v["t0"] > 1800]:   # no se acumulan exportaciones viejas en memoria
            TRABAJOS.pop(k, None)
        TRABAJOS[job["id"]] = job

    def progreso(fase, hecho, total):
        ahora = time.time()
        if job["fase"] != fase:
            job["fases"].append({"fase": job["fase"], "segundos": round(ahora - job.get("t_fase", job["t0"]), 2)})
            job["t_fase"] = ahora
        job.update(fase=fase, hecho=hecho, total=max(1, total))

    def correr():
        try:
            ext, _mime, tag = FORMATOS[fmt]
            if fmt == "xlsx":
                blob = export.xlsx(core, progreso)
            elif fmt == "csv":
                blob = export.csv_bytes(core, progreso)
            else:
                progreso("Reuniendo datos de las facturas", 0, 1)
                blob = json.dumps(export.feedback_json(core), ensure_ascii=False, indent=1).encode("utf-8")
            progreso("Guardando en la carpeta outputs", 1, 1)
            path = save_output(blob, ext, tag)
            core.actividad("exportar", f"Exportado «{path.name}» ({round(len(blob) / 1024)} KB en {round(time.time() - job['t0'], 1)} s; también en la carpeta outputs)")
            job.update(blob=blob, nombre=path.name, estado="listo", fase="Listo", hecho=1, total=1)
            job["fases"].append({"fase": "Guardando en la carpeta outputs", "segundos": round(time.time() - job.get("t_fase", job["t0"]), 2)})
        except Exception as e:
            job.update(estado="error", error=f"{type(e).__name__}: {e}")
            core.diag.event("error_exportar", error=core.diag.error_info(e))
        finally:
            job["t1"] = time.time()
    threading.Thread(target=correr, daemon=True, name="exportar").start()
    return job["id"]


def estado_exportacion(job_id):
    j = TRABAJOS.get(job_id)
    if not j:
        return None
    fin = j.get("t1") or time.time()
    frac = j["hecho"] / j["total"] if j["estado"] == "en_curso" else 1.0
    seg = fin - j["t0"]
    return {"id": j["id"], "formato": j["fmt"], "estado": j["estado"], "fase": j["fase"], "hecho": j["hecho"], "total": j["total"],
            "segundos": round(seg, 1), "restante": round(seg * (1 - frac) / frac, 1) if 0.05 < frac < 1 else None,
            "fases": j["fases"], "error": j.get("error"), "nombre": j["nombre"], "kb": round(len(j["blob"]) / 1024) if j["blob"] else None}


def make_handler(core, token):
    class Handler(BaseHTTPRequestHandler):
        server_version = "FacturaOCR"

        def log_message(self, *args):
            pass  # no registrar nombres de archivo en consola

        def send(self, code, body, ctype="application/json", extra=()):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith(("text", "application/json")) else ""))
            self.send_header("Content-Length", str(len(body)))
            for k, v in (("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                         ("Content-Security-Policy", CSP), ("Referrer-Policy", "no-referrer"), *extra):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def guard(self, url):
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            if host not in ("127.0.0.1", "localhost"):  # evita DNS rebinding
                self.send(403, {"error": "Host no permitido"})
                return False
            if url.path.startswith("/api/"):
                given = self.headers.get("X-Token") or parse_qs(url.query).get("t", [""])[0]
                if not secrets.compare_digest(given, token):
                    self.send(403, {"error": "Sesión inválida: recarga la página"})
                    return False
            return True

        def do_GET(self):
            url = urlparse(self.path)
            if not self.guard(url):
                return
            self._url = url
            try:
                self.route_get(url.path)
            except Exception as e:
                core.diag.event("error_web", ruta=url.path.split("/")[1:3], error=core.diag.error_info(e))
                self.send(500, {"error": f"{type(e).__name__}: {e}"})

        def route_get(self, path):
            url = self._url   # la consulta (?id=, ?datos=) de esta petición
            if path == "/favicon.ico":   # sin icono: 204 en vez de 404 en la consola
                self.send_response(204); self.end_headers(); return
            if path == "/":
                html = (ROOT / "web" / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", token)
                return self.send(200, html.encode(), "text/html")
            if path in STATIC:
                name, ctype = STATIC[path]
                return self.send(200, (ROOT / "web" / name).read_bytes(), ctype)
            if path == "/api/progress":  # consulta barata para la barra de avance (sin recalcular la tabla)
                return self.send(200, {**core.progreso(), "rev": core.rev_user + core.rev_work})
            if path == "/api/state":
                docs, ranking = core.summary_cached()
                return self.send(200, {
                    "docs": docs, "ranking": ranking, "progress": core.progreso(), "notes": core.notes,
                    "fields": FIELDS, "critical": CRITICAL, "aprendizaje": core.learning_summary(),
                    "conocimiento": core.estado_conocimiento(),
                    "engines": [{"id": i, "label": e.label, "available": core.avail[i][0],
                                 "note": core.avail[i][1], "heavy": e.heavy, "kinds": sorted(e.kinds)}
                                for i, e in core.registry.items()]})
            parts = path.strip("/").split("/")
            if len(parts) == 3 and parts[1] == "doc":
                doc = core.document(parts[2], celdas=True)
                return self.send(200 if doc else 404, doc or {"error": "No existe"})
            if len(parts) == 4 and parts[1] == "page" and parts[3].isdigit():
                doc = core.q("SELECT kind FROM docs WHERE sha=?", (parts[2],))
                pages = core.pages(parts[2], doc[0][0]) if doc else []
                n = int(parts[3])
                if not 1 <= n <= len(pages):
                    return self.send(404, {"error": "Página no existe"})
                page = pages[n - 1]
                if page["image"] is None:
                    return self.send(200, {"text": "\n".join(
                        "   ".join("" if c is None else str(c) for c in row) for row in page.get("rows", []))
                        or "\n".join(s["t"] for s in page["native"])})
                buf = io.BytesIO()
                page["image"].save(buf, "JPEG", quality=85)
                return self.send(200, buf.getvalue(), "image/jpeg")
            if path == "/api/stats":
                return self.send(200, {**stats.compute(export._docs(core)[0]), "calibracion": core.calibration()})
            if path == "/api/diagnostico":
                analysis = core.analysis()
                analysis.pop("casos")
                analysis["carpeta"] = str(core.dir.resolve())
                return self.send(200, analysis)
            if path in ("/api/diagnostico_anonimo.zip", "/api/diagnostico_completo.zip"):
                full = path.endswith("completo.zip")
                blob = core.diag.bundle(core.analysis(), full)
                return self.send(200, blob, "application/zip",
                                 attachment(blob, "zip", "diagnostico_completo" if full else "diagnostico_anonimo", core))
            if path == "/api/actividad":
                return self.send(200, {"items": core.actividad_lista()})
            if path == "/api/descripcion":
                return self.send(200, core.descripcion_tendencia())
            if path == "/api/salud":
                return self.send(200, core.salud())
            if path == "/api/export_status":
                est = estado_exportacion(parse_qs(url.query).get("id", [""])[0])
                return self.send(200, est) if est else self.send(404, {"error": "Esa exportación ya no existe"})
            if path == "/api/export_file":
                j = TRABAJOS.get(parse_qs(url.query).get("id", [""])[0])
                if not j or j["estado"] != "listo":
                    return self.send(404, {"error": "La exportación no está lista"})
                return self.send(200, j["blob"], FORMATOS[j["fmt"]][1], [("Content-Disposition", f"attachment; filename={j['nombre']}")])
            if path == "/api/aprendizaje.zip":  # paquete portátil: ?datos=0 → solo reglas, plantillas y vocabulario
                datos = parse_qs(url.query).get("datos", ["1"])[0] != "0"
                blob = conocimiento.build(core, datos)
                return self.send(200, blob, "application/zip", attachment(blob, "zip", "aprendizaje" if datos else "aprendizaje_solo_reglas", core))
            if path == "/api/export.xlsx":
                blob = export.xlsx(core)
                return self.send(200, blob, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                 attachment(blob, "xlsx", core=core))
            if path == "/api/export.csv":
                blob = export.csv_bytes(core)
                return self.send(200, blob, "text/csv", attachment(blob, "csv", core=core))
            if path == "/api/export.json":
                blob = json.dumps(export.feedback_json(core), ensure_ascii=False, indent=1).encode("utf-8")
                return self.send(200, blob, "application/json", attachment(blob, "json", "feedback_modelos", core))
            self.send(404, {"error": "No existe"})

        def importar(self, blob):
            rep = conocimiento.importar(core, blob)
            core.actividad("reglas", f"Aprendizaje importado: {rep['validaciones']} revisiones, {rep['reglas']} reglas "
                           f"({rep['reglas_rechazadas']} rechazadas por empeorar lo validado), {rep['plantillas']} plantillas")
            return rep

        def do_POST(self):
            url = urlparse(self.path)
            if not self.guard(url):
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 <= length <= MAX_FILE_BYTES:
                    self.close_connection = True
                    return self.send(413, {"error": "Archivo supera 60 MB"})
                body = self.rfile.read(length)
                if url.path == "/api/aprendizaje_importar":  # el cuerpo es el .zip tal cual
                    return self.send(200, self.importar(body))
                if url.path == "/api/upload":
                    name = parse_qs(url.query).get("name", ["archivo"])[0]
                    return self.send(200, {"added": core.add(name, body)})
                data = json.loads(body or b"{}")
                if url.path == "/api/actividad":  # resumen de una carga que arma la página; solo tipos de carga
                    core.actividad("carga", data.get("texto", ""))
                    return self.send(200, {"ok": True})
                if url.path == "/api/export_start":
                    return self.send(200, {"id": iniciar_exportacion(core, data.get("formato"))})
                if url.path == "/api/process":
                    # siempre todos los motores disponibles: la web no puede elegir un subconjunto
                    shas = data.get("shas")
                    n = core.enqueue(shas, None, bool(data.get("force")),
                                     include_validated=bool(data.get("incluir_revisadas")) and bool(data.get("force")))  # solo «Reprocesar este»
                    en_curso = core.progress["total"] - core.progress["done"] - n
                    if not data.get("lote"):  # los lotes que la página manda mientras aún carga no llenan el registro de avisos
                        core.actividad("proceso", ("Procesamiento iniciado: " if en_curso <= 0 else f"Ya había un procesamiento en curso: se puso en cola detrás ({en_curso} tareas por terminar). ")
                                       + f"{n} tareas en cola" if n else "Procesar: no había nada pendiente")
                    return self.send(200, {"queued": n})
                if url.path == "/api/cancel":
                    core.cancel.set()
                    core.actividad("proceso", "Procesamiento cancelado por el usuario")
                    return self.send(200, {"ok": True})
                if url.path == "/api/validate":
                    t0 = time.perf_counter()
                    core.validate(data["sha"], data["truth"], data.get("chosen"), data.get("reviewer", ""),
                                  data.get("note", ""), background=True, items=data.get("items"), regions=data.get("regions"),
                                  segundos=data.get("segundos"))
                    return self.send(200, {"ok": True, "servidor_s": round(time.perf_counter() - t0, 3)})
                if url.path == "/api/error_pagina":  # la propia página avisa si algo falló al cargar o al usarse
                    core.diag.event("error_pagina", mensaje=str(data.get("mensaje", ""))[:300], donde=str(data.get("donde", ""))[:200],
                                    agente=str(data.get("agente", ""))[:120])
                    core.actividad("aviso", "La página tuvo un error al cargar: " + str(data.get("mensaje", ""))[:160] + " (Ctrl+F5; si sigue, avisar)")
                    return self.send(200, {"ok": True})
                if url.path == "/api/zona_tabla":
                    return self.send(200, core.zona_tabla(data["sha"], data["page"], data["box"]))
                if url.path == "/api/zona_celda":
                    return self.send(200, core.zona_celda(data["sha"], data["page"], data["box"], data["columna"]))
                if url.path == "/api/zona":
                    return self.send(200, {"zonas": core.zona(data["sha"], {data["field"]: {"p": data["page"], "box": data["box"]}})})
                if url.path == "/api/aprendizaje_respaldo":  # reincorporar el respaldo guardado fuera del proyecto
                    f = core.respaldo_dir and core.respaldo_dir / "conocimiento_actual.zip"
                    if not f or not f.exists():
                        return self.send(404, {"error": "No hay respaldo guardado"})
                    return self.send(200, self.importar(f.read_bytes()))
                if url.path == "/api/learn":
                    n = len(core.learn())
                    core.actividad("reglas", f"Búsqueda de mejoras: {n} regla(s) nueva(s)")
                    return self.send(200, {"reglas_nuevas": n})
                if url.path == "/api/rule_active":
                    core.diag.set_rule_active(data["patron"], data["campo"], data.get("activa") is True,
                                              str(data.get("motivo") or ""))
                    core.actividad("reglas", f"Regla de {data['campo']} {'activada' if data.get('activa') is True else 'desactivada'}")
                    core.refresh_report()
                    return self.send(200, {"ok": True})
                if url.path == "/api/forget_rule":
                    core.diag.forget_rule(data["patron"], data["campo"], str(data.get("motivo") or ""))
                    core.actividad("reglas", f"Regla de {data['campo']} eliminada")
                    core.refresh_report()
                    return self.send(200, {"ok": True})
                if url.path == "/api/delete":
                    if not data.get("sha") and data.get("all") is not True:
                        return self.send(400, {"error": "Indica qué borrar"})
                    if data.get("learning") is True:  # antes de borrar todo lo aprendido se guarda una copia de seguridad
                        blob = conocimiento.build(core, True)
                        copia = save_output(blob, "zip", "respaldo_antes_de_reiniciar")
                        core.respaldar("antes_de_reiniciar")
                        core.actividad("limpieza", f"Copia de seguridad del aprendizaje guardada en «{copia.name}» antes de reiniciar")
                    core.delete(data.get("sha"), learning=data.get("learning") is True)
                    return self.send(200, {"ok": True})
                self.send(404, {"error": "No existe"})
            except (ValueError, KeyError) as e:
                self.send(400, {"error": str(e)})
            except Exception as e:
                core.diag.event("error_web", ruta=url.path, error=core.diag.error_info(e))
                self.send(500, {"error": f"{type(e).__name__}: {e}"})

    return Handler


def preparar_rendimiento(config):
    """El OCR usa todos los núcleos: se le deja uno libre y se baja la prioridad del proceso para que el equipo
    (y el navegador) sigan respondiendo durante un lote grande. «hilos_ocr» en config.json lo cambia."""
    n = os.cpu_count() or 2
    hilos = int(config.get("hilos_ocr") or (n - 1 if n > 2 else n))
    for var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ.setdefault(var, str(max(1, hilos)))
    try:
        if sys.platform == "win32":
            import ctypes
            k = ctypes.windll.kernel32
            k.SetPriorityClass(k.GetCurrentProcess(), 0x4000)  # BELOW_NORMAL_PRIORITY_CLASS
        else:
            os.nice(5)
    except Exception:
        pass


def load_config():
    path = ROOT / "config.json"
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}


class LocalServer(ThreadingHTTPServer):
    # En Windows, SO_REUSEADDR deja que dos procesos compartan el puerto sin avisar
    allow_reuse_address = sys.platform != "win32"


def serve(core, port):
    token = secrets.token_urlsafe(24)
    return LocalServer(("127.0.0.1", port), make_handler(core, token))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Factura OCR local")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--carpeta", help="Procesa una carpeta en lote y escribe el Excel (sin web)")
    ap.add_argument("--salida", help="Archivo de salida (por defecto outputs/procesamiento_<fecha>.xlsx)")
    args = ap.parse_args(argv)
    config = load_config()
    preparar_rendimiento(config)
    core = Core(args.data, config)
    # el aprendizaje se respalda FUERA de la carpeta del proyecto: se puede actualizar o borrar el proyecto sin perderlo
    core.respaldo_dir = Path(config.get("carpeta_conocimiento") or Path.home() / "ocr_facturas_conocimiento")
    if args.carpeta:
        files = [p for p in sorted(Path(args.carpeta).rglob("*")) if p.is_file()]
        if not files:
            sys.exit("La carpeta no tiene archivos")
        added = [a for p in files if p.stat().st_size <= MAX_FILE_BYTES for a in core.add(p.name, p.read_bytes())]
        core.enqueue([a["sha"] for a in added])
        core.wait()
        blob = export.xlsx(core)
        if args.salida:
            out = Path(args.salida)
            out.write_bytes(blob)
        else:
            out = save_output(blob, "xlsx")
        print(f"{len(added)} documentos -> {out} (errores de motor: {core.progress['errors']})")
        return
    try:
        server = serve(core, args.port)
    except OSError:
        server = serve(core, 0)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Factura OCR en {url}\nCierra esta ventana o pulsa Ctrl+C para detener.")
    if not args.no_browser:
        threading.Timer(0.8, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
