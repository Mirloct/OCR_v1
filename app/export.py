"""Consolidado Excel / CSV / JSON. Todo texto se escribe como texto (sin fórmulas inyectadas)."""
import csv
import io
import re
import time

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill

from . import glosa, stats
from . import extract
from .extract import FIELDS, MONEY

BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")  # ilegales en XML/Excel
CELDA_MAX = 32000  # Excel admite 32 767 caracteres por celda
AVISO_LARGO = "… [texto cortado por el límite de Excel; la hoja «Detalle» trae cada línea completa]"


def _texto(v):
    """Texto seguro para una celda: un solo tipo de salto de línea, sin caracteres ilegales y, si excede el
    límite de Excel, cortado CON un aviso (nunca en silencio)."""
    if not isinstance(v, str):
        return v
    v = BAD.sub("", extract.norm_nl(v))
    return v if len(v) <= CELDA_MAX else v[:CELDA_MAX - len(AVISO_LARGO)] + AVISO_LARGO


def _final(doc):
    return stats.final(doc), stats.estado(doc)


def _avisos(doc):
    """Palabras que el OCR probablemente cortó o dañó, con la corrección sugerida (el texto original no se toca)."""
    nombre = {"descripcion": "descripción", "emisor": "emisor", "receptor": "receptor", "direccion_emisor": "dirección"}
    return [f"Revisar {nombre[s['campo']]}{' línea %d' % (s['linea'] + 1) if 'linea' in s else ''}: «{s['texto']}» ¿{s['sugerencia']}?"
            for s in doc.get("suggestions", [])]


def _corregida(doc, linea, texto):
    """La descripción con las sugerencias aplicadas, o vacío si no hay ninguna."""
    sug = [x for x in doc.get("suggestions", []) if x["campo"] == "descripcion" and x["linea"] == linea]
    return glosa.apply(texto or "", sug) if sug else None


def _glosa(doc):
    """Descripción de la factura: una sola tal cual, o varias numeradas (una por línea de detalle)."""
    return extract.glosa_text(doc["items"])


def _docs(core, progreso=None):
    stats, ranking = core.ranking()
    shas = [r[0] for r in core.q("SELECT sha FROM docs ORDER BY added")]
    out = []
    for i, sha in enumerate(shas, 1):
        out.append(core.document(sha, stats))
        if progreso and (i % 5 == 0 or i == len(shas)):
            progreso("Reuniendo datos de las facturas", i, len(shas))
    return out, ranking


def _conf(d):
    g = ((d.get("confidence") or {}).get("global")) or {}
    return [g.get("p"), (g.get("nivel") or "").capitalize() or None, "; ".join(g.get("campos_a_revisar") or []) or None]


def _txt(c, v):
    c.value = BAD.sub("", v)[:300] if isinstance(v, str) else v
    if isinstance(c.value, str):
        c.data_type = "s"


