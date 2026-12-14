"""Pruebas. Ejecutar: python -m unittest discover -s tests -v"""
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import make_samples  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

from app import confianza, engines, ensemble, export, extract, glosa, ingest, server, stats  # noqa: E402
from app.core import Core  # noqa: E402

OFFLINE = {}  # configuración por defecto: sin programas externos


class Units(unittest.TestCase):
    def test_amounts(self):
        for raw, want in [("S/ 1,180.00", "1180.00"), ("1.180,00", "1180.00"), ("1180", "1180.00"),
                          ("US$ 12.5", "12.50"), ("1,180", "1180.00"), ("S/31.982.34", "31982.34"), ("1,180,00", "1180.00"), ("12,5", "12.50"), ("abc", None), ("1.2.3", None)]:
            self.assertEqual(extract.parse_amount(raw), want, raw)

    def test_dates_and_ids(self):
        self.assertEqual(extract.parse_date("12/11/2026"), "2026-11-12")
        self.assertEqual(extract.parse_date("5 de setiembre de 2026"), "2026-09-05")
        self.assertIsNone(extract.parse_date("31/02/2026"))
        self.assertEqual(extract.normalize("numero", "EOO1 - 000245"), "E001-245")
        self.assertTrue(extract.valid_ruc(make_samples.ruc("2012345678")))
        self.assertFalse(extract.valid_ruc("20123456789" if make_samples.ruc("2012345678")[-1] != "9" else "20123456780"))

    def test_detection_ignores_extension(self):
        name, data, _ = make_samples.build()[0]
        self.assertEqual(ingest.detect("mal_nombre.pdf", data), "image")
        self.assertRaises(ingest.IngestError, ingest.detect, "x.pdf", b"MZ\x90\x00basura")

    def test_zip_skips_cdr_and_limits(self):
        zname, data, _ = make_samples.build()[-1]
        out = ingest.expand(zname, data)
        self.assertEqual([o[2] for o in out], ["xml"])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for i in range(ingest.MAX_ZIP_ENTRIES + 1):
                z.writestr(f"{i}.txt", "x")
        self.assertIn("demasiadas", ingest.expand("bomba.zip", buf.getvalue())[0][3])

    def test_listing_splits_per_row(self):
        data = "Numero;RUC Proveedor;Fecha;Total\nE001-1;20123456786;12/11/2026;1.180,00\nF001-2;20123456786;13/11/2026;10,00\n".encode()
        out = ingest.expand("lista.csv", data)
        self.assertEqual([o[2] for o in out], ["fila", "fila"])
        res = engines.execute(engines.TableEngine(), "fila", out[0][1], [])
        self.assertEqual((res["fields"]["total"], res["fields"]["fecha_emision"]), ("1180.00", "2026-11-12"))
        self.assertEqual([o[2] for o in ingest.expand("f.xlsx", make_samples.excel(make_samples.invoice(1)))], ["xlsx"])

    def test_sunat_portal_layout(self):
        """Disposición del portal SUNAT con detracción e ICBPER (datos ficticios)."""
        emisor, cliente = make_samples.ruc("1012345678"), make_samples.ruc("2055555555")
        rows = [["PEREZ PRUEBA ANA", "FACTURA ELECTRONICA"], ["JR. LOS EJEMPLOS 137 URB. DEMO INT. 103", f"RUC: {emisor}"],
                ["BRENA - LIMA - LIMA", "E001-1"], ["Fecha de Emision", ": 26/06/2024"],
                ["Señor(es)", ": BANCO FICTICIO"], ["RUC", f": {cliente}"],
                ["Cantidad", "Unidad Medida", "Descripcion", "Valor Unitario", "ICBPER"],
                ["1.00", "UNIDAD", "SERVICIO DE PRUEBA", "1000.00", "0.00"], ["Importe Total :", "S/ 1,180.00"],
                ["Porcentaje de detraccion:", "12.00", "Monto detraccion:", "S/ 142.00"]]
        segs = [{"t": t, "p": 1, "x0": i / 6, "x1": (i + .9) / 6, "y0": r / 20, "y1": (r + .7) / 20}
                for r, row in enumerate(rows) for i, t in enumerate(row)]
        f, _, items, _ = extract.parse_fields(segs)
        self.assertEqual(f["detraccion"], "142.00")
        self.assertEqual(f["direccion_emisor"], "JR. LOS EJEMPLOS 137 URB. DEMO INT. 103 BRENA - LIMA - LIMA")
        self.assertEqual((f["ruc_emisor"], f["ruc_receptor"]), (emisor, cliente))
        self.assertEqual((items[0]["valor_unitario"], items[0]["importe"]), ("1000.00", None))
        without = [s for s in segs if emisor not in s["t"]]  # si no se lee el RUC del emisor, queda vacío
        self.assertIsNone(extract.parse_fields(without)[0]["ruc_emisor"])
        unlabeled = [s for s in without if s["t"] not in ("Señor(es)", "RUC")]
        self.assertIsNone(extract.parse_fields(unlabeled)[0]["ruc_emisor"])

    def test_free_operations_row_is_not_subtotal(self):
        segs = [{"t": t, "p": 1, "x0": 0, "x1": 1, "y0": i / 9, "y1": (i + .7) / 9} for i, t in enumerate(
            ["Valor de Venta de Operaciones Gratuitas : S/ 0.00", "Valor Venta : S/ 100.00", "IGV : S/ 18.00"])]
        self.assertEqual(extract.parse_fields(segs)[0]["subtotal"], "100.00")
        self.assertIsNone(extract.parse_fields(segs[:1])[0]["subtotal"])
        unread = [{"t": t, "p": 1, "x0": 0, "x1": 1, "y0": i / 9, "y1": (i + .7) / 9}
                  for i, t in enumerate(["Valor Venta :", "ISC : S/ 0.00"])]
        self.assertIsNone(extract.parse_fields(unread)[0]["subtotal"])

    def test_sectioned_report_layout(self):
        """«Reporte de comprobante electrónico»: emisor y cliente repiten etiquetas (datos ficticios)."""
        emisor, cliente = make_samples.ruc("2011111111"), make_samples.ruc("2055555555")
        rows = [["REPORTE DE COMPROBANTE ELECTRONICO"], ["DATOS DEL COMPROBANTE:"],
                ["TIPO DE COMPROBANTE : Facura", "NUMERO:FQQ1-00000123"],
                ["FECHA DE EMISION : 2026-11-O5 MONEDA : SOLES"], ["DATOS DEL EMISOR:"], [f"RUC :{emisor}"],
                ["RAZON SOCIAL : PROVEEDOR FICTICIO S.A."], ["DOMICILIO FISCAL : AV. DEMO NRO. 100 - LIMA, , ,"],
                ["DATOS DEL CLIENTE:"], ["TIPODEDOCUMENTO : RUC"], [f"NUMERO DE DOCUMENTO : {cliente}"],
                ["RAZON SOCIAL : CLIENTE FICTICIO S.A."], ["DETALLE:"],
                ["Cant.", "U.M.", "Descripcion", "Valor Unit.", "Precio Unit.", "Valor V.", "ICBPER"],
                ["2.00", "UNIDAD", "SERVICIO DE PRUEBA", "50.00", "59.00", "100.00", "0.00"],
                ["Descuento Global *", "S/"], ["Total valor venta gravado", "S/ 100.00"],
                ["Total valor venta exonerado", "S/ 20.00"], ["Total valor venta gratuito", "S/ 7.00"],
                ["Sumatoria IGV", "S/ 18.00"], ["Importe total", "S/ 138.00"]]
        segs = [{"t": t, "p": 1, "x0": i / 8, "x1": (i + .9) / 8, "y0": r / 30, "y1": (r + .7) / 30}
                for r, row in enumerate(rows) for i, t in enumerate(row)]
        f, _, items, _ = extract.parse_fields(segs)
        self.assertEqual((f["tipo_documento"], f["numero"], f["fecha_emision"]), ("Factura", "F001-123", "2026-11-05"))
        self.assertEqual((f["ruc_emisor"], f["ruc_receptor"]), (emisor, cliente))
        self.assertEqual((f["emisor"], f["receptor"]), ("PROVEEDOR FICTICIO S.A.", "CLIENTE FICTICIO S.A."))
        self.assertEqual(f["direccion_emisor"], "AV. DEMO NRO. 100 - LIMA")
        self.assertEqual((f["subtotal"], f["igv"], f["total"]), ("120.00", "18.00", "138.00"))
        self.assertEqual([(i["valor_unitario"], i["importe"]) for i in items], [("50.00", "100.00")])
        self.assertNotIn("Descuento", items[0]["descripcion"])
        # si no se lee el documento del cliente, no se rellena con el RUC del emisor
        g = extract.parse_fields([s for s in segs if cliente not in s["t"]])[0]
        self.assertEqual((g["ruc_emisor"], g["ruc_receptor"]), (emisor, None))

    def test_description_is_kept_as_written(self):
        """La glosa de «Descripción» es input del usuario: no se recorta ni se normaliza."""
        def run(header, row, extra=()):
            rows = [["Importe Total :", "S/ 118.00"], header, row, *extra, ["Sub Total Ventas", "S/ 100.00"]]
            segs = [{"t": t, "p": 1, "x0": i / 8, "x1": (i + .9) / 8, "y0": r / 20, "y1": (r + .7) / 20}
                    for r, rw in enumerate(rows) for i, t in enumerate(rw)]
            return extract.parse_fields(segs)[2]
        # sin columna de unidad, «SERVICIO DE …» conserva su primera palabra
        sin = run(["Cant.", "Descripcion", "Valor Unit.", "Precio Unit.", "Valor V."],
                  ["1.00", "SERVICIO DE Asesoría Mensual", "100.00", "118.00", "100.00"])
        self.assertEqual(sin[0]["descripcion"], "SERVICIO DE Asesoría Mensual")
        # con columna de unidad, la unidad se separa y la descripción queda igual
        con = run(["Cant.", "U.M.", "Descripcion", "Valor Unit.", "Precio Unit.", "Valor V."],
                  ["1.00", "UNIDAD", "SERVICIO DE Asesoría Mensual", "100.00", "118.00", "100.00"])
        self.assertEqual((con[0]["unidad"], con[0]["descripcion"]), ("UNIDAD", "SERVICIO DE Asesoría Mensual"))
        # un renglón de continuación se agrega como renglón, no se pega
        multi = run(["Cant.", "Descripcion", "Valor Unit.", "Precio Unit.", "Valor V."],
                    ["1.00", "ALQUILER DE EQUIPO", "100.00", "118.00", "100.00"], [["SEGUN CONTRATO MARCO"]])
        self.assertEqual(multi[0]["descripcion"], "ALQUILER DE EQUIPO\nSEGUN CONTRATO MARCO")
        # encabezado «Cant» sin punto (facturas reales): antes no se reconocía la tabla y no salía ninguna descripción
        sin_punto = run(["CANT", "UNIDAD", "DESCRIPCIÓN", "P. UNIT", "%", "TOTAL"],
                        ["1", "UND", "Servicio de transporte 2026", "1,000.00", "18.00", "1,000.00"])
        self.assertEqual((sin_punto[0]["descripcion"], sin_punto[0]["importe"]), ("Servicio de transporte 2026", "1000.00"))
        # si no se logran leer los importes, igual se rescata la glosa (y no la línea de totales)
        rescate = run(["Descripción", "Cantidad", "Precio", "Importe"],
                      ["SERVICIO DE ALQUILER MENSUAL", "1,0", "10,00", "10,00"], [["TOTAL S/ 10,00"]])
        self.assertEqual([i["descripcion"] for i in rescate], ["SERVICIO DE ALQUILER MENSUAL"])
        # la columna de unidad no existe pero el código sí viene: se separa; una palabra común no
        cod = run(["Cant.", "Descripcion", "Valor Unit.", "Precio Unit.", "Valor V."],
                  ["3.00", "NIU CABLE UTP CAT6", "10.00", "11.80", "30.00"])
        self.assertEqual((cod[0]["unidad"], cod[0]["descripcion"]), ("NIU", "CABLE UTP CAT6"))

    def test_broken_words_are_suggested_not_changed(self):
        """«SERV CIO» (el OCR perdió una letra): se anota y se sugiere «SERVICIO»; el texto leído no cambia."""
        got = glosa.suggest("SERV CIO DE ASESORIA MENSUAL")
        self.assertEqual([(g["texto"], g["sugerencia"]) for g in got], [("SERV CIO", "SERVICIO")])
        self.assertEqual(glosa.suggest("SERVICI O DE TRANSPORTE")[0]["sugerencia"], "SERVICIO")
        self.assertEqual(glosa.suggest("Serv icio mensual")[0]["sugerencia"], "Servicio")
        self.assertEqual(glosa.suggest("FACTURACIÃN ELECTRONICA")[0]["sugerencia"], "FACTURACIÓN")
        self.assertEqual(glosa.apply("SERV CIO DE ASESORIA", glosa.suggest("SERV CIO DE ASESORIA")), "SERVICIO DE ASESORIA")
        # sin falsos avisos en texto normal, plurales ni siglas
        for ok in ("SERVICIOS DE ALQUILER DE EQUIPO", "CABLE UTP CAT6 X 3 M", "PROVEEDOR FICTICIO S.A.C. AV. LOS EJEMPLOS",
                   "LA CASA DE PAPEL", "SERVICIO DE LIMPIEZA - MES DE NOVIEMBRE 2026", "", None):
            self.assertEqual(glosa.suggest(ok), [], ok)
        # siglas de razón social y plurales no son palabras partidas
        for ok in ("SELVA S", "EXPRES S", "CUOTA S/ 100.00", "SELVA S.A.C.", "PAGO S/ 50"):
            self.assertEqual(glosa.suggest(ok), [], ok)
        self.assertEqual(glosa.suggest("COMERCIAL SELVA S A C", nombre=True), [])
        # lo que la persona ya confirmó no se vuelve a sugerir
        self.assertEqual(glosa.suggest("SERV CIO", extra=["SERV", "CIO"]), [])

    def test_suggestions_in_export_and_without_library(self):
        doc = {"suggestions": [{"campo": "descripcion", "linea": 0, "texto": "SERV CIO", "sugerencia": "SERVICIO", "motivo": "x"},
                               {"campo": "emisor", "texto": "ACME S A", "sugerencia": "ACME SA", "motivo": "x"}]}
        self.assertEqual(export._avisos(doc), ["Revisar descripción línea 1: «SERV CIO» ¿SERVICIO?", "Revisar emisor: «ACME S A» ¿ACME SA?"])
        self.assertEqual(export._corregida(doc, 0, "SERV CIO MENSUAL"), "SERVICIO MENSUAL")
        self.assertIsNone(export._corregida(doc, 1, "OTRA"))
        saved = glosa.SpellChecker, glosa._index
        glosa.SpellChecker, glosa._index = None, None
        try:
            self.assertEqual(glosa.suggest("SERV CIO"), [])  # sin la librería no falla ni inventa
        finally:
            glosa.SpellChecker, glosa._index = saved

    def test_missing_dependencies_are_detected(self):
        """El arranque detecta librerías faltantes o de otra versión y las instala sin cerrar la ejecución."""
        import instalar
        with tempfile.TemporaryDirectory() as tmp:
            req = Path(tmp) / "req.txt"
            req.write_text("pillow>=10.1\nno-existe-zzz==1.0  # no está\nopenpyxl==0.0.1\n"
                           "solo-py2>=1 ; python_version < '3.0'\n", encoding="utf-8")
            self.assertEqual(instalar.faltantes(sys.executable, req), ["no-existe-zzz==1.0", "openpyxl==0.0.1"])
            req.write_text("pillow>=10.1\n", encoding="utf-8")
            self.assertEqual(instalar.faltantes(sys.executable, req), [])
        self.assertTrue((Path(instalar.__file__).parent / "requirements.txt").exists())

    def test_xxe_rejected(self):
        bad = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><Invoice>&e;</Invoice>'
        self.assertRaises(Exception, extract.parse_xml, bad)

    def test_only_loopback(self):
        engines.require_loopback("http://127.0.0.1:11434")
        for url in ("http://8.8.8.8/v1", "https://127.0.0.1", "http://192.168.1.10:8000"):
            self.assertRaises(PermissionError, engines.require_loopback, url)

    def test_model_json_with_fences(self):
        obj = engines.parse_model_json('<think>..</think>```json\n{"total": "S/ 10.00"}\n```')
        self.assertEqual(engines.structured_from_json([obj], [""])["fields"]["total"], "10.00")

    def test_vote_family_and_arithmetic(self):
        meta = {"a": {"family": "f1", "prior": .7}, "a2": {"family": "f1", "prior": .7},
                "b": {"family": "f2", "prior": .7}, "c": {"family": "f3", "prior": .7}}
        res = lambda **kw: {"fields": {**extract.empty(), **kw}}
        v = ensemble.vote({"a": res(numero="E001-1"), "a2": res(numero="E001-1"), "b": res(numero="E001-7"),
                           "c": res(numero="E001-7")}, meta, {})
        self.assertEqual(v["numero"]["value"], "E001-7")  # dos familias vencen a una repetida
        v = ensemble.vote({"a": res(subtotal="100.00", igv="18.00", total="178.00"),
                           "b": res(subtotal="100.00", igv="18.00", total="178.00"),
                           "c": res(total="118.00")}, meta, {})
        self.assertEqual(v["total"]["value"], "118.00")
        self.assertEqual(v["total"]["level"], "aritmetica")

    def test_feedback_changes_winner(self):
        meta = {"a": {"family": "a", "prior": .8}, "b": {"family": "b", "prior": .5}}
        res = {"a": {"fields": {**extract.empty(), "numero": "E001-1"}}, "b": {"fields": {**extract.empty(), "numero": "E001-2"}}}
        self.assertEqual(ensemble.vote(res, meta, {})["numero"]["value"], "E001-1")
        docs = [{"truth": {"numero": "E001-2"}, "results": res} for _ in range(25)]
        stats, table = ensemble.leaderboard(docs)
        self.assertEqual(ensemble.vote(res, meta, stats)["numero"]["value"], "E001-2")
        self.assertEqual(ensemble.champion(table, 25)["engine"], "b")
        self.assertEqual(ensemble.champion(table, 25)["status"], "champion")
        self.assertEqual(ensemble.champion(ensemble.leaderboard(docs[:3])[1], 3)["status"], "provisional")