def resumen(wb, st):
    """Hoja «Resumen»: cifras y gráficos nativos de Excel (se actualizan si editas las tablas)."""
    ws = wb.create_sheet("Resumen", 0)
    head = lambda r, c, v: (_txt(ws.cell(r, c), v), setattr(ws.cell(r, c), "font", Font(bold=True, color="FFFFFF")),
                            setattr(ws.cell(r, c), "fill", PatternFill("solid", fgColor="16374A")))
    _txt(ws["A1"], "Resumen del lote")
    ws["A1"].font = Font(bold=True, size=14)
    _txt(ws["A2"], "Cada factura cuenta una sola vez (las copias del mismo RUC y número se excluyen). "
                   "Soles y dólares no se suman entre sí. Solo se suma lo que se pudo leer.")
    r = 4
    for label, v in (("Archivos cargados", st["documentos"]), ("Facturas distintas", st["facturas_unicas"]),
                     ("Copias excluidas", st["copias_excluidas"]), ("Sin total legible", st["sin_total"]),
                     ("Sin fecha legible", st["sin_fecha"])):
        _txt(ws.cell(r, 1), label)
        _txt(ws.cell(r, 2), v)
        r += 1
    r += 1

    def block(title, headers, rows, fmt="#,##0.00"):
        nonlocal r
        _txt(ws.cell(r, 1), title)
        ws.cell(r, 1).font = Font(bold=True)
        r += 1
        top = r
        for j, h in enumerate(headers, 1):
            head(r, j, h)
        for row in rows:
            r += 1
            for j, v in enumerate(row, 1):
                _txt(ws.cell(r, j), v)
                if j > 1 and isinstance(v, float):
                    ws.cell(r, j).number_format = fmt
        end = r
        r += 2
        return top, end

    def chart(kind, title, top, end, ncols, anchor, stacked=False):
        if end <= top:
            return
        ch = BarChart()
        ch.type, ch.title, ch.height, ch.width = kind, title, 7.5, 16
        if stacked:
            ch.grouping, ch.overlap = "stacked", 100
        ch.add_data(Reference(ws, min_col=2, max_col=1 + ncols, min_row=top, max_row=end), titles_from_data=True)
        ch.set_categories(Reference(ws, min_col=1, min_row=top + 1, max_row=end))
        if ncols == 1:
            ch.legend = None
        ws.add_chart(ch, anchor)

    mon = st["monedas_graf"]
    block("Totales por moneda", ["Moneda", "Facturas", "Subtotal", "IGV", "Total"],
          [[m["moneda"], m["facturas"], float(m["subtotal"]), float(m["igv"]), float(m["total"])] for m in st["monedas"]])
    c = st["confianza"]
    block("Confianza de lectura (facturas)", ["Nivel", "Facturas"],
          [["Alta", c["alta"]], ["Media", c["media"]], ["Baja", c["baja"]], ["Verificada por una persona", c["verificada"]]], "0")
    t, e = block("Estado de revisión", ["Estado", "Facturas"], [[k, v] for k, v in st["estado"].items()], "0")
    chart("bar", "Estado de revisión", t, e, 1, "H4")
    if st["por_mes"]["meses"]:
        t, e = block("Monto por mes de emisión", ["Mes"] + mon,
                     [[x] + [st["por_mes"]["valores"][m][i] for m in mon] for i, x in enumerate(st["por_mes"]["meses"])])
        chart("col", "Monto por mes de emisión", t, e, len(mon), "H20")
    if st["top_emisores"]:
        t, e = block(f"Principales emisores (ordenados por {mon[0]})", ["Emisor"] + mon + ["Facturas", "RUC"],
                     [[x["emisor"] or x["ruc"]] + [x["totales"][m] for m in mon] + [x["facturas"], x["ruc"]]
                      for x in st["top_emisores"]])
        chart("bar", f"Principales emisores ({mon[0]})", t, e, 1, "H36")
    if st["lectura"]:
        t, e = block("Calidad de lectura en campos críticos", ["Nivel", "Campos"],
                     [[x["nivel"], x["campos"]] for x in st["lectura"]], "0")
        chart("bar", "Calidad de lectura (campos críticos)", t, e, 1, "H52")
    ws.column_dimensions["A"].width = 38
    for col in "BCDEF":
        ws.column_dimensions[col].width = 16


HOJAS = 13   # Resumen + las demás hojas (para la barra de avance)


def xlsx(core, progreso=None):
    """progreso(fase, hecho, total): para la barra de avance de la exportación."""
    docs, ranking = _docs(core, progreso)
    wb = Workbook()
    wb.remove(wb.active)
    hechas = [0]

    def sheet(title, headers, rows, money=(), wrap=()):
        if progreso:
            progreso(f"Hoja «{title}»", hechas[0], HOJAS)
        hechas[0] += 1
        ws = wb.create_sheet(title)
        ws.append(headers)
        for row in rows:
            ws.append([_texto(v) for v in row])
            for i, c in enumerate(ws[ws.max_row]):
                if headers[i] in money and isinstance(c.value, str) and re.fullmatch(r"-?\d{1,13}\.\d{2}", c.value):
                    c.value = float(c.value)
                    c.number_format = "#,##0.00"
                elif isinstance(c.value, str):
                    c.data_type = "s"
        ws.freeze_panes = "B2"
        ws.auto_filter.ref = ws.dimensions
        for c in ws[1]:
            c.fill = PatternFill("solid", fgColor="16374A")
            c.font = Font(bold=True, color="FFFFFF")
            c.alignment = Alignment(vertical="center")
            width = max(max((len(p) for p in str(x.value or "").split("\n")), default=0) for x in ws[c.column_letter][:200])
            ws.column_dimensions[c.column_letter].width = min(80 if c.value in wrap else 60, max(12, width + 2))
            if c.value in wrap:
                for x in ws[c.column_letter][1:]:
                    x.alignment = Alignment(wrap_text=True, vertical="top")

    with_, _copies = stats.repetidas(docs)
    if progreso:
        progreso("Hoja «Resumen»", 0, HOJAS)
    resumen(wb, stats.compute(docs))
    hechas[0] += 1
    sheet("Facturas", ["archivo", "estado", "confianza", "nivel_confianza", "campos_a_revisar", "repetida_con"] + FIELDS + ["lineas", "descripcion", "observaciones", "revisor", "sha256"],
          ([d["name"], "No se pudo leer" if d["error"] else _final(d)[1]] + _conf(d) + ["; ".join(with_.get(d["sha"], []))]
           + [_final(d)[0].get(k) for k in FIELDS] + [len(d["items"]), _glosa(d),
           "; ".join([d["error"]] if d["error"] else d["issues"] + _avisos(d)),
           (d["validation"] or {}).get("reviewer"), d["sha"]] for d in docs), MONEY, ("descripcion", "observaciones"))
    sheet("Confianza_campos", ["archivo", "campo", "confianza", "nivel", "motivos"],
          ([d["name"], k, c["p"], c["nivel"].capitalize(), "; ".join(c["motivos"])]
           for d in docs if d.get("confidence") for k, c in d["confidence"]["campos"].items() if c["p"] is not None
           or k in __import__("app.confianza", fromlist=["x"]).CLAVE_CRITICA), (), ("motivos",))
    sheet("Detalle", ["archivo", "numero", "linea", "cantidad", "unidad", "codigo", "descripcion", "valor_unitario", "importe", "origen", "sugerencia"],
          ([d["name"], _final(d)[0].get("numero"), n, i.get("cantidad"), i.get("unidad"), i.get("codigo"), i.get("descripcion"),
            i.get("valor_unitario"), i.get("importe"), d["items_engine"],
            _corregida(d, n - 1, i.get("descripcion"))]
           for d in docs for n, i in enumerate(d["items"], 1)),
          ("valor_unitario", "importe"), ("descripcion", "sugerencia"))
    sheet("Cuotas", ["archivo", "numero", "cuota", "fecha", "importe"],
          ([d["name"], _final(d)[0].get("numero"), c.get("numero"), c.get("fecha"), c.get("importe")]
           for d in docs for c in d["cuotas"]), ("importe",))
    sheet("Comparacion_modelos", ["archivo", "campo", "motor", "valor", "comite", "nivel", "validado"],
          ([d["name"], k, eid, r["fields"].get(k), d["ensemble"][k]["value"], d["ensemble"][k]["level"],
            (d["validation"] or {}).get("truth", {}).get(k)]
           for d in docs for eid, r in d["results"].items() for k in FIELDS))
    sheet("Ranking_modelos", ["motor", "docs", "decisiones", "correctos", "errados", "omitidos",
                              "exactitud", "exactitud_critica", "limite_inferior_95", "seg_mediana"],
          ([r["engine"], r["docs"], r["n"], r["ok"], r["wrong"], r["missed"], r["accuracy"],
            r["critical_accuracy"], r["critical_low"], r["median_seconds"]] for r in ranking["table"]))
    runs = core.ejecuciones(50)
    sheet("Ejecuciones", ["inicio", "fin", "duracion_min", "duracion_s", "documentos", "tareas", "seg_por_documento", "estimado_inicial_s", "error_estimado_pct"],
          ([r["inicio"], r["fin"], round(r["duracion_s"] / 60, 1), r["duracion_s"], r["documentos"], r["tareas"], r["por_documento_s"], r["estimado_inicial_s"],
            round(100 * (r["estimado_inicial_s"] - r["duracion_s"]) / r["duracion_s"]) if r["estimado_inicial_s"] and r["duracion_s"] else None] for r in runs))
    sheet("Ejecuciones_motores", ["inicio", "motor", "tareas", "segundos_totales", "seg_medio_por_tarea", "porcentaje_del_tiempo"],
          ([r["inicio"], e, m["tareas"], m["segundos"], m["medio_s"],
            round(100 * m["segundos"] / max(1e-9, sum(x["segundos"] for x in r["motores"].values())), 1)]
           for r in runs for e, m in sorted(r["motores"].items(), key=lambda kv: -kv[1]["segundos"])))
    marcas = core.errores_marcados()
    sheet("Errores_marcados", ["archivo", "ambito", "campo_o_columna", "linea", "tipo", "tipo_descripcion", "valor_comite", "valor_correcto",
                               "motores_mal", "motores_bien", "nota"],
          ([m["archivo"], m["ambito"], m.get("campo") or m.get("columna"), (m["linea"] + 1) if m.get("linea") is not None else None, m["tipo"],
            core.TIPOS_ERROR[m["tipo"]], m.get("valor_comite"), m.get("valor_correcto"), ", ".join(m.get("motores_mal") or []),
            ", ".join(m.get("motores_bien") or []), m.get("nota")] for m in marcas))
    er = core.errores_resumen()
    sheet("Errores_resumen", ["dimension", "nombre", "tipo", "veces"],
          [["tipo", "(todos)", t, n] for t, n in er["por_tipo"].items()] +
          [["campo", k, t, n] for k, v in er["por_campo"].items() for t, n in v.items()] +
          [["motor_que_fallo", k, t, n] for k, v in er["por_motor"].items() for t, n in v.items()])
    sheet("Transcripcion", ["archivo", "motor", "texto"],
          ([d["name"], eid, r["text"]] for d in docs for eid, r in d["results"].items()))
    sheet("Errores", ["archivo", "motor", "error"],
          [[d["name"], "ingesta", d["error"]] for d in docs if d["error"]] +
          [[d["name"], eid, err] for d in docs for eid, err in d["errors"].items()])
    if progreso:
        progreso("Armando el archivo Excel", HOJAS, HOJAS)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def csv_bytes(core, progreso=None):
    docs, _ = _docs(core, progreso)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["archivo", "estado", "confianza", "nivel_confianza", "campos_a_revisar", "repetida_con"] + FIELDS + ["descripcion"])
    with_, _ = stats.repetidas(docs)
    def safe(v):  # neutraliza fórmulas: ninguna celda de texto puede empezar con = + - @ (ni tab / retorno)
        v = _texto(v)
        return "'" + v if isinstance(v, str) and v[:1] and v[:1] in "=+-@\t\r" else v
    for d in docs:
        f, status = _final(d)
        w.writerow([safe(x) for x in [d["name"], "No se pudo leer" if d["error"] else status] + _conf(d) + ["; ".join(with_.get(d["sha"], []))]
                    + [f.get(k) for k in FIELDS] + [_glosa(d)]])
    return out.getvalue().encode("utf-8-sig")


def feedback_json(core):
    docs, ranking = _docs(core)
    return {"exported": time.time(), "ranking": ranking, "documents": [
        {"sha": d["sha"], "name": d["name"], "validation": d["validation"],
         "predictions": {e: r["fields"] for e, r in d["results"].items()}} for d in docs]}