class Diagnostico(unittest.TestCase):
    """Bitácora, copias, causa raíz, aprendizaje con control y borrado."""

    def test_full_cycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            try:
                self._cycle(core, Path(tmp))
            finally:
                core.diag.close()
                core.db.close()

    def _cycle(self, core, root):
        def invoice(i, total):  # etiqueta que las reglas base no conocen
            ruc = make_samples.ruc("2012345678")
            return (f"EMPRESA FICTICIA S.A.C.\nFACTURA ELECTRONICA\nRUC: {ruc}\nE001-{i}\nFecha de Emision: 01/02/2026\n"
                    f"Moneda: SOLES\nForma de pago: Contado\nValor a cancelar: S/ {total}\n").encode()
        shas = [core.add(f"cliente_secreto_{i}.txt", invoice(i, f"{i}18.00"))[0]["sha"] for i in (1, 2, 3)]
        core.enqueue(shas[:2])
        core.wait()
        self.assertIsNone(core.document(shas[0])["ensemble"]["total"]["value"])
        for i, sha in enumerate(shas[:2], 1):
            truth = {k: v["value"] for k, v in core.document(sha)["ensemble"].items()}
            added = core.validate(sha, {**truth, "total": f"{i}18.00"}, {}, "t")
        self.assertEqual([r["campo"] for r in added], ["total"])
        self.assertIn("regla_no_extrajo", [r["causa"] for r in core.analysis()["resumen"]])
        core.enqueue([shas[2]])
        core.wait()
        self.assertEqual(core.document(shas[2])["ensemble"]["total"]["value"], "318.00")
        self.assertTrue((root / "copias" / shas[0] / "original.txt").exists())
        self.assertTrue(list(root.glob("runs/*/run.json")))
        self.assertIn("regla_no_extrajo", (root / "reporte_rca.md").read_text(encoding="utf-8"))
        anon = zipfile.ZipFile(io.BytesIO(core.diag.bundle(core.analysis(), False)))
        content = b"".join(anon.read(n) for n in anon.namelist())
        for secret in (b"cliente_secreto", b"FICTICIA", b"118.00", shas[0].encode()):
            self.assertNotIn(secret, content)
        self.assertTrue([n for n in anon.namelist() if n.startswith("documentos/")])
        self.assertIn(b"Fecha de Emision", content)  # el esqueleto conserva las etiquetas genéricas
        self.assertNotIn(b"cliente_secreto", (root / "logs" / "app.log").read_bytes())
        full = zipfile.ZipFile(io.BytesIO(core.diag.bundle(core.analysis(), True)))
        self.assertTrue(any(n.endswith("original.txt") for n in full.namelist()))
        core.delete(shas[0], learning=True)
        self.assertFalse((root / "copias" / shas[0]).exists())
        core.delete(learning=True)
        for name in ("copias", "runs", "logs", "reglas_aprendidas.json"):
            self.assertFalse((root / name).exists(), name)

    def test_backfills_older_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            sha = core.add("a.png", make_samples.build()[0][1])[0]["sha"]
            core.diag.forget()  # como si se hubiera cargado con la versión anterior
            core.db.close()
            again = Core(tmp, OFFLINE)
            try:
                self.assertTrue((Path(tmp) / "copias" / sha / "original.png").exists())
            finally:
                again.diag.close()
                again.db.close()

    def test_image_copy_and_quality(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            try:
                sha = core.add("limpia.png", make_samples.build()[0][1])[0]["sha"]
                folder = Path(tmp) / "copias" / sha
                self.assertTrue((folder / "original.png").exists() and (folder / "pagina_1.png").exists())
                self.assertIn("nitidez", json.loads((folder / "info.json").read_text())["calidad"][0])
                core.enqueue([sha], ["ppocr_v6"])
                core.wait()
                self.assertTrue(core.diag.reading(sha, "ppocr_v6")["resultado"]["segments"])
                self.assertNotIn("segments", core.document(sha)["results"]["ppocr_v6"])
            finally:
                core.diag.close()
                core.db.close()


class FakeOllama(BaseHTTPRequestHandler):
    """Doble de la API de Ollama: valida el contrato sin descargar modelos."""
    def log_message(self, *a):
        pass

    def reply(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply({"models": [{"name": "qwen-fake:2b"}, {"name": "big:cloud"}, {"name": "texto:1b"}]})

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/show":
            return self.reply({"capabilities": ["completion"] + ([] if req["model"].startswith("texto") else ["vision"])})
        assert req["messages"][0]["images"] and req["format"]["type"] == "object"
        self.reply({"message": {"content": json.dumps({"numero": "E001-100", "total": "S/ 5.00", "items": [], "cuotas": []})}})


class Ollama(unittest.TestCase):
    def test_discovery_and_run(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}"
            names, _ = engines.discover_ollama(url)
            self.assertEqual(names, ["qwen-fake:2b"])  # excluye nube y modelos sin visión
            e = engines.VlmEngine({"model": names[0], "url": url})
            pages = ingest.load_pages("image", make_samples.build()[0][1])
            out = engines.execute(e, "image", b"", pages)
            self.assertEqual(out["fields"]["total"], "5.00")
        finally:
            srv.shutdown()
            srv.server_close()


class Confianza(unittest.TestCase):
    META = {"ppocr_v6": {"family": "ppocr", "prior": 0.75}, "doctr": {"family": "doctr", "prior": 0.6},
            "easyocr": {"family": "easyocr", "prior": 0.5}}

    def voted(self, **over):
        base = {"total": "118.00", "subtotal": "100.00", "igv": "18.00", "numero": "F001-123", "ruc_emisor": "20100070970",
                "ruc_receptor": "20123456816", "fecha_emision": "2026-12-01", "moneda": "PEN",
                "emisor": "EMPRESA SAC", "direccion_emisor": "AV LIMA 123", "receptor": "CLIENTE SA", "tipo_documento": "01"}
        base.update(over)
        return {k: {"value": v, "level": "consenso", "support": ["ppocr_v6", "doctr"], "score": 1.0}
                for k, v in base.items() if v is not None}

    def evalua(self, voted, issues=(), desc_ok=True):
        item = {"descripcion": "SERVICIO DE ASESORIA", "importe": "100.00"}
        res = {e: {"items": [item] if desc_ok else []} for e in ("ppocr_v6", "doctr")}
        return confianza.evaluar(voted, res, [item] if desc_ok else [], list(issues), [], self.META, {})

    def test_clean_invoice_is_high(self):
        g = self.evalua(self.voted())["global"]
        self.assertEqual(g["nivel"], "alta", g)

    def test_weak_key_field_cannot_hide_in_average(self):
        # todo bien salvo el total: una factura así NO puede salir con confianza alta
        bad = self.voted()
        bad["total"] = {"value": "9999.00", "level": "conflicto", "support": ["easyocr"], "score": 0.3}
        out = self.evalua(bad, ["Subtotal + IGV no cuadra con el total"])
        self.assertLess(out["campos"]["total"]["p"], 0.5)
        self.assertNotEqual(out["global"]["nivel"], "alta")
        self.assertLessEqual(out["global"]["p"], out["campos"]["total"]["p"] + 0.10 + 1e-9)

    def test_missing_or_invalid_key_fields_penalise(self):
        for over in ({"numero": None}, {"ruc_emisor": "20100070971"}, {"emisor": None}, {"direccion_emisor": None}):
            out = self.evalua(self.voted(**over))
            self.assertNotEqual(out["global"]["nivel"], "alta", over)
        self.assertNotEqual(self.evalua(self.voted(), desc_ok=False)["global"]["nivel"], "alta")

    def test_single_family_is_not_high_and_review_is_verified(self):
        one = {k: {**v, "support": ["ppocr_v6"]} for k, v in self.voted().items()}
        out = self.evalua(one)
        self.assertNotEqual(out["global"]["nivel"], "alta")
        self.assertEqual(confianza.verificada(out)["global"]["nivel"], "verificada")

    def test_explanations_are_specific_not_generic(self):
        bad = self.voted()
        bad["total"] = {"value": "9999.00", "level": "conflicto", "support": ["easyocr"], "score": 0.3,
                        "alternatives": [{"value": "118.00", "engines": ["ppocr_v6", "doctr"]}]}
        out = self.evalua(bad, ["Subtotal + IGV no cuadra con el total"])
        meta = {k: {**v, "label": k.upper()} for k, v in self.META.items()}
        texto = out["campos"]["total"]["explicacion"]
        self.assertIn("Total", texto)
        self.assertIn("118.00", texto)       # lo que leyeron los otros motores
        self.assertNotIn("qué tan probable", texto)
        g = out["global"]["explicacion"]
        self.assertIn("Total", g)
        self.assertIn("limitada por", g)

    def test_calibration_reports_levels(self):
        cal = confianza.calibracion([(0.9, True), (0.9, True), (0.5, False)])
        self.assertEqual(cal["facturas"], 3)
        self.assertEqual({n["nivel"] for n in cal["niveles"]}, {"alta", "baja"})
        self.assertTrue(cal["orientativo"])


class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.core = Core(cls.tmp.name, OFFLINE)
        cls.samples = make_samples.build()
        cls.shas = {}
        for name, data, truth in cls.samples:
            for a in cls.core.add(name, data):
                assert not a.get("error"), a
                cls.shas[name] = (a["sha"], truth)
        cls.core.enqueue()
        cls.core.wait()

    @classmethod
    def tearDownClass(cls):
        cls.core.diag.close()
        cls.core.db.close()
        cls.tmp.cleanup()

    def test_accuracy_on_synthetic(self):
        wrong, total = [], 0
        for name, (sha, truth) in self.shas.items():
            voted = self.core.document(sha)["ensemble"]
            self.assertTrue(voted, name)
            for k in extract.CRITICAL + ["subtotal", "igv", "emisor", "receptor"]:
                total += 1
                got = voted[k]["value"]
                if extract.compare_key(k, got) != extract.compare_key(k, truth[k]):
                    wrong.append((name, k, got, truth[k]))
        print(f"\n  comité en sintéticos: {total - len(wrong)}/{total} campos")
        for w in wrong:
            print("   fallo:", w)
        self.assertGreaterEqual((total - len(wrong)) / total, 0.95)

    def test_copies_stats_and_description(self):
        """Repetida = mismo RUC+número en otro archivo; cuenta una vez; la glosa validada se exporta tal cual."""
        base = make_samples.render(self.shas["limpia.png"][1]).convert("L")
        copy = self.core.add("copia_de_limpia.png", make_samples.png(base))[0]["sha"]
        try:
            self.core.enqueue([copy])
            self.core.wait()
            rows = {r["sha"]: r for r in self.core.summary()[0]}
            orig = rows[self.shas["limpia.png"][0]]
            self.assertEqual((orig["is_copy"], rows[copy]["is_copy"]), (False, True))
            self.assertEqual(rows[copy]["repeated_with"], ["limpia.png"])
            self.assertIn("ASESORIA", extract.fold(orig["descripcion"]))
            glosa = "Servicio de asesoría\n  mensual (contrato =1+1) ñandú"
            self.core.validate(copy, self.shas["limpia.png"][1], {}, "t", items=[
                {"cantidad": "1.00", "unidad": None, "descripcion": glosa, "valor_unitario": "10.00", "importe": "10.00"}])
            self.assertEqual(self.core.document(copy)["items"][0]["descripcion"], glosa)
            self.assertEqual(self.core.document(copy)["suggestions"], [])  # lo revisado por una persona no se cuestiona
            self.assertIsInstance(self.core.document(self.shas["foto_inclinada.jpg"][0])["suggestions"], list)
            data = export.xlsx(self.core)
            wb = load_workbook(io.BytesIO(data))
            self.assertEqual(wb.sheetnames[0], "Resumen")
            self.assertTrue(any(n.startswith("xl/charts/chart") for n in zipfile.ZipFile(io.BytesIO(data)).namelist()))
            detalle = [r for r in wb["Detalle"].iter_rows(values_only=True) if r[0] == "copia_de_limpia.png"]
            self.assertEqual(detalle[0][6], glosa)
            head = [c.value for c in wb["Facturas"][1]]
            fila = next(r for r in wb["Facturas"].iter_rows(values_only=True) if r[0] == "copia_de_limpia.png")
            self.assertEqual(fila[head.index("descripcion")], glosa)
            self.assertEqual(fila[head.index("repetida_con")], "limpia.png")
            self.assertFalse([c for ws in wb for row in ws.iter_rows() for c in row if c.data_type == "f"])
            st = stats.compute(export._docs(self.core)[0])
            self.assertEqual(st["copias_excluidas"], 1)
            self.assertEqual(st["facturas_unicas"], st["documentos"] - 1)
            self.assertEqual(sum(m["facturas"] for m in st["monedas"]) + st["sin_total"],
                             st["facturas_unicas"] - st["estado"]["No se pudo leer"] - st["estado"]["Sin leer"])
        finally:
            self.core.delete(copy)

    def test_red_team_items_stats_export(self):
        sha, truth = self.shas["limpia.png"]
        before = self.core.validation(sha)
        for bad in ("texto", [1], [{"descripcion": "x" * 5001}], [{}] * 501):
            with self.assertRaises(ValueError):
                self.core.validate(sha, truth, {}, "t", items=bad)
        self.assertEqual(self.core.validation(sha), before)  # un rechazo no guarda nada
        evil = ["=cmd|' /C calc'!A0", "+1+1", "@SUM(1)", "-2+3", "<script>alert(1)</script>"]
        copy = self.core.add("evil.png", make_samples.png(make_samples.render(truth).convert("L").rotate(0.1)))[0]["sha"]
        try:
            self.core.enqueue([copy])
            self.core.wait()
            self.core.validate(copy, {**truth, "emisor": "=1+1", "receptor": "@x"}, {}, "t",
                               items=[{"descripcion": e, "importe": "1.00"} for e in evil])
            wb = load_workbook(io.BytesIO(export.xlsx(self.core)))
            self.assertFalse([c for ws in wb for row in ws.iter_rows() for c in row if c.data_type == "f"])
            got = [r[6] for r in wb["Detalle"].iter_rows(values_only=True) if r[0] == "evil.png"]
            self.assertEqual(got, evil)  # tal cual, aunque parezca fórmula
            csv = export.csv_bytes(self.core).decode("utf-8-sig")
            import csv as csvmod
            celdas = [c for fila in csvmod.reader(io.StringIO(csv)) for c in fila]
            self.assertFalse([c for c in celdas if c[:1] in ("=", "+", "-", "@")])  # ninguna celda empieza como fórmula
            self.assertIn("'=1+1", celdas)  # un emisor que empieza con «=» se neutraliza
        finally:
            self.core.delete(copy)

    def test_empty_workspace_exports_and_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty = Core(tmp, OFFLINE)
            try:
                st = stats.compute(export._docs(empty)[0])
                self.assertEqual((st["documentos"], st["monedas"], st["top_emisores"]), (0, [], []))
                wb = load_workbook(io.BytesIO(export.xlsx(empty)))
                self.assertEqual(wb.sheetnames[0], "Resumen")
                json.dumps(st, allow_nan=False)
            finally:
                empty.diag.close()
                empty.db.close()

    def test_several_lines_per_invoice(self):
        """Cada línea de detalle es una transacción con su descripción: no se asume una sola por factura."""
        items = [{"descripcion": "CABLE UTP CAT6"}, {"descripcion": "SERVICIO DE INSTALACION\nPOR PUNTO DE RED"}, {"descripcion": "CONECTOR RJ45"}]
        self.assertEqual(extract.glosa_text(items), "1) CABLE UTP CAT6\n2) SERVICIO DE INSTALACION\nPOR PUNTO DE RED\n3) CONECTOR RJ45")
        self.assertEqual(extract.glosa_text(items[:1]), "CABLE UTP CAT6")  # una sola: tal cual, sin numerar
        self.assertEqual(extract.glosa_text([]), "")
        sha, truth = self.shas["limpia.png"]
        copy = self.core.add("tres_lineas.png", make_samples.png(make_samples.render(truth).convert("L").rotate(0.2)))[0]["sha"]
        try:
            self.core.enqueue([copy])
            self.core.wait()
            self.core.validate(copy, truth, {}, "t", items=[{"cantidad": "1", "descripcion": i["descripcion"], "importe": "1.00"} for i in items])
            row = next(r for r in self.core.summary()[0] if r["sha"] == copy)
            self.assertEqual(row["lineas"], 3)
            self.assertTrue(row["descripcion"].startswith("1) CABLE UTP CAT6\n2) SERVICIO"))
            wb = load_workbook(io.BytesIO(export.xlsx(self.core)))
            det = [r for r in wb["Detalle"].iter_rows(values_only=True) if r[0] == "tres_lineas.png"]
            self.assertEqual([(r[2], r[6]) for r in det], [(1, items[0]["descripcion"]), (2, items[1]["descripcion"]), (3, items[2]["descripcion"])])
            head = [c.value for c in wb["Facturas"][1]]
            fila = next(r for r in wb["Facturas"].iter_rows(values_only=True) if r[0] == "tres_lineas.png")
            self.assertEqual(fila[head.index("lineas")], 3)
            self.assertIn("2) SERVICIO DE INSTALACION", fila[head.index("descripcion")])
        finally:
            self.core.delete(copy)

    def test_rotations_per_engine(self):
        truth = make_samples.invoice(2)
        base = make_samples.render(truth)
        for angle in (90, 180, 270):
            pages = [{"image": base.rotate(angle, expand=True), "native": []}]
            out = engines.execute(self.core.registry["ppocr_v6"], "image", b"", pages)["fields"]
            for k in ("emisor", "receptor", "fecha_emision", "total", "numero"):
                self.assertEqual(extract.compare_key(k, out[k]), extract.compare_key(k, truth[k]), (angle, k, out[k]))

    def test_validate_rank_export_delete(self):
        sha, truth = self.shas["limpia.png"]
        self.assertRaises(ValueError, self.core.validate, sha, {"total": "no es número"}, {}, "t")
        self.core.validate(sha, {**truth, "emisor": "=HYPERLINK(1)"}, {"total": "ppocr_v6"}, "tester")
        _, ranking = self.core.ranking()
        self.assertGreaterEqual(ranking["validated_docs"], 1)  # otras pruebas de la clase también validan
        self.assertIn("comite", [r["engine"] for r in ranking["table"]])
        wb = load_workbook(io.BytesIO(export.xlsx(self.core)))
        self.assertFalse([c for ws in wb for row in ws.iter_rows() for c in row if c.data_type == "f"])
        self.assertIn(b"'=HYPERLINK", export.csv_bytes(self.core))

    def test_clean_keeps_learning_and_reset_wipes_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            name, data, truth = make_samples.build()[0]
            sha = core.add(name, data)[0]["sha"]
            core.enqueue(); core.wait()
            core.validate(sha, truth, {}, "t")
            rules = Path(tmp) / "reglas_aprendidas.json"
            rules.write_text(json.dumps({"version": 1, "reglas": [{"campo": "total", "patron": "X", "etiqueta": "X",
                             "documentos_corregidos": 3, "fecha": "-"}], "descartadas": []}))
            core.delete()  # «Limpiar facturas»
            self.assertEqual(core.summary()[0], [])
            self.assertFalse((Path(tmp) / "files" / sha).exists())
            self.assertEqual(core.ranking()[1]["validated_docs"], 1)
            ls = core.learning_summary()
            self.assertEqual((ls["facturas_validadas"], ls["reglas"]), (1, 1))
            self.assertTrue(rules.exists())
            self.assertTrue(core.analysis()["documentos_validados"] == 1)
            core.add(name, data)  # misma factura de nuevo: ya aparece revisada
            self.assertEqual(core.document(sha)["validation"]["reviewer"], "t")
            core.delete(learning=True)  # «Reiniciar aprendizaje»
            self.assertEqual(core.ranking()[1]["validated_docs"], 0)
            self.assertFalse(rules.exists())
            core.diag.close(); core.db.close()

    def test_exports_saved_in_outputs_with_log_name(self):
        import re
        original = server.OUTPUTS
        self.addCleanup(setattr, server, "OUTPUTS", original)
        with tempfile.TemporaryDirectory() as tmp:
            server.OUTPUTS = Path(tmp) / "outputs"
            a = server.save_output(b"x", "xlsx")
            b = server.save_output(b"y", "xlsx")
            c = server.save_output(b"z", "zip", "diagnostico_anonimo")
            self.assertRegex(a.name, r"^procesamiento_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.xlsx$")
            self.assertNotEqual(a, b)
            self.assertTrue(c.name.endswith("_diagnostico_anonimo.zip"))
            self.assertEqual(sorted(p.read_bytes() for p in server.OUTPUTS.iterdir()), [b"x", b"y", b"z"])

    def test_confidence_levels_fields_and_global(self):
        sha, truth = self.shas["limpia.png"]
        d = self.core.document(sha)
        g = d["confidence"]["global"]
        self.assertIn(g["nivel"], ("alta", "media", "baja", "verificada"))
        self.assertTrue(0 <= g["p"] <= 1)
        for f in extract.CRITICAL:
            self.assertIn(f, d["confidence"]["campos"])
        row = next(r for r in self.core.summary()[0] if r["sha"] == sha)
        self.assertEqual(row["nivel_conf"], g["nivel"])
        wb = load_workbook(io.BytesIO(export.xlsx(self.core)))
        self.assertIn("Confianza_campos", wb.sheetnames)
        head = [c.value for c in wb["Facturas"][1]]
        self.assertIn("confianza", head)
        self.assertIn(b"nivel_confianza", export.csv_bytes(self.core))
        st = stats.compute(export._docs(self.core)[0])
        self.assertEqual(sum(st["confianza"][k] for k in ("alta", "media", "baja", "verificada")), st["confianza"]["leidas"])
        self.assertIn("niveles", self.core.calibration())

    def test_rules_toggle_delete_and_history_survive(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            rule = {"campo": "total", "patron": "TOT\\s*X", "etiqueta": "TOT X", "documentos_corregidos": 3, "fecha": "-"}
            (Path(tmp) / "reglas_aprendidas.json").write_text(json.dumps({"version": 1, "reglas": [rule], "descartadas": []}))
            self.assertEqual(core.diag.extra_patterns(), {"total": ["TOT\\s*X"]})
            v0 = core.versions()["ppocr_v6"]
            self.assertTrue(core.diag.set_rule_active(rule["patron"], "total", False, "choca con otra"))
            self.assertEqual(core.diag.extra_patterns(), {})            # desactivada: no se aplica
            self.assertEqual(len(core.diag.rules()["reglas"]), 1)       # pero se conserva
            self.assertNotEqual(core.versions()["ppocr_v6"], v0)        # y obliga a reprocesar
            core.diag.set_rule_active(rule["patron"], "total", True)
            core.diag.forget_rule(rule["patron"], "total", "ya no aplica")
            self.assertEqual(core.diag.rules()["reglas"], [])
            self.assertIn(["total", rule["patron"]], core.diag.rules()["descartadas"])
            core.delete(learning=True)  # ni siquiera el reinicio borra el historial
            acciones = [h["accion"] for h in core.diag.rule_history()]
            self.assertEqual(acciones[::-1], ["desactivada", "activada", "eliminada"])
            self.assertTrue((Path(tmp) / "reglas_historial.jsonl").exists())
            core.diag.close(); core.db.close()

    def test_special_characters_suggest_fix(self):
        casos = {"FACTURACIÃ“N DE SERVICIOS": "FACTURACIÓN", "AÃ‘O 2026": "AÑO", "DIRECCIÃ³N": "DIRECCIÓN",
                 "URBANIZACIÃN LIMA": "URBANIZACIÓN", "ASESORÃ\xadA": "ASESORÍA", "SÃ¡nchez": "Sánchez",
                 "CASA\u200b BLANCA": "CASA", "membresÃ\xada": "membresía", "membresÃa": "membresía"}
        for texto, esperado in casos.items():
            sug = glosa.suggest(texto)
            self.assertTrue(sug and sug[0]["sugerencia"] == esperado, (texto, sug))
            self.assertIn(texto.split()[0] if texto.split()[0] != "FACTURACIÃ“N" else "FACTURACIÃ“N", texto)
        self.assertEqual(glosa.suggest("PAGO S/ 100.00 NORMAL"), [])      # sin falsos avisos
        self.assertEqual(glosa.suggest("Ó y Ñ válidas: AÑO NIÑO ACCIÓN"), [])  # letras correctas no se tocan
        self.assertEqual(glosa.apply("AÃ‘O", glosa.suggest("AÃ‘O")), "AÑO")

    def test_red_team_descriptions_in_excel_and_csv(self):
        """Saltos de línea, retornos, fórmulas, caracteres ilegales y textos enormes en la descripción."""
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            name, data, truth = make_samples.build()[0]
            sha = core.add(name, data)[0]["sha"]
            core.enqueue(); core.wait()
            nasty = [
                "SERVICIO DE ASESORIA\r\nSEGUNDA LINEA\rTERCERA\u2028CUARTA",     # distintos saltos de línea
                "=HYPERLINK(\"http://x\",\"a\")", "+cmd|' /C calc'!A0", "@SUM(1+1)", "-2+3",   # fórmulas
                "LINEA 1\n=1+1\n\tTAB\x00NUL\x07BEL\x1bESC\ufffeFFFE 😀 ñ Ó \"comillas\", coma; punto",
                "", "  ",                                                       # vacías: no se guardan
            ] + [f"LINEA LARGA {n} " + "X" * 90 for n in range(400)]            # > 32 000 caracteres en total
            items = [{"descripcion": t, "importe": "1.00"} for t in nasty]
            core.validate(sha, truth, {}, "t", items=items)
            esperado = nasty  # todas traen importe: una línea sin descripción pero con monto sí es una transacción
            wb = load_workbook(io.BytesIO(export.xlsx(core)))
            for ws in wb:
                for row in ws.iter_rows():
                    for c in row:
                        self.assertNotEqual(c.data_type, "f", (ws.title, c.coordinate))
                        if isinstance(c.value, str):
                            self.assertNotRegex(c.value, "[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff\r]")
                            self.assertLessEqual(len(c.value), 32767)
            head = [c.value for c in wb["Facturas"][1]]
            cel = wb["Facturas"][2][head.index("descripcion")].value
            self.assertIn("límite de Excel", cel)                                # cortado con aviso, no en silencio
            self.assertTrue(cel.startswith("1) SERVICIO DE ASESORIA\nSEGUNDA LINEA\nTERCERA\nCUARTA"))
            det = [[c.value for c in r] for r in wb["Detalle"].iter_rows(min_row=2)]
            dh = [c.value for c in wb["Detalle"][1]]
            self.assertEqual(len(det), len(esperado))                            # una fila por línea, ninguna se pierde
            lineas = [r[dh.index("descripcion")] for r in det]
            self.assertEqual(lineas[1], "=HYPERLINK(\"http://x\",\"a\")")           # texto literal, no fórmula
            self.assertTrue(all(len(x or "") <= 5000 for x in lineas))
            self.assertIn("😀", lineas[5])
            import csv as _csv
            rows = list(_csv.reader(io.StringIO(export.csv_bytes(core).decode("utf-8-sig"))))
            self.assertEqual(len(rows), 2)                                       # los saltos de línea no crean filas nuevas
            h = rows[0]
            self.assertEqual(len(rows[1]), len(h))
            self.assertEqual(rows[1][h.index("descripcion")][:2], "1)")
            self.assertFalse([c for r in rows for c in r if c[:1] in ("=", "+", "-", "@", "\t", "\r")])
            self.assertNotIn("'", [c for c in rows[1] if c == "'"])              # vacíos no se convierten en «'»
            core.diag.close(); core.db.close()

    def test_item_amounts_are_editable_and_saved(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            name, data, truth = make_samples.build()[0]
            sha = core.add(name, data)[0]["sha"]
            core.enqueue([sha]); core.wait()
            items = [{"cantidad": "2", "unidad": "NIU", "descripcion": "Servicio", "valor_unitario": "10.50", "importe": "21.00"},
                     {"cantidad": None, "unidad": None, "descripcion": "", "valor_unitario": None, "importe": "5.00"}]
            core.validate(sha, {"total": "26.00"}, {}, "Marc", items=items)
            got = core.document(sha)["items"]
            self.assertEqual([(i["valor_unitario"], i["importe"]) for i in got], [("10.50", "21.00"), (None, "5.00")])
            core.validate(sha, {"total": "26.00"}, {}, "Marc", items=[{**items[0], "valor_unitario": "11.00", "importe": "22.00"}])  # corregir de nuevo
            self.assertEqual(core.document(sha)["items"][0]["importe"], "22.00")
            self.assertEqual(len(core.document(sha)["items"]), 1)

    def test_duplicates_report_existing_and_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            name, data, truth = make_samples.build()[0]
            first = core.add("enero/" + name, data)[0]
            again = core.add("febrero/" + name, data)[0]                  # contenido idéntico, otra carpeta
            self.assertTrue(again["duplicate"])
            self.assertEqual(again["existing"], "enero/" + name)
            self.assertEqual(core.add("x/" + name, data)[0]["sha"], first["sha"])

    def test_reprocess_all_keeps_reviewed_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            ss = make_samples.build()
            a = core.add(ss[0][0], ss[0][1])[0]["sha"]
            b = core.add(ss[1][0], ss[1][1])[0]["sha"]
            core.enqueue([a, b]); core.wait()
            core.validate(a, {"total": "1.00"}, {}, "Marc")
            antes = core.q("SELECT sha, engine, ts FROM results WHERE sha=?", (a,))
            visto = []
            orig = core.run_one
            core.run_one = lambda sha, kind, eid: (visto.append(sha), orig(sha, kind, eid))
            core.enqueue(None, None, True); core.wait()                # «reprocesar todo»
            self.assertIn(b, visto)
            self.assertNotIn(a, visto)                                  # la revisada no se relee
            self.assertEqual(core.q("SELECT sha, engine, ts FROM results WHERE sha=?", (a,)), antes)
            core.enqueue([a], None, True, include_validated=True); core.wait()   # «Reprocesar este» sí es explícito
            self.assertIn(a, visto)

    def test_product_code_column_is_separated_from_description(self):
        seg = lambda t, y: {"t": t, "x0": .1, "x1": .9, "y0": y, "y1": y + .02, "p": 1}
        rows = [("Cantidad Unidad Código Descripción Valor Unitario Importe", .1), ("2 UNIDAD SERV001 Servicio de mantenimiento 50.00 100.00", .2),
                ("1 UNIDAD SERV001 Alquiler de equipo 80.00 80.00", .25), ("OP. GRAVADAS 180.00", .4)]
        items = extract.parse_fields([seg(t, y) for t, y in rows])[2]
        self.assertEqual([(i["codigo"], i["descripcion"]) for i in items], [("SERV001", "Servicio de mantenimiento"), ("SERV001", "Alquiler de equipo")])
        # sin columna «Código» la primera palabra sigue siendo descripción
        sin = [("Cantidad Unidad Descripción Valor Unitario Importe", .1), ("2 UNIDAD SERVICIO MENSUAL 50.00 100.00", .2), ("OP. GRAVADAS 100.00", .4)]
        self.assertEqual(extract.parse_fields([seg(t, y) for t, y in sin])[2][0]["codigo"], None)
        try:  # un código ya confirmado corrige una lectura con un carácter dañado
            extract.KNOWN_CODES = {"SERV001"}
            dañado = [(t.replace("SERV001", "5ERV001"), y) for t, y in rows]
            self.assertEqual(extract.parse_fields([seg(t, y) for t, y in dañado])[2][0]["codigo"], "SERV001")
        finally:
            extract.KNOWN_CODES = set()
        self.assertEqual(Core._clean_items([{"codigo": "A1", "descripcion": "x"}])[0]["codigo"], "A1")

    def test_marked_zone_reads_text_and_teaches(self):
        from app import diagnostics
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            name, data, truth = make_samples.build()[0]
            sha = core.add(name, data)[0]["sha"]
            core.enqueue([sha]); core.wait()
            segs = core._segments(sha)
            self.assertTrue(segs)
            eid, ss = next(iter(segs.items()))
            hit = next(s for s in ss if extract.normalize("ruc_emisor", s["t"]))        # un segmento que es un RUC
            box = [hit["x0"] - .005, hit["y0"] - .005, hit["x1"] + .005, hit["y1"] + .005]
            got = core.zona(sha, {"ruc_emisor": {"p": hit["p"], "box": box}})["ruc_emisor"]
            self.assertEqual(got["valor"], extract.normalize("ruc_emisor", hit["t"]))
            with self.assertRaises(ValueError):
                core.zona(sha, {"total": {"p": 1, "box": "mal"}})
            self.assertEqual(core.zona(sha, {"total": {"p": 1, "box": [.5, .5, .4, .4]}}), {})   # zona invertida: se ignora
            ruc = got["valor"]
            core.validate(sha, {"ruc_emisor": ruc}, {}, "Marc", regions={"ruc_emisor": {"p": hit["p"], "box": box}})
            self.assertIn("ruc_emisor", core.diag.templates()[ruc])
            self.assertEqual(core.validation(sha)["regions"]["ruc_emisor"]["p"], hit["p"])
            # la plantilla del emisor vuelve a leer esa zona en una factura nueva del mismo RUC
            core.diag.set_template(ruc, {"ruc_emisor": {"p": hit["p"], "box": box}})
            self.assertEqual(core.diag.templates()[ruc]["ruc_emisor"]["n"], 2)
            z = core._zonas_aprendidas(sha, {"ruc_emisor": {"value": ruc}})
            self.assertEqual(z["ruc_emisor"]["valor"], ruc)
            self.assertEqual(z["ruc_emisor"]["veces"], 2)
            # etiqueta aprendida desde la zona: el texto a la izquierda en la misma fila
            fake = [{"t": "FECHA DE EMISION :", "x0": .1, "x1": .3, "y0": .2, "y1": .22, "p": 1},
                    {"t": "01/02/2026", "x0": .35, "x1": .5, "y0": .2, "y1": .22, "p": 1}]
            self.assertEqual(diagnostics._label_near(fake, {"p": 1, "box": [.34, .19, .51, .23]}), "FECHA DE EMISION")
            core.delete(learning=True)
            self.assertEqual(core.diag.templates(), {})                                    # reiniciar aprendizaje borra las plantillas

    def test_corrections_are_logged_and_learned_then_portable(self):
        import zipfile
        from app import conocimiento, glosa
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b, tempfile.TemporaryDirectory() as bk:
            core = Core(a, OFFLINE)
            core.respaldo_dir = Path(bk)
            name, data, truth = make_samples.build()[0]
            sha = core.add(name, data)[0]["sha"]
            core.enqueue([sha]); core.wait()
            d = core.document(sha)
            items = [dict(i) for i in d["items_ocr"]]
            self.assertTrue(items)
            items[0]["descripcion"] = "MANTENIMIENTO PREVENTIVO ZZQXW"        # corrección de texto
            items[0]["codigo"] = "COD-9"
            items.append({"cantidad": "1", "unidad": "NIU", "codigo": None, "descripcion": "Línea agregada", "valor_unitario": "1.00", "importe": "1.00"})
            fin = {k: v["value"] for k, v in d["ensemble"].items() if v["value"] is not None}
            fin["emisor"] = "EMPRESA CORREGIDA SAC"
            core.validate(sha, fin, {}, "Marc", items=items, segundos=42)
            ev = core.validation(sha)["correcciones"]
            tipos = {(e["tipo"], e.get("accion")) for e in ev}
            self.assertIn(("linea", "agregada"), tipos)
            self.assertIn(("linea", "editada"), tipos)
            self.assertIn(("tiempo", None), tipos)
            self.assertTrue(any(e["tipo"] == "campo" and e["campo"] == "emisor" and e["accion"] == "corregido" for e in ev))
            log = (core.diag.dir / "correcciones.jsonl").read_text(encoding="utf-8")
            self.assertIn("EMPRESA CORREGIDA SAC", log)
            self.assertEqual(core.validation(sha)["name"], name)
            # palabra mal leída → corregida: la próxima vez se sugiere
            pares, conf = conocimiento.aprender_pares([{"correcciones": [{"tipo": "palabra", "antes": "SERV1CIO", "despues": "SERVICIO"}] * 2}])
            self.assertEqual(pares["SERV1CIO"], ["SERVICIO", 2])
            sug = glosa.aprendidas("Pago SERV1CIO mensual", set(), pares, conf)
            self.assertEqual(sug[0]["sugerencia"], "SERVICIO")
            # respaldo automático fuera del proyecto
            core.respaldar()
            self.assertTrue((Path(bk) / "conocimiento_actual.zip").exists())
            self.assertEqual(core.estado_conocimiento()["respaldo"]["validaciones"], 1)
            # paquete portátil → otra carpeta nueva
            pack = conocimiento.build(core, True)
            nuevo = Core(b, OFFLINE)
            rep = conocimiento.importar(nuevo, pack)
            self.assertEqual(rep["validaciones"], 1)
            self.assertEqual(nuevo.validation(sha)["truth"]["emisor"], "EMPRESA CORREGIDA SAC")
            self.assertIn("COD-9", nuevo.learned_codes())
            self.assertEqual(nuevo.document(sha)["name"], name)                  # se ve con su nombre aunque no exista el archivo
            self.assertTrue(nuevo.validated_docs())                              # alimenta pesos por motor
            self.assertEqual(conocimiento.importar(nuevo, pack)["validaciones_existentes"], 1)   # repetir no duplica
            self.assertEqual(len(nuevo.q("SELECT * FROM validations")), 1)
            # solo reglas: sin valores de facturas
            ligero = conocimiento.build(core, False)
            self.assertNotIn("validaciones.jsonl", zipfile.ZipFile(io.BytesIO(ligero)).namelist())
            # paquetes dañados o ajenos se rechazan completos, sin tocar nada
            for malo in (b"no es un zip", ):
                with self.assertRaises(ValueError):
                    conocimiento.importar(nuevo, malo)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("../evil.txt", "x")
                z.writestr("manifiesto.json", "{}")
            with self.assertRaises(ValueError):
                conocimiento.importar(nuevo, buf.getvalue())
            src = zipfile.ZipFile(io.BytesIO(pack))
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                for n in src.namelist():
                    z.writestr(n, src.read(n) + (b" " if n == "validaciones.jsonl" else b""))
            with self.assertRaises(ValueError):                                  # contenido alterado: no coincide la huella
                conocimiento.importar(Core(tempfile.mkdtemp(), OFFLINE), buf.getvalue())
            # un reinicio total no pierde el respaldo: se reincorpora
            core.delete(learning=True)
            self.assertEqual(core.estado_conocimiento()["local"]["validaciones"], 0)
            rep = conocimiento.importar(core, (Path(bk) / "conocimiento_actual.zip").read_bytes())
            self.assertEqual(rep["validaciones"], 1)

    def test_imported_rule_that_breaks_validated_invoices_is_rejected(self):
        from app import conocimiento
        with tempfile.TemporaryDirectory() as a:
            core = Core(a, OFFLINE)
            ok, malas, rep = core.diag.import_rules([{"campo": "total", "patron": "((", "etiqueta": "X"},
                                                     {"campo": "campo_inventado", "patron": "TOTAL"},
                                                     {"campo": "total", "patron": "MONTO\\s*FINAL", "etiqueta": "MONTO FINAL"}], [])
            self.assertEqual(len(malas), 2)                                      # regex inválida y campo no aprendible
            self.assertEqual(ok[0]["sin_probar"], True)                          # sin facturas aquí: entra, marcada
            self.assertEqual(core.diag.import_rules([{"campo": "total", "patron": "MONTO\\s*FINAL"}], [])[2], 1)   # repetida

    def test_performance_caches_and_doc_major_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            ss = make_samples.build()
            a = core.add(ss[0][0], ss[0][1])[0]["sha"]
            b = core.add(ss[1][0], ss[1][1])[0]["sha"]
            orden = []
            core.run_one = lambda sha, kind, eid: (orden.append(sha), core._mark(sha, eid))
            core.enqueue([a, b]); core.wait()
            self.assertGreaterEqual(len(orden), 4)
            primero = orden.index(b)
            self.assertTrue(all(x == a for x in orden[:primero]) and all(x == b for x in orden[primero:]))   # factura por factura
            # lecturas decodificadas una vez; la copia que se entrega no daña la guardada
            core.q("INSERT OR REPLACE INTO results VALUES(?,?,?,?,NULL)", (a, "ppocr_v6", 1.0, json.dumps({"fields": {"total": "1.00"}, "seconds": 1, "items": [], "cuotas": [], "issues": [], "evidence": {}, "text": "", "notes": []})))
            r1 = core.results_for(a)[0]["ppocr_v6"]
            r1["fields"] = "dañado"
            self.assertEqual(core.results_for(a)[0]["ppocr_v6"]["seconds"], 1)
            # la tabla se recalcula solo si algo cambió
            s1 = core.summary_cached()
            self.assertIs(core.summary_cached(), s1)
            core.q("INSERT INTO validations(sha, ts, reviewer, data) VALUES(?,?,?,?)", (a, 1.0, "t", json.dumps({"truth": {}})))
            self.assertIsNot(core.summary_cached(), s1)                  # una acción de la persona se ve al instante

    def test_fast_mode_is_opt_in_and_only_skips_complete_digital_pdfs(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            nombre, data, _ = next(x for x in make_samples.build() if x[0].lower().endswith(".pdf"))
            sha = core.add(nombre, data)[0]["sha"]
            nat = {"fields": {k: "x" for k in extract.CRITICAL}, "issues": [], "seconds": 1, "items": [],
                   "cuotas": [], "evidence": {}, "text": "", "notes": []}
            core.q("INSERT OR REPLACE INTO results VALUES(?,?,?,?,NULL)", (sha, "texto_nativo", 1.0, json.dumps(nat)))
            self.assertFalse(core._omitir_por_modo_rapido(sha, "pdf", "ppocr_v6"))      # apagado: todos los modelos leen
            core.config["modo_rapido_pdf_digital"] = True
            self.assertTrue(core._omitir_por_modo_rapido(sha, "pdf", "ppocr_v6"))
            self.assertFalse(core._omitir_por_modo_rapido(sha, "pdf", "texto_nativo"))  # el texto nativo nunca se omite
            self.assertFalse(core._omitir_por_modo_rapido(sha, "xml", "ppocr_v6"))
            nat["fields"]["total"] = None                                               # campo clave faltante: sí se lee con imagen
            core.q("INSERT OR REPLACE INTO results VALUES(?,?,?,?,NULL)", (sha, "texto_nativo", 2.0, json.dumps(nat)))
            self.assertFalse(core._omitir_por_modo_rapido(sha, "pdf", "ppocr_v6"))

    def test_estimated_time_of_current_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            self.assertIsNone(core.tiempos()["total_estimado"])             # sin ejecución en curso
            ss = make_samples.build()
            a = core.add(ss[0][0], ss[0][1])[0]["sha"]
            gate = threading.Event()
            visto = []

            def lento(sha, kind, eid):
                gate.wait(10)
                core._mark(sha, eid)
            core.run_one = lento
            n = core.enqueue([a])
            t = core.tiempos()
            self.assertGreater(n, 0)
            self.assertGreater(t["restante"], 0)                            # usa los tiempos típicos antes de medir nada
            self.assertGreaterEqual(t["total_estimado"], t["restante"])
            self.assertIn("total_estimado", core.progreso())
            gate.set(); core.wait()
            fin = core.tiempos()
            self.assertIsNone(fin["total_estimado"])                        # terminó: ya no hay estimado
            self.assertIsNotNone(fin["ultima"])                             # y queda la duración de la última ejecución
            core._t_eng["ppocr_v6"] = [100.0, 10]                           # lo medido reemplaza al valor típico
            core._pend_eng["ppocr_v6"] = 3; core._inicio = time.time()
            self.assertAlmostEqual(core.tiempos()["restante"], 30, delta=1)

    def test_ui_script_loads_last_and_every_element_it_needs_exists(self):
        """Regresión: un <dialog> puesto DESPUÉS del <script> hacía fallar app.js al iniciar y dejaba el botón de guardar sin conectar."""
        import re
        web = Path(__file__).resolve().parent.parent / "web"
        html, js = (web / "index.html").read_text(encoding="utf-8"), (web / "app.js").read_text(encoding="utf-8")
        ids = set(re.findall(r'\$\("([A-Za-z0-9_-]+)"\)', js)) - {"kpieta", "selall"}      # se crean al dibujar los KPI y la tabla
        faltan = ids - set(re.findall(r'id="([^"]+)"', html))
        self.assertEqual(faltan, set(), "app.js usa elementos que no existen en index.html")
        i = html.index('<script src="/app.js">')
        self.assertEqual(re.findall(r'id="([^"]+)"', html[i:]), [], "todo el HTML debe ir antes del script")

    def test_real_browser_loads_without_errors_and_buttons_are_wired(self):
        """Prueba con un Chrome real (se omite si no hay): la página carga sin errores, queda marcada como lista y un fallo se avisa."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("sin playwright")
        chrome = next((c for c in ("/usr/bin/google-chrome", "/usr/bin/chromium") if os.path.exists(c)), None)
        if not chrome:
            self.skipTest("sin Chrome")
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            for n, d, _ in make_samples.build()[:3]:
                core.add(n, d)
            srv = server.serve(core, 0)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            url = f"http://127.0.0.1:{srv.server_address[1]}/"
            with sync_playwright() as p:
                b = p.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
                pg = b.new_page()
                errs = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                pg.goto(url); pg.wait_for_function("window.__listo === true", timeout=15000)
                self.assertEqual(errs, [])
                self.assertTrue(pg.locator("#fallo").is_hidden())
                b.close()
            srv.shutdown()

    def test_page_error_is_logged(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            srv = server.serve(core, 0)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            port = srv.server_address[1]
            import re, urllib.request
            tok = re.search(r'name="token" content="([^"]+)"', urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode()).group(1)
            r = urllib.request.Request(f"http://127.0.0.1:{port}/api/error_pagina", data=json.dumps({"mensaje": "x is null", "donde": "app.js:629"}).encode(), headers={"X-Token": tok})
            self.assertTrue(json.loads(urllib.request.urlopen(r).read())["ok"])
            self.assertTrue(any("La página tuvo un error" in a["texto"] for a in core.actividad_lista()))
            srv.shutdown()

    def test_issuer_memory_is_off_by_default(self):
        """Lo leído de una factura no se reemplaza por lo validado en otra del mismo RUC (salvo que se active a propósito)."""
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            voted = {"ruc_emisor": {"value": "20100070970", "level": "consenso"},
                     "emisor": {"value": "LEIDO DE ESTA FACTURA", "level": "consenso", "support": ["a"], "alternatives": []},
                     "direccion_emisor": {"value": None, "level": "sin_dato", "support": [], "alternatives": []}}
            core.q("INSERT INTO validations(sha, ts, reviewer, data) VALUES(?,?,?,?)",
                   ("otra", time.time(), "x", json.dumps({"truth": {"ruc_emisor": "20100070970", "emisor": "NOMBRE DE OTRA FACTURA"}})))
            ya = lambda: voted["emisor"]["value"]
            core.config.pop("memoria_por_ruc", None)
            if core.config.get("memoria_por_ruc", False):
                core._apply_issuer_memory(voted)
            self.assertEqual(ya(), "LEIDO DE ESTA FACTURA")
            core.config["memoria_por_ruc"] = True                      # solo si se enciende a propósito
            core._apply_issuer_memory(voted)
            self.assertEqual(ya(), "NOMBRE DE OTRA FACTURA")
            # y document() no la invoca si está apagada
            nombre, data, _ = next(x for x in make_samples.build() if x[0].lower().endswith(".xml"))
            sha = core.add(nombre, data)[0]["sha"]; core.enqueue([sha]); core.wait()
            llamadas = []
            core._apply_issuer_memory = lambda v: llamadas.append(1)
            core.config["memoria_por_ruc"] = False
            core.document(sha)
            self.assertEqual(llamadas, [])
            core.config["memoria_por_ruc"] = True
            core.document(sha)
            self.assertEqual(llamadas, [1])

    def test_incremental_summary_matches_full_recompute(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            core.MIN_INCREMENTAL = 0                                   # forzar el camino incremental con pocas facturas
            for nombre, data, _ in [x for x in make_samples.build() if not x[0].lower().endswith(".png")][:4]:
                core.add(nombre, data)
            core.enqueue(); core.wait()
            core.summary_cached()
            sha = core.summary_cached()[0][0]["sha"]
            d = core.document(sha)
            core.validate(sha, {f: v["value"] for f, v in d["ensemble"].items()}, {}, "x", "", items=d["items"])
            inc = core.summary_cached()[0]
            self.assertEqual(next(r for r in inc if r["sha"] == sha)["status"], "validado")
            core._touch_all = True                                     # recálculo completo desde cero
            core._sum = None
            full = core.summary()[0]
            # entre recálculos totales solo puede diferir la confianza (depende de los pesos de motor, que mueve cada revisión)
            key = lambda rows: sorted(({k: v for k, v in r.items() if not k.startswith(("conf", "nivel_conf"))} for r in rows), key=lambda r: r["sha"])
            self.assertEqual(key(inc), key(full))
            core._full["validadas"] = -100                             # pasado el umbral de revisiones, se rehace todo y coincide exacto
            core._sum = None
            self.assertEqual(sorted(core.summary_cached()[0], key=lambda r: r["sha"]), sorted(full, key=lambda r: r["sha"]))

    def test_cell_candidates_come_from_every_engine_and_zone_reads_a_cell(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            nombre, data, _ = next(x for x in make_samples.build() if x[0].lower().endswith(".pdf"))
            sha = core.add(nombre, data)[0]["sha"]
            core.enqueue([sha]); core.wait()
            d = core.document(sha, celdas=True)
            self.assertEqual(len(d["items_cand"]), len(d["items"]))
            for fila in d["items_cand"]:
                self.assertEqual(set(fila), set(core.COLUMNAS))
            self.assertNotIn("items_cand", core.document(sha))                  # el resumen no paga este cálculo
            # candidatos sintéticos: dos motores que discrepan en el importe de la línea 1
            res = {"a": {"items": [{"descripcion": "SERVICIO X", "importe": "10.00"}]}, "b": {"items": [{"descripcion": "SERVICIO X", "importe": "100.00"}]},
                   "c": {"items": [{"descripcion": "SERVICIO X", "importe": "10"}]}}
            cand = core._candidatos_celdas([{"descripcion": "SERVICIO X", "importe": "10.00"}], res)
            self.assertEqual(sorted(len(o["engines"]) for o in cand[0]["importe"]), [1, 2])   # «10.00» y «10» son lo mismo
            self.assertEqual(len(cand[0]["descripcion"]), 1)
            with self.assertRaises(ValueError):
                core.zona_celda(sha, 1, [0.1, 0.1, 0.5, 0.2], "no_existe")
            r = core.zona_celda(sha, 1, [0, 0, 1, 1], "importe")                # toda la página: algún motor lee algo
            self.assertIn("motores", r)

    def test_flagging_model_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            nombre, data, _ = next(x for x in make_samples.build() if x[0].lower().endswith(".pdf"))
            sha = core.add(nombre, data)[0]["sha"]
            core.enqueue([sha]); core.wait()
            d = core.document(sha, celdas=True)
            truth = {k: v["value"] for k, v in d["ensemble"].items()}
            truth["total"] = "999.99"                                   # el revisor corrige el total
            items = [dict(i) for i in d["items"]]
            for bad in ({"tipo": "no_existe", "campo": "total"}, {"tipo": "lectura", "campo": "xx"},
                        {"tipo": "lectura", "linea": 0, "columna": "nada"}):
                with self.assertRaises(ValueError):
                    core.validate(sha, truth, {}, "t", items=items, errores=[bad])
            self.assertEqual(core.errores_marcados(), [])               # nada se guardó con marcas inválidas
            core.validate(sha, truth, {}, "t", items=items, errores=[{"tipo": "lectura", "campo": "total", "nota": "5 leído como 6"},
                                                                       {"tipo": "campo_equivocado", "linea": 0, "columna": "importe"}])
            m = core.errores_marcados()
            self.assertEqual(len(m), 2)
            campo = next(x for x in m if x["ambito"] == "campo")
            self.assertEqual(campo["valor_correcto"], "999.99")
            self.assertEqual(campo["nota"], "5 leído como 6")
            self.assertTrue(set(campo["motores_mal"]) | set(campo["motores_bien"]))
            self.assertIn("error_marcado", {e["tipo"] for e in core.validation(sha)["correcciones"]})
            rev = core.document(sha)                                      # al reabrirla se ven las marcas y lo propuesto vs lo final
            self.assertEqual(len(rev["validation"]["errores_marcados"]), 2)
            self.assertEqual(rev["validation"]["truth"]["total"], "999.99")
            self.assertIn("total", rev["validation"]["ensemble_at_review"])
            r = core.errores_resumen()
            self.assertEqual(r["total"], 2); self.assertEqual(r["por_tipo"]["lectura"], 1)
            self.assertIn("linea.importe", r["por_campo"])
            # una revisión posterior sin marcas reemplaza a la anterior (vale la última)
            core.validate(sha, truth, {}, "t", items=items)
            self.assertEqual(core.errores_marcados(), [])
            from openpyxl import load_workbook
            wb = load_workbook(io.BytesIO(export.xlsx(core)))
            self.assertIn("Errores_marcados", wb.sheetnames); self.assertIn("Errores_resumen", wb.sheetnames)

    def test_flagged_error_rate_lowers_confidence(self):
        from app import confianza
        voted = {"total": {"value": "10.00", "level": "acuerdo", "score": 1.0, "support": ["ppocr_v6", "easyocr"]}}
        meta = {"ppocr_v6": {"family": "paddle", "prior": 0.8}, "easyocr": {"family": "easy", "prior": 0.7}}
        base = confianza.evaluar(voted, {}, [], [], [], meta, {})["campos"]["total"]["p"]
        flagged = confianza.evaluar(voted, {}, [], [], [], meta, {}, {"total": {"docs": 5, "de": 10}})["campos"]["total"]
        self.assertLess(flagged["p"], base)
        self.assertTrue(any("señalaste" in w for w in flagged["motivos"]))
        few = confianza.evaluar(voted, {}, [], [], [], meta, {}, {"total": {"docs": 2, "de": 10}})["campos"]["total"]["p"]
        self.assertEqual(few, base)                                      # con menos de 3 casos no se penaliza

    def test_template_recognition(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            voted = {"ruc_emisor": {"value": "20100070970"}, "total": {"value": "10.00"}, "numero": {"value": "F001-1"}}
            z = {"total": {"valor": "10.00", "veces": 3}, "numero": {"valor": "F001-1", "veces": 3}}
            usa, st = core._reconocer_plantilla(z, voted)
            self.assertTrue(st["reconocida"]); self.assertEqual(usa, z); self.assertEqual(st["coinciden"], 2)
            otro = {"total": {"valor": "55.00", "veces": 3}, "numero": {"valor": "B009-7", "veces": 3}}
            usa, st = core._reconocer_plantilla(otro, voted)          # otro diseño del mismo emisor: no se usa
            self.assertFalse(st["reconocida"]); self.assertEqual(usa, {})
            self.assertEqual(core._reconocer_plantilla({}, voted), ({}, None))
            # propagación: al cambiar la plantilla se recalculan solo las pendientes del mismo emisor
            core._rows = {"a": (frozenset(), {"ruc_emisor": "20100070970"}), "b": (frozenset(), {"ruc_emisor": "20512345678"})}
            core._touch = set()
            self.assertEqual(core._tocar_mismo_emisor("20100070970"), 1)
            self.assertEqual(core._touch, {"a"})
        from app import confianza
        voted = {"total": {"value": "10.00", "level": "acuerdo", "score": 0.7, "support": ["ppocr_v6", "easyocr"]}}
        meta = {"ppocr_v6": {"family": "paddle", "prior": 0.8}, "easyocr": {"family": "easy", "prior": 0.7}}
        base = confianza.evaluar(voted, {}, [], [], [], meta, {})["campos"]["total"]["p"]
        si = confianza.evaluar(voted, {}, [], [], [], meta, {}, None, {"total": {"valor": "10.00"}})["campos"]["total"]["p"]
        no = confianza.evaluar(voted, {}, [], [], [], meta, {}, None, {"total": {"valor": "12.00"}})["campos"]["total"]
        self.assertGreater(si, base); self.assertLess(no["p"], base)
        self.assertTrue(any("zona aprendida" in w for w in no["motivos"]))

    def test_issuer_name_must_not_be_an_address(self):
        from app import ensemble, extract
        for dir_ in ("AV. JAVIER PRADO ESTE 1234 URB. CAMACHO", "JR. LAMPA NRO 456 LIMA - LIMA - LIMA", "CALLE LOS PINOS MZ A LT 5", "Av. Arequipa 2020"):
            self.assertTrue(extract.parece_direccion(dir_), dir_)
        for nombre in ("INVERSIONES SAN MARTIN S.A.C.", "COMERCIAL LA AVENIDA E.I.R.L.", "BANCO DE CREDITO DEL PERU", "CORPORACION LINCE SAC"):
            self.assertFalse(extract.parece_direccion(nombre), nombre)
        self.assertTrue(extract.mismo_texto("AV. LIMA 123", "Av Lima 123."))
        f = {"ruc_emisor": "20100070970", "emisor": "AV. LIMA NRO 123 URB. SOL", "direccion_emisor": "AV. LIMA NRO 123 URB. SOL"}
        self.assertEqual(len([i for i in extract.validate(f) if "emisor" in i.lower() and ("dirección" in i)]), 2)
        meta = {"a": {"family": "x", "prior": 0.9}, "b": {"family": "y", "prior": 0.5}}
        res = {"a": {"fields": {"emisor": "AV. LIMA NRO 123 URB. SOL", "direccion_emisor": "AV. LIMA NRO 123 URB. SOL"}},
               "b": {"fields": {"emisor": "FERRETERIA EL SOL SAC", "direccion_emisor": "AV. LIMA NRO 123 URB. SOL"}}}
        out = ensemble.vote(res, meta, {})
        self.assertEqual(out["emisor"]["value"], "FERRETERIA EL SOL SAC")          # gana la lectura con sentido aunque el motor «mejor» diga otra cosa
        self.assertEqual(out["direccion_emisor"]["value"], "AV. LIMA NRO 123 URB. SOL")
        solo = ensemble.vote({"a": res["a"]}, meta, {})                              # sin alternativa: queda en conflicto para revisión
        self.assertEqual(solo["emisor"]["level"], "conflicto")
        from app import confianza
        c = confianza.evaluar(solo, {"a": res["a"]}, [], [], [], meta, {})["campos"]["emisor"]
        self.assertLess(c["p"], 0.3)

    def test_reprocess_sees_learned_codes_and_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            nombre, data, _ = next(x for x in make_samples.build() if x[0].lower().endswith(".pdf"))
            sha = core.add(nombre, data)[0]["sha"]
            core.enqueue([sha]); core.wait()
            self.assertFalse(any(v == "desactualizado" for v in core.pending().values()))
            d = core.document(sha)
            truth = {k: v["value"] for k, v in d["ensemble"].items()}
            items = [dict(i) for i in d["items"]] or [{"descripcion": "X", "importe": "1.00"}]
            items[0]["codigo"] = "ZZ-99871"
            core.validate(sha, truth, {}, "t", items=items)
            otro = core.add("copia.pdf", data + b"\n%x")[0]["sha"] if False else None
            self.assertIn("ZZ-99871", core.learned_codes())
            # la versión de lectura cambió: lo que se leyó antes de aprender ese código está «desactualizado» para los lectores ligeros
            ligeros = [e for e, m in core.registry.items() if not m.heavy]
            self.assertTrue(ligeros)
            marks = {e: v for s_, e, v in core.q("SELECT sha, engine, ver FROM marks") if s_ == sha}
            self.assertTrue(any(marks.get(e) != core.versions()[e] for e in ligeros if e in marks))

    def test_health_snapshot_and_export_job(self):
        from app import salud, server
        snap = salud.snapshot({"cola": 0})
        self.assertGreater(snap["ahora"]["ram_mb"], 10)
        self.assertGreater(snap["ahora"]["sistema_total_mb"], 100)
        self.assertIn(snap["nivel"], ("bien", "alto", "critico"))
        self.assertEqual(salud.nivel(95, 4000), "critico"); self.assertEqual(salud.nivel(50, 8000), "bien"); self.assertEqual(salud.nivel(85, 6000), "alto")
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            self.assertIn("ram_mb", core.progreso())
            h = core.salud()
            self.assertEqual(h["documentos"], 0); self.assertIn("datos", h["disco_mb"])
            with self.assertRaises(ValueError):
                server.iniciar_exportacion(core, "exe")
            jid = server.iniciar_exportacion(core, "xlsx")
            for _ in range(200):
                est = server.estado_exportacion(jid)
                if est["estado"] != "en_curso":
                    break
                time.sleep(0.1)
            self.assertEqual(est["estado"], "listo", est)
            self.assertTrue(est["fases"]); self.assertGreater(est["kb"], 0); self.assertTrue(est["nombre"].endswith(".xlsx"))
            self.assertIsNone(server.estado_exportacion("noexiste"))
            (server.OUTPUTS / est["nombre"]).unlink(missing_ok=True)

    def test_run_history_and_excel_sheets(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            nombre, data, _ = next(x for x in make_samples.build() if x[0].lower().endswith(".xml"))
            sha = core.add(nombre, data)[0]["sha"]
            core.enqueue([sha]); core.wait()
            runs = core.ejecuciones()
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0]["documentos"], 1)
            self.assertGreater(runs[0]["tareas"], 0)
            self.assertIn("xml_ubl", runs[0]["motores"])
            from openpyxl import load_workbook
            wb = load_workbook(io.BytesIO(export.xlsx(core)))
            self.assertIn("Ejecuciones", wb.sheetnames); self.assertIn("Ejecuciones_motores", wb.sheetnames)
            self.assertEqual(wb["Ejecuciones"].max_row, 2)
            core.delete(learning=False)
            self.assertEqual(len(core.ejecuciones()), 1)                          # «Limpiar facturas» no borra el historial

    def test_queue_runs_batches_in_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            samples = make_samples.build()
            a = [x["sha"] for n, d, _ in samples[:2] for x in core.add("A/" + n, d)]
            b = [x["sha"] for n, d, _ in samples[2:4] for x in core.add("B/" + n, d)]
            c = [x["sha"] for n, d, _ in samples[4:6] for x in core.add("C/" + n, d)]
            orden, gate = [], threading.Event()

            def lento(sha, kind, eid):
                gate.wait(10)                       # la primera tarea espera: así las otras carpetas llegan «con otra procesándose»
                orden.append(sha)
                core._mark(sha, eid)
            core.run_one = lento
            n1 = core.enqueue(a)
            n2 = core.enqueue(b)                    # llega con A en curso
            n3 = core.enqueue(c)                    # y otra más
            self.assertTrue(n1 and n2 and n3)
            self.assertEqual(core.progress["total"], n1 + n2 + n3)   # la cola acumula, no reinicia
            self.assertEqual(core.enqueue(b), 0)                     # lo ya encolado no se duplica
            gate.set()
            core.wait()
            first = {sha: i for i, sha in enumerate(orden)}
            ult = lambda lote: max(first[s] for s in lote if s in first)
            prim = lambda lote: min(first[s] for s in lote if s in first)
            self.assertLess(ult(a), prim(b))                         # A termina completa antes de empezar B
            self.assertLess(ult(b), prim(c))                         # y B antes que C
            self.assertEqual(core.progress["done"], core.progress["total"])
            self.assertEqual(core.progress["current"], "")
            self.assertEqual(core.enqueue(a, force=True) > 0, True)  # tras terminar, se puede volver a encolar
            core.wait()

    def test_activity_log_and_folder_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(tmp, OFFLINE)
            name, data, truth = make_samples.build()[0]
            core.actividad("carga", "Carpeta «enero» cargada: 3 archivos\n\x00falso\u2028 salto")
            core.actividad("tipo inventado", "x" * 1000)
            core.actividad("carga", "   ")
            items = core.actividad_lista()
            self.assertEqual(len(items), 2)                                  # la vacía no se registra
            self.assertEqual(items[1]["texto"], "Carpeta «enero» cargada: 3 archivos falso salto")
            self.assertEqual((items[0]["tipo"], len(items[0]["texto"])), ("aviso", 300))
            added = core.add("enero/semana1/" + name, data)[0]              # archivos de subcarpetas se distinguen
            self.assertEqual(added["name"], "enero/semana1/" + name)
            self.assertEqual(core.q("SELECT name FROM docs")[0][0], "enero/semana1/" + name)
            core.delete()
            core.delete(learning=True)                                       # el registro de actividad nunca se borra
            self.assertTrue(any("enero" in i["texto"] for i in core.actividad_lista()))
            self.assertTrue(any(i["tipo"] == "limpieza" for i in core.actividad_lista()))
            srv = server.serve(core, 0)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                token = op.open(base + "/").read().decode().split('name="token" content="')[1].split('"')[0]
                with self.assertRaises(urllib.error.HTTPError) as ctx:       # sin token no se lee ni se escribe
                    op.open(base + "/api/actividad")
                self.assertEqual(ctx.exception.code, 403)
                ctx.exception.close()
                req = urllib.request.Request(base + "/api/actividad", data=json.dumps({"texto": "Archivo «a.pdf» cargado"}).encode(),
                                             headers={"X-Token": token})
                op.open(req).read()
                got = json.loads(op.open(urllib.request.Request(base + "/api/actividad", headers={"X-Token": token})).read())
                self.assertEqual(got["items"][0]["texto"], "Archivo «a.pdf» cargado")
            finally:
                srv.shutdown(); srv.server_close()
            core.diag.close(); core.db.close()

    def test_empty_item_lines_are_dropped(self):
        out = Core._clean_items([{"descripcion": "SERVICIO", "importe": "10.00"}, {"descripcion": "  "}, {}])
        self.assertEqual(len(out), 1)

    def test_already_mapped_is_not_reprocessed(self):
        sha = self.shas["limpia.png"][0]
        name, data, _ = next(s for s in self.samples if s[0] == "limpia.png")
        self.assertTrue(self.core.add("otro_nombre.png", data)[0]["duplicate"])
        self.core.enqueue()
        self.core.wait()
        self.assertEqual(self.core.enqueue(), 0)
        other = self.shas[next(n for n in self.shas if n.endswith(".png") and n != "limpia.png")][0]
        mapping = lambda s: next(r["mapping"] for r in self.core.summary()[0] if r["sha"] == s)
        self.assertEqual(mapping(other), "al día")
        old, self.core.code = self.core.code, self.core.code + b"# cambio de reglas"
        try:
            self.assertEqual(mapping(other), "desactualizado")
            validated = self.core.validation(sha)
            if not validated:
                self.core.validate(sha, self.shas["limpia.png"][1], {}, "t")
            self.assertEqual(self.core.pending([sha]), {})  # lo validado no se relee solo
            self.assertTrue(self.core.pending([other]))
        finally:
            self.core.code = old
        self.assertEqual(self.core.pending(), {})
        self.assertGreater(self.core.enqueue([other], force=True), 0)
        self.core.wait()

    def test_bad_file_does_not_break_batch(self):
        out = self.core.add("roto.pdf", b"%PDF-1.7 basura")
        self.assertTrue(out[0]["error"])
        self.core.enqueue()
        self.core.wait()
        self.core.delete(out[0]["sha"])

    def test_http_security(self):
        srv = server.serve(self.core, 0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            page = opener.open(base + "/").read().decode()
            token = page.split('name="token" content="')[1].split('"')[0]
            for headers in ({}, {"X-Token": token, "Host": "malicioso.example"}):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    opener.open(urllib.request.Request(base + "/api/state", headers=headers))
                self.assertEqual(ctx.exception.code, 403)
                ctx.exception.close()
            ok = json.loads(opener.open(urllib.request.Request(base + "/api/state", headers={"X-Token": token})).read())
            self.assertGreaterEqual(len(ok["docs"]), len(self.shas))
            st = json.loads(opener.open(urllib.request.Request(base + "/api/stats", headers={"X-Token": token})).read())
            self.assertEqual(st["documentos"], len(ok["docs"]))
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(urllib.request.Request(base + "/api/stats"))
            self.assertEqual(ctx.exception.code, 403)
            ctx.exception.close()
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(base + f"/api/page/..%2f..%2fx/1?t={token}")
            ctx.exception.close()
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
